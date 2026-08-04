"""Is the generator actually generic? Nasty documents in, valid Lua or a clear refusal out.

Every case here must land in exactly one of two buckets:

* **COMPILES** -- the generator produces Lua that a real interpreter parses.
* **REJECTED** -- the generator refuses with an error naming the problem.

Silently emitting Lua that parses but misbehaves is the failure mode this file exists to prevent,
so the cases that used to do exactly that have their own behavioural tests at the bottom. Each of
those is a bug this suite caught:

* a newline in a ``summary`` ended the ``---`` comment and turned prose into code;
* an ``operationId`` of ``invoke`` replaced the client's own dispatcher with a wrapper that called
  itself;
* a path parameter named ``opts`` produced ``function M.op(opts, opts)`` -- legal Lua where the
  second binding wins, so the path value vanished;
* a path parameter named ``M`` shadowed the module local, so the wrapper indexed a string.
"""

from __future__ import annotations

import pytest

from pytha_REST.core import luagen
from pytha_REST.core.contract import ContractError, build_contract
from pytha_REST.core.naming import validate
from tests.conftest import Harness, compile_lua

TOPIC = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE/SVC-1"
PYMSG = {"topic": TOPIC, "api_version": 2}


def doc(paths, **extra):
    base = {
        "openapi": "3.1.0",
        "info": {"title": "Torture", "version": "1"},
        "x-pymsg": PYMSG,
        "paths": paths,
    }
    base.update(extra)
    return base


def op(operation_id=None, **extra):
    node = {"responses": {"200": {"description": "ok"}}}
    if operation_id:
        node["operationId"] = operation_id
    node.update(extra)
    return node


def q(name, **schema):
    return {"name": name, "in": "query", "schema": schema}


def p(name, **schema):
    return {"name": name, "in": "path", "required": True, "schema": schema or {"type": "string"}}


def body(properties, required=None, body_required=False):
    schema = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return {"required": body_required, "content": {"application/json": {"schema": schema}}}


# ---------------------------------------------------------------------------
# Must generate valid Lua
# ---------------------------------------------------------------------------

COMPILES: dict[str, dict] = {
    # -- path shapes
    "root only": doc({"/": {"get": op("get_root")}}),
    "single segment": doc({"/types": {"get": op("get_types")}}),
    "adjacent params": doc({"/a/{x}/{y}/{z}": {"get": op("g", parameters=[p("x"), p("y"), p("z")])}}),
    "param first": doc({"/{id}": {"get": op("g", parameters=[p("id")])}}),
    "param then literal": doc({"/a/{x}/tail": {"get": op("g", parameters=[p("x")])}}),
    "deep nesting": doc({"/a/b/c/d/e/{f}/g/{h}": {"get": op("g", parameters=[p("f"), p("h")])}}),
    "dots and dashes": doc({"/open-api.v2.json": {"get": op("g")}}),
    "partial braces are literal": doc({"/a{b}c/{d}": {"get": op("g", parameters=[p("d")])}}),
    "trailing slash": doc({"/a/": {"get": op("g")}}),
    "unicode path": doc({"/café/{nøm}": {"get": op("g", parameters=[p("nøm")])}}),
    # -- methods
    "all methods one path": doc(
        {
            "/r": {
                method: op(f"{method}_r")
                for method in ["get", "post", "put", "patch", "delete", "head", "options"]
            }
        }
    ),
    "trace method": doc({"/r": {"trace": op("trace_r"), "get": op("get_r")}}),
    "path item shared parameters": doc(
        {
            "/a/{id}": {
                "parameters": [p("id"), q("shared", type="string")],
                "get": op("get_a_id"),
                "post": op("post_a_id"),
            }
        }
    ),
    "operation overrides a shared parameter": doc(
        {
            "/a": {
                "parameters": [q("f", type="string")],
                "get": op("get_a", parameters=[q("f", type="integer")]),
            }
        }
    ),
    "path item summary is not a method": doc(
        {"/a": {"summary": "shared", "description": "d", "get": op("get_a")}}
    ),
    # -- adversarial names
    "param named type": doc({"/a/{type}": {"get": op("g", parameters=[p("type")])}}),
    "param named end": doc({"/a/{end}": {"get": op("g", parameters=[p("end")])}}),
    "param named opts": doc({"/a/{opts}": {"get": op("g", parameters=[p("opts")])}}),
    "param named M": doc({"/a/{M}": {"get": op("g", parameters=[p("M")])}}),
    "param named SPECS": doc({"/a/{SPECS}": {"get": op("g", parameters=[p("SPECS")])}}),
    "param with dash": doc({"/a/{my-id}": {"get": op("g", parameters=[p("my-id")])}}),
    "param unicode": doc({"/a/{nåme}": {"get": op("g", parameters=[p("nåme")])}}),
    "colliding safe names": doc(
        {"/a/{opts}/{opts_}": {"get": op("g", parameters=[p("opts"), p("opts_")])}}
    ),
    # -- comment and literal injection
    "summary with newline": doc({"/x": {"get": op("g", summary="line one\nline two")}}),
    "summary with CR": doc({"/x": {"get": op("g", summary="line one\rline two")}}),
    "summary with CRLF": doc({"/x": {"get": op("g", summary="a\r\nb")}}),
    "summary with quote": doc({"/x": {"get": op("g", summary='he said "hi"')}}),
    "summary with backslash": doc({"/x": {"get": op("g", summary="a\\b")}}),
    "summary with lua comment": doc({"/x": {"get": op("g", summary="-- not code ]]")}}),
    "summary with long bracket": doc({"/x": {"get": op("g", summary="]] --[[ x")}}),
    "description with newlines": doc({"/x": {"get": op("g", description="one\ntwo\nthree")}}),
    "field description newline": doc(
        {"/x": {"get": op("g", parameters=[q("f", type="string", description="a\nb")])}}
    ),
    "enum with quotes": doc(
        {"/x": {"get": op("g", parameters=[q("f", type="string", enum=['a"b', "c\\d"])])}}
    ),
    "field name with dash": doc({"/x": {"get": op("g", parameters=[q("my-field", type="string")])}}),
    "field name with dot": doc({"/x": {"get": op("g", parameters=[q("a.b", type="string")])}}),
    "field name unicode": doc({"/x": {"get": op("g", parameters=[q("féld", type="string")])}}),
    "title with quotes": doc({"/x": {"get": op("g")}}, info={"title": 'A "Q" \\ B', "version": "1"}),
    # -- types
    "nullable": doc({"/x": {"get": op("g", parameters=[q("f", type=["string", "null"])])}}),
    "multi type": doc({"/x": {"get": op("g", parameters=[q("f", type=["string", "number"])])}}),
    "no type": doc({"/x": {"get": op("g", parameters=[q("f", description="untyped")])}}),
    "oneOf is not understood": doc(
        {"/x": {"get": op("g", parameters=[q("f", oneOf=[{"type": "string"}])])}}
    ),
    "allOf is not understood": doc(
        {"/x": {"get": op("g", parameters=[q("f", allOf=[{"type": "string"}])])}}
    ),
    "enum numbers": doc({"/x": {"get": op("g", parameters=[q("f", type="integer", enum=[1, 2])])}}),
    "enum booleans": doc({"/x": {"get": op("g", parameters=[q("f", type="boolean", enum=[True])])}}),
    "enum mixed with null": doc({"/x": {"get": op("g", parameters=[q("f", enum=[1, "a", True, None])])}}),
    "const": doc({"/x": {"get": op("g", parameters=[q("f", type="string", const="k")])}}),
    "float bounds": doc(
        {"/x": {"get": op("g", parameters=[q("f", type="number", minimum=0.5, maximum=1e10, multipleOf=0.25)])}}
    ),
    "negative bounds": doc(
        {"/x": {"get": op("g", parameters=[q("f", type="integer", minimum=-100, maximum=-1)])}}
    ),
    "huge number": doc({"/x": {"get": op("g", parameters=[q("f", type="integer", maximum=2**62)])}}),
    "array of arrays": doc(
        {"/x": {"get": op("g", parameters=[q("f", type="array", items={"type": "array"})])}}
    ),
    "pattern is carried not enforced": doc(
        {"/x": {"get": op("g", parameters=[q("f", type="string", pattern="^[a-z]+$")])}}
    ),
    # -- bodies
    "body required": doc({"/x": {"post": op("g", requestBody=body({"a": {"type": "string"}}, ["a"], True))}}),
    "body no properties": doc(
        {"/x": {"post": op("g", requestBody={"required": True, "content": {"application/json": {"schema": {"type": "object"}}}})}}
    ),
    "body non json only": doc(
        {"/x": {"post": op("g", requestBody={"content": {"text/plain": {"schema": {"type": "string"}}}})}}
    ),
    "body is an array": doc(
        {"/x": {"post": op("g", requestBody={"content": {"application/json": {"schema": {"type": "array"}}}})}}
    ),
    "body empty content": doc({"/x": {"post": op("g", requestBody={"content": {}})}}),
    # -- refs
    "ref chain": doc(
        {"/x": {"post": op("g", requestBody=body({"a": {"$ref": "#/components/schemas/A"}}))}},
        components={"schemas": {"A": {"$ref": "#/components/schemas/B"}, "B": {"type": "object"}}},
    ),
    "dangling ref": doc(
        {"/x": {"post": op("g", requestBody=body({"a": {"$ref": "#/components/schemas/Nope"}}))}},
        components={"schemas": {}},
    ),
    "external ref": doc({"/x": {"post": op("g", requestBody=body({"a": {"$ref": "other.json#/A"}}))}}),
    "circular ref": doc(
        {"/x": {"post": op("g", requestBody=body({"a": {"$ref": "#/components/schemas/A"}}))}},
        components={"schemas": {"A": {"$ref": "#/components/schemas/A"}}},
    ),
    "parameter is itself a ref": doc(
        {"/x": {"get": op("g", parameters=[{"$ref": "#/components/parameters/F"}])}},
        components={"parameters": {"F": {"name": "f", "in": "query", "schema": {"type": "string"}}}},
    ),
    # -- structure
    "no responses": doc({"/x": {"get": {"operationId": "g"}}}),
    "default response only": doc({"/x": {"get": {"operationId": "g", "responses": {"default": {"description": "d"}}}}}),
    "no info": {"openapi": "3.1.0", "x-pymsg": PYMSG, "paths": {"/x": {"get": op("g")}}},
    "empty tags": doc({"/x": {"get": op("g", tags=[])}}),
    "deprecated": doc({"/x": {"get": op("g", deprecated=True)}}),
    "header param skipped": doc(
        {"/x": {"get": op("g", parameters=[{"name": "X-T", "in": "header", "schema": {"type": "string"}}])}}
    ),
    "declared path param not in path": doc(
        {"/x": {"get": op("g", parameters=[{"name": "ghost", "in": "path", "schema": {"type": "string"}}])}}
    ),
    "undeclared path param": doc({"/a/{x}": {"get": op("g")}}),
    "path item not a dict": doc({"/x": {"get": op("g")}, "/y": "nonsense"}),
    "200 operations": doc(
        {f"/r{index}/{{id}}": {"get": op(f"get_r{index}", parameters=[p("id")])} for index in range(200)}
    ),
}


@pytest.mark.parametrize("name", sorted(COMPILES), ids=sorted(COMPILES))
def test_generates_valid_lua(name):
    contract, _ = build_contract(COMPILES[name])
    validate(contract)
    source, _ = luagen.generate(contract, namespace="c")
    ok, error = compile_lua(source)
    assert ok, f"{name} produced invalid Lua: {error}"


# ---------------------------------------------------------------------------
# Must be refused, with a reason
# ---------------------------------------------------------------------------

REJECTED: dict[str, tuple[dict, str]] = {
    "duplicate operationId": (
        doc({"/a": {"get": op("same")}, "/b": {"get": op("same")}}),
        "used by both",
    ),
    "operationId is a keyword": (doc({"/x": {"get": op("end")}}), "not a valid Lua identifier"),
    "operationId has a space": (doc({"/x": {"get": op("get x")}}), "not a valid Lua identifier"),
    "operationId shadows invoke": (doc({"/x": {"get": op("invoke")}}), "client's own surface"),
    "operationId shadows handlers": (doc({"/x": {"get": op("handlers")}}), "client's own surface"),
    "operationId shadows available": (doc({"/x": {"get": op("available")}}), "client's own surface"),
    "operationId shadows use": (doc({"/x": {"get": op("use")}}), "client's own surface"),
    "operationId shadows hooks": (doc({"/x": {"get": op("hooks")}}), "client's own surface"),
    "operationId shadows middleware": (doc({"/x": {"get": op("middleware")}}), "client's own surface"),
    "operationId shadows list": (doc({"/x": {"get": op("list")}}), "client's own surface"),
    "operationId shadows TOPIC": (doc({"/x": {"get": op("TOPIC")}}), "client's own surface"),
    "operationId shadows OPERATIONS": (doc({"/x": {"get": op("OPERATIONS")}}), "client's own surface"),
    "repeated path param": (doc({"/a/{x}/{x}": {"get": op("g")}}), "repeats a path parameter"),
    "field in query and body": (
        doc(
            {
                "/x": {
                    "post": op(
                        "g",
                        parameters=[q("mode", type="string")],
                        requestBody=body({"mode": {"type": "string"}}),
                    )
                }
            }
        ),
        "both query and body",
    ),
    "no paths": (doc({}), "no paths"),
    "no topic": ({"info": {}, "paths": {"/x": {"get": op("g")}}}, "no pymsg topic"),
    "bare topic": (
        doc({"/x": {"get": op("g")}}, **{"x-pymsg": {"topic": "SVC-1", "api_version": 2}}),
        "not guid-qualified",
    ),
    "no api_version": (
        doc({"/x": {"get": op("g")}}, **{"x-pymsg": {"topic": TOPIC}}),
        "no api_version",
    ),
}


@pytest.mark.parametrize("name", sorted(REJECTED), ids=sorted(REJECTED))
def test_is_refused_with_a_reason(name):
    document, expected = REJECTED[name]
    with pytest.raises(ContractError, match=expected):
        contract, _ = build_contract(document)
        validate(contract)


# ---------------------------------------------------------------------------
# The bugs this file caught -- checked by BEHAVIOUR, since each one compiled fine
# ---------------------------------------------------------------------------


def _run(document, namespace="c"):
    contract, _ = build_contract(document)
    validate(contract)
    source, _ = luagen.generate(contract, namespace=namespace)
    return Harness(
        source,
        namespace,
        [{"address": "a1", "caption": "Svc", "description": ""}],
        lambda subject, value: (True, {"status": 200, "ok": True, "body": {}}),
    )


def test_a_param_named_opts_does_not_eat_the_path_value():
    """`function M.g(opts, opts)` parses, and the second binding wins -- so before the fix the path
    segment silently became the opts table."""
    h = _run(doc({"/a/{opts}": {"get": op("g", parameters=[p("opts")])}}))
    ok, value, _ = h.call("g", "seg")
    assert ok is True, value
    assert h.sent[-1]["subject"]["path"] == "/a/seg"


def test_a_param_named_M_does_not_shadow_the_module():
    """The wrapper body calls M.invoke; a parameter named M made that index a string."""
    h = _run(doc({"/a/{M}": {"get": op("g", parameters=[p("M")])}}))
    ok, value, _ = h.call("g", "seg")
    assert ok is True, value
    assert h.sent[-1]["subject"]["path"] == "/a/seg"


def test_colliding_sanitised_names_stay_distinct():
    """`opts` and `opts_` both sanitise toward `opts_`; both path values must still arrive."""
    h = _run(doc({"/a/{opts}/{opts_}": {"get": op("g", parameters=[p("opts"), p("opts_")])}}))
    ok, value, _ = h.call("g", "one", "two")
    assert ok is True, value
    assert h.sent[-1]["subject"]["path"] == "/a/one/two"


def test_a_newline_in_a_summary_does_not_leak_into_code():
    h = _run(doc({"/x": {"get": op("g", summary="one\ntwo\rthree")}}))
    assert h.call("g")[0] is True


def test_awkward_field_names_are_addressable():
    h = _run(doc({"/x": {"get": op("g", parameters=[q("my-field", type="string"), q("a.b", type="integer")])}}))
    ok, value, _ = h.call("g", {"my-field": "v", "a.b": 3})
    assert ok is True, value
    query = h.sent[-1]["subject"]["query"]
    assert query["my-field"] == "v"
    assert query["a.b"] == 3


def test_an_untyped_field_is_passed_through_unchecked():
    """No declared type is not grounds for rejecting a value the service may well accept."""
    h = _run(doc({"/x": {"get": op("g", parameters=[q("f", description="untyped")])}}))
    assert h.call("g", {"f": "anything"})[0] is True
    assert h.call("g", {"f": 42})[0] is True


def test_an_unknown_type_name_is_not_enforced():
    h = _run(doc({"/x": {"get": op("g", parameters=[q("f", type="bignum")])}}))
    assert h.call("g", {"f": "whatever"})[0] is True


def test_a_dangling_ref_degrades_to_no_constraint():
    h = _run(
        doc(
            {"/x": {"post": op("g", requestBody=body({"a": {"$ref": "#/components/schemas/Nope"}}))}},
            components={"schemas": {}},
        )
    )
    ok, value, _ = h.call("g", {"a": "anything"})
    assert ok is True, value


def test_two_hundred_operations_all_dispatch():
    document = doc(
        {f"/r{index}/{{id}}": {"get": op(f"get_r{index}", parameters=[p("id")])} for index in range(200)}
    )
    h = _run(document)
    assert len(list(h.client.OPERATIONS.values())) == 200
    for index in (0, 99, 199):
        ok, _, _ = h.call(f"get_r{index}", "abc")
        assert ok is True
        assert h.sent[-1]["subject"]["path"] == f"/r{index}/abc"


def test_every_openapi_method_dispatches_to_the_right_verb():
    """Including trace: whether the transport accepts it is the service's call, but an operation the
    document declared must never silently vanish."""
    methods = ["get", "post", "put", "patch", "delete", "head", "options", "trace"]
    h = _run(doc({"/r": {method: op(f"{method}_r") for method in methods}}))
    for method in methods:
        ok, _, _ = h.call(f"{method}_r")
        assert ok is True
        assert h.sent[-1]["subject"]["method"] == method.upper()


def test_shared_path_item_parameters_reach_every_operation():
    """OpenAPI lets a path item declare parameters for all its methods; dropping them would lose a
    path parameter outright."""
    h = _run(
        doc(
            {
                "/a/{id}": {
                    "parameters": [p("id"), q("shared", type="string")],
                    "get": op("get_a_id"),
                    "post": op("post_a_id"),
                }
            }
        )
    )
    for operation_id in ("get_a_id", "post_a_id"):
        ok, value, _ = h.call(operation_id, "seg", {"shared": "v"})
        assert ok is True, value
        assert h.sent[-1]["subject"]["path"] == "/a/seg"
        assert h.sent[-1]["subject"]["query"]["shared"] == "v"


def test_an_operation_parameter_overrides_the_shared_one():
    h = _run(
        doc(
            {
                "/a": {
                    "parameters": [q("f", type="string")],
                    "get": op("get_a", parameters=[q("f", type="integer")]),
                }
            }
        )
    )
    # The operation declared it as an integer, so the shared string must not win.
    assert h.call("get_a", {"f": "text"})[0] is False
    assert h.call("get_a", {"f": 3})[0] is True
