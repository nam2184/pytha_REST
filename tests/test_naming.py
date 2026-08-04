"""Lua-safe names and the collisions that must not be emitted."""

from __future__ import annotations

import pytest

from pytha_REST.core.contract import ContractError, build_contract
from pytha_REST.core.naming import is_lua_identifier, lua_argument_name, validate
from tests.conftest import TOPIC


def _document(paths: dict) -> dict:
    return {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": paths,
    }


@pytest.mark.parametrize(
    "name,expected",
    [
        ("kind", "kind"),
        ("type", "type_"),          # shadows the type() the validator calls
        ("table", "table_"),
        ("end", "end_"),            # a Lua keyword is a syntax error bare
        ("nil", "nil_"),
        ("my-param", "my_param"),
        ("2nd", "_2nd"),
        ("pytha", "pytha_"),        # a PYTHA namespace
    ],
)
def test_argument_names_are_made_safe(name, expected):
    assert lua_argument_name(name) == expected


def test_is_lua_identifier_rejects_keywords_and_punctuation():
    assert is_lua_identifier("get_types") is True
    assert is_lua_identifier("function") is False
    assert is_lua_identifier("get types") is False
    assert is_lua_identifier("2nd") is False


def test_duplicate_operation_ids_are_fatal():
    """M.<id> is assigned per operation, so a duplicate silently makes one route unreachable."""
    document = _document(
        {
            "/a": {"get": {"operationId": "same", "responses": {}}},
            "/b": {"get": {"operationId": "same", "responses": {}}},
        }
    )
    contract, _ = build_contract(document)
    with pytest.raises(ContractError, match="used by both"):
        validate(contract)


def test_an_unusable_operation_id_is_fatal():
    document = _document({"/a": {"get": {"operationId": "get a", "responses": {}}}})
    contract, _ = build_contract(document)
    with pytest.raises(ContractError, match="not a valid Lua identifier"):
        validate(contract)


def test_a_field_in_both_query_and_body_is_fatal():
    """The flat opts table cannot tell them apart, and a precedence rule would just hide it."""
    document = _document(
        {
            "/a": {
                "post": {
                    "operationId": "post_a",
                    "parameters": [{"name": "mode", "in": "query", "schema": {"type": "string"}}],
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {"type": "object", "properties": {"mode": {"type": "string"}}}
                            }
                        }
                    },
                    "responses": {},
                }
            }
        }
    )
    contract, _ = build_contract(document)
    with pytest.raises(ContractError, match="both query and body"):
        validate(contract)


def test_a_path_parameter_may_share_a_name_with_a_query_field():
    """No conflict: path parameters are positional, so they never appear in opts."""
    document = _document(
        {
            "/a/{mode}": {
                "get": {
                    "operationId": "get_a_mode",
                    "parameters": [
                        {"name": "mode", "in": "path", "required": True, "schema": {"type": "string"}},
                        {"name": "mode2", "in": "query", "schema": {"type": "string"}},
                    ],
                    "responses": {},
                }
            }
        }
    )
    contract, _ = build_contract(document)
    validate(contract)  # must not raise


def test_the_real_contract_passes_validation(real_document):
    contract, _ = build_contract(real_document)
    validate(contract)
