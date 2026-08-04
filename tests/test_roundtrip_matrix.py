"""Drive the REAL openapi.lua over every descriptor feature, then generate and run the client.

The other round-trip test proves the two halves agree on one document. This one sweeps the
descriptor vocabulary: for each case it builds a route contract, runs it through the actual
``openapi.lua`` in a Lua interpreter, hands the emitted document to the generator with no
overriding flags, loads the resulting client in a second interpreter, and calls it.

That covers both directions of the mapping in one pass -- ``ApiFieldSpec`` -> JSON Schema (Lua) and
JSON Schema -> validated Lua client (Python) -- so a feature either survives the whole way or the
case fails. Testing only one side would let an emitter that drops ``exclusive_min`` and a generator
that never reads it agree with each other and both be wrong.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pytha_REST.core import luagen
from pytha_REST.core.contract import build_contract
from pytha_REST.core.naming import validate

lupa = pytest.importorskip("lupa")

from tests.conftest import Harness, from_lua, to_lua  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
GUID = "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0"
TOPIC = f"{GUID}/CABINET-API-1"


def _route(**overrides) -> dict:
    """A minimally valid route spec, as the router's describe_routes would report it."""
    spec = {
        "method": "GET",
        "path": "/x",
        "route": "GET /x",
        "topic": "api",
        "operation_id": "get_x",
        "tags": ["x"],
        "summary": "A route.",
        "status": 200,
        "deprecated": False,
        "mutating": False,
        "needs_session": False,
        "needs_geometry": False,
        "body_required": False,
    }
    spec.update(overrides)
    if "route" not in overrides:
        spec["route"] = f"{spec['method']} {spec['path']}"
    return spec


# Each case: (routes, schemas). Named by the descriptor feature it exercises.
CASES: dict[str, tuple[list[dict], dict]] = {
    "scalar types": (
        [
            _route(
                query={
                    "s": {"type": "string"},
                    "i": {"type": "integer"},
                    "n": {"type": "number"},
                    "b": {"type": "boolean"},
                }
            )
        ],
        {},
    ),
    "integer sugar": ([_route(query={"i": {"type": "number", "integer": True}})], {}),
    "array of string": ([_route(query={"a": {"type": "array", "of": "string"}})], {}),
    "array of descriptor": (
        [_route(query={"a": {"type": "array", "of": {"type": "integer"}}})],
        {},
    ),
    "array bounds": (
        [_route(query={"a": {"type": "array", "of": "string", "min_items": 1, "max_items": 3}})],
        {},
    ),
    "allowed scalar": ([_route(query={"s": {"type": "string", "allowed": ["a", "b"]}})], {}),
    "allowed on array": (
        [_route(query={"a": {"type": "array", "of": "string", "allowed": ["a", "b"]}})],
        {},
    ),
    "numeric bounds": (
        [_route(query={"i": {"type": "integer", "min": 1, "max": 10}})],
        {},
    ),
    "exclusive bounds": (
        [_route(query={"n": {"type": "number", "exclusive_min": 0, "exclusive_max": 1}})],
        {},
    ),
    "multiple_of": ([_route(query={"n": {"type": "number", "multiple_of": 5}})], {}),
    "string lengths": (
        [_route(query={"s": {"type": "string", "min_length": 2, "max_length": 6}})],
        {},
    ),
    "const": ([_route(query={"s": {"type": "string", "const": "fixed"}})], {}),
    "nullable": ([_route(query={"s": {"type": "string", "nullable": True}})], {}),
    "format and pattern": (
        [_route(query={"s": {"type": "string", "format": "uuid", "pattern": "^[a-f0-9-]+$"}})],
        {},
    ),
    "example and deprecated field": (
        [_route(query={"s": {"type": "string", "example": "abc", "deprecated": True}})],
        {},
    ),
    "defaults of every type": (
        [
            _route(
                query={
                    "s": {"type": "string", "default": "d"},
                    "i": {"type": "integer", "default": 7},
                    "b": {"type": "boolean", "default": False},
                    "a": {"type": "array", "of": "string", "default": ["x", "y"]},
                }
            )
        ],
        {},
    ),
    "required query": ([_route(query={"s": {"type": "string", "required": True}})], {}),
    "object with properties": (
        [
            _route(
                method="POST",
                path="/y",
                operation_id="post_y",
                body={
                    "o": {
                        "type": "object",
                        "properties": {
                            "inner": {"type": "string", "required": True},
                            "other": {"type": "integer"},
                        },
                    }
                },
            )
        ],
        {},
    ),
    "additional properties": (
        [
            _route(
                method="POST",
                path="/y",
                operation_id="post_y",
                body={"o": {"type": "object", "additional": False}},
            )
        ],
        {},
    ),
    "required body": (
        [
            _route(
                method="POST",
                path="/y",
                operation_id="post_y",
                body={"a": {"type": "string", "required": True}},
                body_required=True,
                status=201,
            )
        ],
        {},
    ),
    "ref in body": (
        [
            _route(
                method="POST",
                path="/y",
                operation_id="post_y",
                body={"d": {"ref": "Dimensions"}},
            )
        ],
        {"Dimensions": {"type": "object", "properties": {"width": {"type": "number"}}}},
    ),
    "ref in query": (
        [_route(query={"d": {"ref": "Mode"}})],
        {"Mode": {"type": "string", "allowed": ["fast", "full"]}},
    ),
    "response schema by ref": (
        [_route(responses={200: {"description": "ok", "schema": "Dimensions"}})],
        {"Dimensions": {"type": "object", "properties": {"width": {"type": "number"}}}},
    ),
    "response schema inline": (
        [_route(responses={200: {"description": "ok", "schema": {"type": "object"}}})],
        {},
    ),
    "declared path param": (
        [
            _route(
                path="/a/{key}",
                operation_id="get_a_key",
                params={"key": {"type": "string", "required": True, "allowed": ["k1", "k2"]}},
            )
        ],
        {},
    ),
    "undeclared path param": ([_route(path="/a/{key}", operation_id="get_a_key")], {}),
    "two path params trailing greedy": (
        [
            _route(
                path="/a/{kind}/{name}",
                operation_id="get_a_kind_name",
                params={
                    "kind": {"type": "string", "required": True},
                    "name": {"type": "string", "required": True, "tail": True},
                },
            )
        ],
        {},
    ),
    "path param then literal": (
        [_route(path="/a/{key}/tail", operation_id="get_a_key_tail")],
        {},
    ),
    "shadowing path param": (
        [_route(path="/cabinets/{type}", operation_id="get_cabinets_type")],
        {},
    ),
    "all methods": (
        [
            _route(method=method, path="/r", operation_id=f"{method.lower()}_r")
            for method in ["GET", "POST", "PATCH", "DELETE"]
        ],
        {},
    ),
    "flags": (
        [_route(mutating=True, needs_session=True, needs_geometry=True, status=201)],
        {},
    ),
    "deprecated route": ([_route(deprecated=True)], {}),
    "ui topic": ([_route(topic="ui")], {}),
    "descriptions everywhere": (
        [
            _route(
                summary="Summary with a \"quote\" and a backslash \\ in it.",
                description="Long form.\nSecond line.\nThird.",
                query={"s": {"type": "string", "description": "Field note. Ends in a period."}},
                params={},
            )
        ],
        {},
    ),
    "many routes": (
        [
            _route(path=f"/r{index}/{{id}}", operation_id=f"get_r{index}")
            for index in range(40)
        ],
        {},
    ),
}


def _export(routes: list[dict], schemas: dict) -> dict:
    """Run the real openapi.lua over a contract and return the document it emits."""
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    source = (REPO / "openapi.lua").read_text(encoding="utf-8")
    lua.eval("function(text) return assert(load(text, 'openapi.lua')) end")(source)()

    lua.execute(
        f"""
        division_ns.api = division_ns.api or {{}}
        division_ns.api.PLUGIN_GUID = "{GUID}"
        division_ns.api.TOPIC_API = "{TOPIC}"
        division_ns.api.API_VERSION = 2
        division_ns.api.PLUGIN_VERSION = "1.0"
        """
    )
    lua.globals()["__routes"] = to_lua(lua, routes)
    lua.globals()["__schemas"] = to_lua(lua, schemas)
    lua.execute(
        """
        function division_ns.api.describe_routes() return __routes end
        function division_ns.api.describe_schemas() return __schemas end
        """
    )
    return from_lua(lua.eval("division_ns.schemagen.build_openapi({})"))


@pytest.fixture(params=sorted(CASES), ids=sorted(CASES))
def case(request):
    routes, schemas = CASES[request.param]
    document = _export(routes, schemas)
    return request.param, routes, document


def test_every_case_exports_a_document_with_addressing(case):
    _, routes, document = case
    assert document["x-pymsg"]["topic"] == TOPIC
    assert document["x-pymsg"]["api_version"] == 2
    assert len(document["paths"]) == len({route["path"] for route in routes})


def test_every_case_generates_and_loads(case):
    """The full loop: openapi.lua -> document -> generator -> a client that executes."""
    name, routes, document = case

    contract, _ = build_contract(document)
    validate(contract)
    source, _ = luagen.generate(contract, namespace="m_client")

    harness = Harness(
        source,
        "m_client",
        [{"address": "a1", "caption": "Svc", "description": ""}],
        lambda subject, value: (True, {"status": 200, "ok": True, "body": {"ok": 1}}),
    )
    assert len(list(harness.client.OPERATIONS.values())) == len(routes)

    # Every operation must be callable and produce a well-formed request.
    for entry in harness.client.OPERATIONS.values():
        operation = next(
            item for item in contract.operations if item.operation_id == entry["id"]
        )
        args = ["seg" for _ in operation.path_params]
        ok, value, _ = harness.call(entry["id"], *args)
        # Either it went out, or it was refused locally for a declared reason -- never a crash.
        assert isinstance(ok, bool)
        if not ok:
            assert value["kind"] == "client", f"{name}/{entry['id']}: {value['message']}"
            continue
        subject = harness.sent[-1]["subject"]
        assert subject["method"] == operation.method
        assert subject["path"].startswith("/")
        assert "{" not in subject["path"]
        assert harness.sent[-1]["value"]["api_version"] == 2


# ---------------------------------------------------------------------------
# Feature-specific assertions on the round-tripped client
# ---------------------------------------------------------------------------


def _client(routes, schemas=None, namespace="m_client"):
    document = _export(routes, schemas or {})
    contract, _ = build_contract(document)
    validate(contract)
    source, _ = luagen.generate(contract, namespace=namespace)
    return Harness(
        source,
        namespace,
        [{"address": "a1", "caption": "Svc", "description": ""}],
        lambda subject, value: (True, {"status": 200, "ok": True, "body": {}}),
    )


def test_integer_sugar_survives_the_round_trip():
    """`integer = true` on a number descriptor must reach the client as an integer check."""
    h = _client([_route(query={"i": {"type": "number", "integer": True}})])
    ok, value, _ = h.call("get_x", {"i": 1.5})
    assert ok is False and "must be an integer" in value["message"]
    assert h.call("get_x", {"i": 3})[0] is True


def test_bounds_survive_the_round_trip():
    h = _client([_route(query={"i": {"type": "integer", "min": 1, "max": 10}})])
    assert h.call("get_x", {"i": 0})[0] is False
    assert h.call("get_x", {"i": 11})[0] is False
    assert h.call("get_x", {"i": 5})[0] is True


def test_exclusive_bounds_survive_the_round_trip():
    h = _client([_route(query={"n": {"type": "number", "exclusive_min": 0, "exclusive_max": 1}})])
    assert h.call("get_x", {"n": 0})[0] is False
    assert h.call("get_x", {"n": 1})[0] is False
    assert h.call("get_x", {"n": 0.5})[0] is True


def test_multiple_of_survives_the_round_trip():
    h = _client([_route(query={"n": {"type": "number", "multiple_of": 5}})])
    assert h.call("get_x", {"n": 7})[0] is False
    assert h.call("get_x", {"n": 10})[0] is True


def test_string_lengths_survive_the_round_trip():
    h = _client([_route(query={"s": {"type": "string", "min_length": 2, "max_length": 4}})])
    assert h.call("get_x", {"s": "a"})[0] is False
    assert h.call("get_x", {"s": "abcde"})[0] is False
    assert h.call("get_x", {"s": "abc"})[0] is True


def test_array_bounds_and_item_type_survive_the_round_trip():
    h = _client(
        [_route(query={"a": {"type": "array", "of": "string", "min_items": 1, "max_items": 2}})]
    )
    assert h.call("get_x", {"a": []})[0] is False
    assert h.call("get_x", {"a": ["x", "y", "z"]})[0] is False
    assert h.call("get_x", {"a": [1]})[0] is False  # wrong item type
    assert h.call("get_x", {"a": ["x"]})[0] is True


def test_allowed_survives_the_round_trip():
    h = _client([_route(query={"s": {"type": "string", "allowed": ["a", "b"]}})])
    assert h.call("get_x", {"s": "c"})[0] is False
    assert h.call("get_x", {"s": "a"})[0] is True


def test_allowed_on_an_array_becomes_a_per_item_check():
    h = _client([_route(query={"a": {"type": "array", "of": "string", "allowed": ["a", "b"]}})])
    assert h.call("get_x", {"a": ["a", "c"]})[0] is False
    assert h.call("get_x", {"a": ["a", "b"]})[0] is True


def test_const_survives_the_round_trip():
    h = _client([_route(query={"s": {"type": "string", "const": "fixed"}})])
    assert h.call("get_x", {"s": "other"})[0] is False
    assert h.call("get_x", {"s": "fixed"})[0] is True


def test_nullable_widens_the_accepted_type():
    """openapi.lua emits ["string","null"]; a table cannot hold nil, so what matters is that the
    string half still works rather than being rejected by a two-element type."""
    h = _client([_route(query={"s": {"type": "string", "nullable": True}})])
    assert h.call("get_x", {"s": "abc"})[0] is True


def test_pattern_is_carried_but_not_enforced():
    """Lua patterns are not ECMA regexes, so translating would silently accept the wrong strings."""
    document = _export([_route(query={"s": {"type": "string", "pattern": "^[a-f]+$"}})], {})
    parameter = document["paths"]["/x"]["get"]["parameters"][0]
    assert parameter["schema"]["pattern"] == "^[a-f]+$"

    h = _client([_route(query={"s": {"type": "string", "pattern": "^[a-f]+$"}})])
    assert h.call("get_x", {"s": "ZZZ"})[0] is True


def test_a_ref_in_query_is_resolved_into_a_real_check():
    h = _client(
        [_route(query={"d": {"ref": "Mode"}})],
        {"Mode": {"type": "string", "allowed": ["fast", "full"]}},
    )
    assert h.call("get_x", {"d": "sideways"})[0] is False
    assert h.call("get_x", {"d": "fast"})[0] is True


def test_required_query_and_body_survive_the_round_trip():
    h = _client([_route(query={"s": {"type": "string", "required": True}})])
    ok, value, _ = h.call("get_x")
    assert ok is False and "'s' is required" in value["message"]

    h = _client(
        [
            _route(
                method="POST",
                path="/y",
                operation_id="post_y",
                body={"a": {"type": "string", "required": True}},
                body_required=True,
            )
        ]
    )
    ok, value, _ = h.call("post_y")
    assert ok is False and "body" in value["message"]


def test_declared_path_param_enum_is_not_enforced_but_the_segment_rules_are():
    """Path params are positional strings; the client enforces the segment rules the router's split
    imposes, and leaves value-level checks to the service."""
    h = _client(
        [
            _route(
                path="/a/{key}/tail",
                operation_id="get_a_key_tail",
                params={"key": {"type": "string", "required": True}},
            )
        ]
    )
    ok, value, _ = h.call("get_a_key_tail", "a/b")
    assert ok is False and "must not contain '/'" in value["message"]

    ok, _, _ = h.call("get_a_key_tail", "k1")
    assert ok is True
    assert h.sent[-1]["subject"]["path"] == "/a/k1/tail"


def test_trailing_param_greediness_survives_the_round_trip():
    h = _client(
        [
            _route(
                path="/a/{kind}/{name}",
                operation_id="get_a_kind_name",
                params={
                    "kind": {"type": "string", "required": True},
                    "name": {"type": "string", "required": True},
                },
            )
        ]
    )
    ok, _, _ = h.call("get_a_kind_name", "base", "Kitchen/Upper")
    assert ok is True
    assert h.sent[-1]["subject"]["path"] == "/a/base/Kitchen/Upper"

    assert h.call("get_a_kind_name", "a/b", "X")[0] is False


def test_shadowing_path_param_is_renamed_and_still_works():
    h = _client([_route(path="/cabinets/{type}", operation_id="get_cabinets_type")])
    ok, _, _ = h.call("get_cabinets_type", "base")
    assert ok is True
    assert h.sent[-1]["subject"]["path"] == "/cabinets/base"


def test_all_methods_round_trip_to_the_right_verb():
    routes = [
        _route(method=method, path="/r", operation_id=f"{method.lower()}_r")
        for method in ["GET", "POST", "PATCH", "DELETE"]
    ]
    h = _client(routes)
    for method in ["GET", "POST", "PATCH", "DELETE"]:
        ok, _, _ = h.call(f"{method.lower()}_r")
        assert ok is True
        assert h.sent[-1]["subject"]["method"] == method


def test_flags_and_status_survive_the_round_trip():
    routes = [_route(mutating=True, needs_session=True, needs_geometry=True, status=201)]
    document = _export(routes, {})
    operation = document["paths"]["/x"]["get"]
    assert operation["x-mutating"] is True
    assert operation["x-needs-session"] is True
    assert operation["x-needs-geometry"] is True

    h = _client(routes)
    entry = list(h.client.OPERATIONS.values())[0]
    assert entry["mutating"] is True
    assert entry["needs_session"] is True
    assert entry["needs_geometry"] is True


def test_awkward_descriptions_do_not_break_the_generated_file():
    """A newline in a summary would end the `---` comment and turn prose into code."""
    h = _client(
        [
            _route(
                summary='Has a "quote", a backslash \\, and a\nnewline.',
                description="Line one.\nLine two.\r\nLine three.",
                query={"s": {"type": "string", "description": "Note with\na newline."}},
            )
        ]
    )
    assert h.call("get_x", {"s": "ok"})[0] is True


def test_forty_routes_all_generate_and_dispatch():
    routes = [
        _route(path=f"/r{index}/{{id}}", operation_id=f"get_r{index}") for index in range(40)
    ]
    h = _client(routes)
    assert len(list(h.client.OPERATIONS.values())) == 40
    for index in (0, 17, 39):
        ok, _, _ = h.call(f"get_r{index}", "abc")
        assert ok is True
        assert h.sent[-1]["subject"]["path"] == f"/r{index}/abc"
