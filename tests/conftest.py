"""Test fixtures, including a real Lua runtime for the generated client.

The interesting tests here do not inspect the emitted source -- they RUN it. ``lupa`` embeds a Lua
interpreter, so the generated file can be loaded against a stubbed ``pymsg``/``pyio`` and driven
exactly as a plugin would drive it. That is the only way to be sure the client builds the request
the router actually expects, rather than one that merely looks right in a diff.

Every lupa-backed test skips cleanly when lupa is absent, so the suite still runs on a bare
checkout.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pytha_REST.core import luagen
from pytha_REST.core.contract import build_contract

try:  # pragma: no cover - environment dependent
    import lupa
except ImportError:  # pragma: no cover
    lupa = None


REPO = Path(__file__).resolve().parent.parent

TOPIC = "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0/CABINET-API-1"

#: A small document exercising the shapes the real one does not: an x-pymsg block, a required
#: query field, a required body, a non-trailing path parameter and a $ref.
SAMPLE: dict[str, Any] = {
    "openapi": "3.1.0",
    "info": {"title": "Sample pymsg API", "version": "3"},
    "x-pymsg": {
        "publisher": "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0",
        "topic": TOPIC,
        "api_version": 2,
        "envelope": {"subject": ["method", "path", "query", "body"], "value": ["api_version", "client"]},
    },
    "components": {
        "schemas": {
            "Dimensions": {
                "type": "object",
                "properties": {"width": {"type": "number"}},
            }
        }
    },
    "paths": {
        "/things/{kind}/{name}": {
            "get": {
                "operationId": "get_things_kind_name",
                "summary": "One thing.",
                "parameters": [
                    # Deliberately reversed relative to the path, exactly as openapi.lua emits.
                    {"name": "name", "in": "path", "required": True, "schema": {"type": "string"}},
                    {"name": "kind", "in": "path", "required": True, "schema": {"type": "string"}},
                    {
                        "name": "limit",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "integer", "minimum": 1, "maximum": 50},
                    },
                    {
                        "name": "mode",
                        "in": "query",
                        "required": True,
                        "schema": {"type": "string", "enum": ["fast", "full"]},
                    },
                    {
                        "name": "sources",
                        "in": "query",
                        "required": False,
                        "schema": {
                            "type": "array",
                            "items": {"type": "string"},
                            "enum": ["local", "shared"],
                        },
                    },
                ],
                "responses": {"200": {"description": "ok"}},
                "x-needs-session": True,
            }
        },
        "/things/{kind}/parts": {
            "patch": {
                "operationId": "patch_things_kind_parts",
                "summary": "Edit the parts of a kind.",
                "parameters": [
                    {"name": "kind", "in": "path", "required": True, "schema": {"type": "string"}}
                ],
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["set"],
                                "properties": {
                                    "set": {"type": "object"},
                                    "rebuild": {"type": "boolean", "default": False},
                                    "dimensions": {"$ref": "#/components/schemas/Dimensions"},
                                },
                            }
                        }
                    },
                },
                "responses": {"200": {"description": "ok"}},
                "x-mutating": True,
            }
        },
        "/": {
            "get": {
                "operationId": "get_root",
                "summary": "Root.",
                "responses": {"200": {"description": "ok"}},
            }
        },
    },
}


@pytest.fixture
def sample_document() -> dict[str, Any]:
    return json.loads(json.dumps(SAMPLE))


@pytest.fixture
def real_document() -> dict[str, Any]:
    """A real document, as the plugin's Schema panel exports it.

    Checked in rather than synthesised, so the generator is tested against a contract it did not
    get to invent. Refresh it by exporting from the Schema panel in PYTHA and dropping the file
    here -- the runtime router is the only thing that knows the real route table.
    """
    return json.loads((REPO / "openapi.example.json").read_text(encoding="utf-8"))


def generate_source(document: dict[str, Any], namespace: str = "sample_client", **kwargs) -> str:
    contract, _ = build_contract(document, **kwargs)
    source, _ = luagen.generate(contract, namespace=namespace)
    return source


_STUBS = """
_G.__recorded = {}
_G.__storage = {}
_G.pymsg = {
    list_message_handlers = function(topic)
        __recorded[#__recorded + 1] = { kind = "list", topic = topic }
        return __handlers
    end,
    send_message = function(topic, address, subject, value)
        __recorded[#__recorded + 1] = {
            kind = "send", topic = topic, address = address, subject = subject, value = value,
        }
        return __responder(subject, value)
    end,
}
_G.pyio = {
    save_values = function(name, values) __storage[name] = values; return true end,
    load_values = function(name) return __storage[name] end,
}
"""


def compile_lua(source: str) -> tuple[bool, str | None]:
    """Ask a real Lua interpreter whether ``source`` parses. Returns (ok, error)."""
    runtime = lupa.LuaRuntime(unpack_returned_tuples=True)
    checker = runtime.eval("function(text) local f, e = load(text, 'client'); return f ~= nil, e end")
    ok, error = checker(source)
    return bool(ok), None if ok else str(error)


def to_lua(lua, value):
    """Convert Python containers into REAL Lua tables, recursively.

    Needed because a Python dict crosses into Lua as userdata, which is neither what a plugin would
    pass nor what ``type(x) == "table"`` accepts.
    """
    if isinstance(value, dict):
        return lua.table_from({key: to_lua(lua, item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return lua.table_from([to_lua(lua, item) for item in value])
    return value


def from_lua(value):
    """Convert a Lua table back into Python dicts/lists."""
    if lupa is not None and lupa.lua_type(value) == "table":
        keys = list(value.keys())
        if keys and all(isinstance(key, int) for key in keys):
            return [from_lua(value[key]) for key in sorted(keys)]
        return {key: from_lua(value[key]) for key in keys}
    return value


class Harness:
    """A loaded generated client plus the stubbed transport underneath it."""

    def __init__(self, source: str, namespace: str, handlers, response):
        self.lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        self.response = response
        self.lua.execute(_STUBS)
        self.lua.globals()["__handlers"] = self.to_lua(handlers)
        self.lua.globals()["__responder"] = self._respond
        chunk = self.lua.eval("function(text) return assert(load(text, 'client')) end")(source)
        chunk()
        self.client = self.lua.globals()[namespace]
        assert self.client is not None, f"the generated file did not define {namespace}"

    def _respond(self, subject, value):
        status, payload = self.response(subject, value)
        if isinstance(payload, str):
            return status, payload
        return status, self.to_lua(payload)

    def to_lua(self, value):
        return to_lua(self.lua, value)

    def call(self, name: str, *args):
        """Invoke a generated function, converting Python containers to real Lua tables first.

        A Python dict crosses into Lua as *userdata*, not a table, and the generated client is
        right to refuse it -- a plugin always passes a table. Converting here keeps the tests
        honest about what a real caller sends instead of weakening the check to accommodate them.
        """
        function = self.client[name]
        assert function is not None, f"the generated client has no '{name}'"
        return function(
            *[self.to_lua(arg) if isinstance(arg, (dict, list, tuple)) else arg for arg in args]
        )

    def set_stored(self, address: str) -> None:
        """Pre-seed the persisted handler address, as a previous session would have left it."""
        self.lua.globals()["__storage"][self.client.STORAGE_KEY] = self.to_lua({"address": address})

    @property
    def sent(self) -> list[dict[str, Any]]:
        """Every ``send_message`` the client made, oldest first."""
        out = []
        for entry in self.lua.globals()["__recorded"].values():
            if entry["kind"] == "send":
                out.append(entry)
        return out

    @property
    def lookups(self) -> int:
        return sum(
            1 for entry in self.lua.globals()["__recorded"].values() if entry["kind"] == "list"
        )


@pytest.fixture
def harness(sample_document):
    """Build a harness over the sample document.

    Call it with an optional ``response`` to control what the fake service returns.
    """
    if lupa is None:  # pragma: no cover
        pytest.skip("lupa is not installed; the Lua runtime tests need it")

    def build(
        document=None,
        namespace="sample_client",
        handlers=None,
        response=None,
        **kwargs,
    ) -> Harness:
        source = generate_source(document or sample_document, namespace=namespace, **kwargs)
        if handlers is None:
            handlers = [{"address": "addr-1", "caption": "Sample service", "description": "d"}]
        if response is None:
            def response(subject, value):  # noqa: ANN001
                return True, {"status": 200, "ok": True, "api_version": 2, "body": {"seen": True}}
        return Harness(source, namespace, handlers, response)

    return build
