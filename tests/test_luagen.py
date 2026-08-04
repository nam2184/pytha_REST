"""The emitter's building blocks, and properties of the source it writes."""

from __future__ import annotations

import pytest

from pytha_REST.core.contract import build_contract
from pytha_REST.core.luagen import build_path_parts, generate, lua_string, lua_value
from tests.conftest import TOPIC, generate_source


# ---------------------------------------------------------------------------
# Literals
# ---------------------------------------------------------------------------


def test_lua_string_escapes_quotes_and_backslashes():
    assert lua_string('a"b\\c') == '"a\\"b\\\\c"'


def test_lua_string_uses_mnemonics_where_they_exist():
    assert lua_string("a\tb\nc") == '"a\\tb\\nc"'


def test_lua_string_pads_numeric_escapes():
    """Lua reads up to three digits after a backslash, so an unpadded \\1 before a literal 0 would
    be parsed as \\10."""
    assert lua_string("\x010") == '"\\0010"'


def test_lua_value_renders_json_shapes():
    assert lua_value(None) == "nil"
    assert lua_value(True) == "true"
    assert lua_value(7) == "7"
    assert lua_value([1, "a"]) == '{ 1, "a" }'
    assert lua_value({"b": 1, "a": 2}) == "{ a = 2, b = 1 }"


def test_lua_value_quotes_non_identifier_keys():
    assert lua_value({"a-b": 1}) == '{ ["a-b"] = 1 }'


# ---------------------------------------------------------------------------
# Path building
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path,order,expected",
    [
        ("/", [], ["/"]),
        ("/types", [], ["/types"]),
        ("/cabinets/{type}", ["type"], ["/cabinets/", 1]),
        ("/cabinets/{type}/{name}", ["type", "name"], ["/cabinets/", 1, "/", 2]),
        ("/types/{key}/overrides", ["key"], ["/types/", 1, "/overrides"]),
        ("/openapi.json", [], ["/openapi.json"]),
    ],
)
def test_path_parts(path, order, expected):
    assert build_path_parts(path, order) == expected


def test_path_parts_use_the_given_order_not_appearance():
    """Indices point into the positional argument list, which is path order by construction."""
    assert build_path_parts("/a/{x}/{y}", ["x", "y"]) == ["/a/", 1, "/", 2]


# ---------------------------------------------------------------------------
# Emitted source
# ---------------------------------------------------------------------------


def test_the_namespace_is_created_defensively(sample_document):
    source = generate_source(sample_document, namespace="my_client")
    assert "if not my_client then my_client = {} end" in source
    assert source.rstrip().endswith("return my_client")


def test_only_table_writes_happen_at_file_scope(sample_document):
    """PYTHA executes every .lua before any api exists, so the top level must not CALL anything.

    Textual check only; ``test_loads_with_no_apis_present`` in test_client_runtime.py proves the
    property by actually executing the file in a runtime with no pymsg or pyio at all.
    """
    source = generate_source(sample_document)
    assert "M.TOPIC = " in source
    # The only file-scope statements are the namespace guard, plain assignments and declarations.
    for line in source.split("\n"):
        if line.startswith(("\t", " ", "-", "M.", "SPECS", "local", "function", "end", "return", "")):
            continue
        pytest.fail(f"unexpected file-scope statement: {line!r}")


def test_the_topic_is_embedded_guid_qualified(sample_document):
    source = generate_source(sample_document)
    assert f'M.TOPIC = "{TOPIC}"' in source
    assert "M.API_VERSION = 2" in source


def test_one_function_per_operation(sample_document):
    source = generate_source(sample_document)
    for name in ("get_root", "get_things_kind_name", "patch_things_kind_parts"):
        assert f"function M.{name}(" in source
        assert f"SPECS.{name} = {{" in source


def test_signatures_are_path_params_then_opts(sample_document):
    source = generate_source(sample_document)
    assert "function M.get_things_kind_name(kind, name, opts)" in source
    assert "function M.patch_things_kind_parts(kind, opts)" in source
    assert "function M.get_root(opts)" in source


def test_a_shadowing_path_param_is_renamed(real_document):
    """`/cabinets/{type}` would otherwise shadow the type() the validator calls."""
    source = generate_source(real_document, namespace="c", topic=TOPIC, api_version=2)
    assert "function M.get_cabinets_type(type_, opts)" in source
    assert "function M.get_cabinets_type_name(type_, name, opts)" in source


def test_tail_flags_are_emitted(sample_document):
    source = generate_source(sample_document)
    assert '{ name = "kind", tail = false }, { name = "name", tail = true }' in source


def test_array_enum_becomes_a_per_item_check_with_a_warning(sample_document):
    contract, _ = build_contract(sample_document)
    source, warnings = generate(contract, namespace="c")
    assert "allowed_items" in source
    assert any("per ITEM" in warning for warning in warnings)


def test_required_fields_are_listed(sample_document):
    source = generate_source(sample_document)
    assert 'required_query = { "mode" }' in source
    assert 'required_body = { "set" }' in source
    assert "body_required = true" in source


def test_accepts_lists_every_field_for_the_error_message(sample_document):
    source = generate_source(sample_document)
    assert 'accepts = "limit, mode, sources"' in source


def test_the_validator_is_emitted_once(sample_document):
    """40 routes must not mean 40 copies of the validator; PYTHA plugins run under an instruction
    budget."""
    source = generate_source(sample_document)
    assert source.count("local function check_field(") == 1
    assert source.count("local function path_segment(") == 1


def test_operations_table_is_emitted(sample_document):
    source = generate_source(sample_document)
    assert "M.OPERATIONS = {" in source
    assert 'id = "get_root"' in source


def test_the_header_warns_about_unenforced_patterns(sample_document):
    source = generate_source(sample_document)
    assert "pattern" in source.split("if not")[0]


def test_generated_source_ends_with_a_newline(sample_document):
    assert generate_source(sample_document).endswith("\n")
