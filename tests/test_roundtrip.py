"""End to end: the Lua exporter and the Python generator must agree.

This closes the loop that the other tests only cover half of each. It runs the REAL
``openapi.lua`` in a Lua interpreter against a stand-in router, hands the document it produces to
the generator with **no overriding flags**, loads the client that comes out, and calls it.

If ``openapi.lua`` ever stops emitting the addressing block, or emits it under a different name,
this test fails where a unit test on either side would not.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pytha_REST.core.cli import main

lupa = pytest.importorskip("lupa")

REPO = Path(__file__).resolve().parent.parent

#: A router with one route per interesting shape: two path params (the last greedy), a query field
#: with an enum and bounds, and a body with a required field.
_FAKE_ROUTER = """
division_ns.api = division_ns.api or {}
division_ns.api.PLUGIN_GUID = "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0"
division_ns.api.TOPIC_API = "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0/CABINET-API-1"
division_ns.api.API_VERSION = 2
division_ns.api.PLUGIN_VERSION = "1.0"

function division_ns.api.describe_routes()
	return {
		{
			method = "GET", path = "/cabinets/{type}/{name}", route = "GET /cabinets/{type}/{name}",
			topic = "api", operation_id = "get_cabinets_type_name", tags = { "cabinets" },
			summary = "One cabinet.", status = 200, needs_session = true,
			params = {
				type = { type = "string", required = true },
				name = { type = "string", required = true, tail = true },
			},
			query = {
				source = { type = "string", allowed = { "local", "shared" } },
				limit = { type = "integer", integer = true, min = 1, max = 100, default = 20 },
			},
		},
		{
			method = "POST", path = "/geometry", route = "POST /geometry", topic = "api",
			operation_id = "post_geometry", tags = { "geometry" },
			summary = "Build a cabinet.", status = 201, mutating = true, needs_geometry = true,
			body = {
				from = { type = "object", required = true },
				stamp = { type = "boolean", default = true },
			},
			responses = { [201] = { description = "Built." } },
		},
	}
end

function division_ns.api.describe_schemas() return {} end
"""


def _to_python(value):
    if lupa.lua_type(value) == "table":
        keys = list(value.keys())
        if keys and all(isinstance(key, int) for key in keys):
            return [_to_python(value[key]) for key in sorted(keys)]
        return {key: _to_python(value[key]) for key in keys}
    return value


@pytest.fixture
def exported_document() -> dict:
    """Run the real openapi.lua and return the document it emits."""
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    source = (REPO / "openapi.lua").read_text(encoding="utf-8")
    lua.eval("function(text) return assert(load(text, 'openapi.lua')) end")(source)()
    lua.execute(_FAKE_ROUTER)
    return _to_python(lua.eval("division_ns.schemagen.build_openapi({})"))


def test_the_exporter_emits_the_addressing_block(exported_document):
    addressing = exported_document["x-pymsg"]
    assert addressing["topic"] == "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0/CABINET-API-1"
    assert addressing["publisher"] == "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0"
    assert addressing["api_version"] == 2
    assert addressing["envelope"]["subject"] == ["method", "path", "query", "body"]
    assert addressing["envelope"]["value"] == ["api_version", "client"]


def test_the_exporter_still_emits_the_route_topic_label(exported_document):
    """`x-topic` stays: it is the route's internal label, and dropping it would break any existing
    consumer. The addressing block is additive."""
    assert exported_document["paths"]["/geometry"]["post"]["x-topic"] == "api"


def test_a_freshly_exported_document_generates_with_no_flags(exported_document, tmp_path, capsys):
    spec = tmp_path / "openapi.json"
    spec.write_text(json.dumps(exported_document), encoding="utf-8")
    out = tmp_path / "client.lua"

    assert main([str(spec), "-o", str(out), "--namespace", "rt_client"]) == 0

    source = out.read_text(encoding="utf-8")
    assert 'M.TOPIC = "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0/CABINET-API-1"' in source
    assert "M.API_VERSION = 2" in source


def test_the_round_tripped_client_sends_the_right_request(exported_document, tmp_path):
    from tests.conftest import Harness
    from pytha_REST.core import luagen
    from pytha_REST.core.contract import build_contract

    contract, _ = build_contract(exported_document)
    source, _ = luagen.generate(contract, namespace="rt_client")

    harness = Harness(
        source,
        "rt_client",
        [{"address": "a1", "caption": "Service", "description": ""}],
        lambda subject, value: (True, {"status": 200, "ok": True, "body": {"ok": 1}}),
    )

    ok, _, _ = harness.call(
        "get_cabinets_type_name", "base", "My Unit", {"source": "local", "limit": 5}
    )
    assert ok is True
    subject = harness.sent[0]["subject"]
    assert subject["method"] == "GET"
    assert subject["path"] == "/cabinets/base/My Unit"
    assert subject["query"]["source"] == "local"
    assert subject["query"]["limit"] == 5
    assert harness.sent[0]["value"]["api_version"] == 2


def test_the_round_tripped_client_enforces_the_exported_constraints(exported_document):
    from tests.conftest import Harness
    from pytha_REST.core import luagen
    from pytha_REST.core.contract import build_contract

    contract, _ = build_contract(exported_document)
    source, _ = luagen.generate(contract, namespace="rt_client")
    harness = Harness(
        source,
        "rt_client",
        [{"address": "a1", "caption": "Service", "description": ""}],
        lambda subject, value: (True, {"status": 200, "ok": True, "body": {}}),
    )

    # The enum survived the round trip.
    ok, value, _ = harness.call("get_cabinets_type_name", "base", "X", {"source": "elsewhere"})
    assert ok is False and value["kind"] == "client"

    # So did the bounds.
    ok, value, _ = harness.call("get_cabinets_type_name", "base", "X", {"limit": 500})
    assert ok is False and "<= 100" in value["message"]

    # And so did the required body field.
    ok, value, _ = harness.call("post_geometry", {"stamp": False})
    assert ok is False and "'from' is required" in value["message"]

    assert harness.sent == []


def test_the_greedy_trailing_param_survives_the_round_trip(exported_document):
    """`name` is the last segment, so the exporter must mark it as such and the client must let a
    "/" through -- that is the whole point of the router's second matching pass."""
    from tests.conftest import Harness
    from pytha_REST.core import luagen
    from pytha_REST.core.contract import build_contract

    contract, _ = build_contract(exported_document)
    source, _ = luagen.generate(contract, namespace="rt_client")
    harness = Harness(
        source,
        "rt_client",
        [{"address": "a1", "caption": "Service", "description": ""}],
        lambda subject, value: (True, {"status": 200, "ok": True, "body": {}}),
    )

    ok, _, _ = harness.call("get_cabinets_type_name", "base", "Kitchen/Upper")
    assert ok is True
    assert harness.sent[0]["subject"]["path"] == "/cabinets/base/Kitchen/Upper"

    # But `type` is not the last segment, so a "/" there would shift everything after it.
    ok, value, _ = harness.call("get_cabinets_type_name", "a/b", "X")
    assert ok is False
    assert "must not contain '/'" in value["message"]
