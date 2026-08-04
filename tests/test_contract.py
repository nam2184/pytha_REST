"""Loading and normalising the OpenAPI document."""

from __future__ import annotations

import json

import pytest

from pytha_REST.core.contract import (
    ContractError,
    build_contract,
    load_document,
    path_param_names,
)
from tests.conftest import TOPIC


def test_path_param_names_are_in_path_order():
    assert path_param_names("/cabinets/{type}/{name}") == ["type", "name"]


def test_only_whole_segments_are_parameters():
    """The router matches with `piece:match("^{(.+)}$")`, so a partial brace is a literal."""
    assert path_param_names("/a{b}c/{d}") == ["d"]


def test_root_has_no_parameters():
    assert path_param_names("/") == []


def test_parameters_are_ordered_by_the_path_not_the_document(sample_document):
    """openapi.lua sorts the parameters array alphabetically; a positional signature built from
    that order would be silently reversed."""
    contract, _ = build_contract(sample_document)
    operation = next(
        item for item in contract.operations if item.operation_id == "get_things_kind_name"
    )
    assert [param.name for param in operation.path_params] == ["kind", "name"]


def test_only_the_last_segment_is_a_tail_parameter(sample_document):
    contract, _ = build_contract(sample_document)
    by_id = {item.operation_id: item for item in contract.operations}

    trailing = by_id["get_things_kind_name"].path_params
    assert [param.tail for param in trailing] == [False, True]

    # /things/{kind}/parts ends in a literal, so `kind` swallows nothing.
    assert by_id["patch_things_kind_parts"].path_params[0].tail is False


def test_addressing_comes_from_the_x_pymsg_block(sample_document):
    contract, _ = build_contract(sample_document)
    assert contract.topic == TOPIC
    assert contract.api_version == 2
    assert contract.publisher == "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0"


def test_a_missing_topic_is_fatal(sample_document):
    del sample_document["x-pymsg"]
    with pytest.raises(ContractError, match="no pymsg topic"):
        build_contract(sample_document)


def test_a_bare_topic_is_refused(sample_document):
    """A bare topic resolves against the CALLING plugin's guid, so a generated client would always
    find zero handlers."""
    with pytest.raises(ContractError, match="not guid-qualified"):
        build_contract(sample_document, topic="CABINET-API-1")


def test_a_missing_api_version_is_fatal(sample_document):
    del sample_document["x-pymsg"]["api_version"]
    with pytest.raises(ContractError, match="no api_version"):
        build_contract(sample_document, topic=TOPIC)


def test_overrides_win_over_the_document(sample_document):
    contract, _ = build_contract(sample_document, topic="AAAA/OTHER-1", api_version=9)
    assert contract.topic == "AAAA/OTHER-1"
    assert contract.api_version == 9
    # The publisher falls out of the topic when not stated separately.
    assert contract.publisher == "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0"


def test_publisher_defaults_to_the_topic_prefix(sample_document):
    del sample_document["x-pymsg"]["publisher"]
    contract, _ = build_contract(sample_document)
    assert contract.publisher == "70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0"


def test_body_fields_and_required_are_read(sample_document):
    contract, _ = build_contract(sample_document)
    operation = next(
        item for item in contract.operations if item.operation_id == "patch_things_kind_parts"
    )
    assert operation.body_required is True
    required = {field.name for field in operation.body if field.required}
    assert required == {"set"}
    assert {field.name for field in operation.body} == {"set", "rebuild", "dimensions"}


def test_refs_are_resolved_from_components(sample_document):
    contract, _ = build_contract(sample_document)
    operation = next(
        item for item in contract.operations if item.operation_id == "patch_things_kind_parts"
    )
    dimensions = next(field for field in operation.body if field.name == "dimensions")
    assert dimensions.schema["type"] == "object"


def test_a_self_referencing_ref_does_not_recurse_forever():
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "components": {"schemas": {"Node": {"$ref": "#/components/schemas/Node"}}},
        "paths": {
            "/n": {
                "post": {
                    "operationId": "post_n",
                    "requestBody": {
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {"node": {"$ref": "#/components/schemas/Node"}},
                                }
                            }
                        }
                    },
                    "responses": {"200": {"description": "ok"}},
                }
            }
        },
    }
    contract, _ = build_contract(document)
    assert contract.operations[0].body[0].name == "node"


def test_repeated_path_parameter_is_fatal():
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {"/a/{x}/{x}": {"get": {"operationId": "get_a", "responses": {}}}},
    }
    with pytest.raises(ContractError, match="repeats a path parameter"):
        build_contract(document)


def test_undeclared_path_parameter_still_surfaces():
    """The router reports every path param as a required string even when a route declares none,
    so an absent descriptor is normal rather than an error."""
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {"/a/{x}": {"get": {"operationId": "get_a_x", "responses": {}}}},
    }
    contract, _ = build_contract(document)
    assert [param.name for param in contract.operations[0].path_params] == ["x"]
    assert contract.operations[0].path_params[0].schema["type"] == "string"


def test_an_overridden_shared_parameter_appears_exactly_once():
    """The override must REPLACE the inherited parameter, not sit alongside it.

    Asserting only the resulting type would pass even if both copies survived, because the
    operation's copy happens to be emitted last and win. The count is what pins the behaviour.
    """
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {
            "/a": {
                "parameters": [{"name": "f", "in": "query", "schema": {"type": "string"}}],
                "get": {
                    "operationId": "get_a",
                    "parameters": [{"name": "f", "in": "query", "schema": {"type": "integer"}}],
                    "responses": {},
                },
            }
        },
    }
    contract, _ = build_contract(document)
    query = contract.operations[0].query
    assert [field.name for field in query] == ["f"]
    assert query[0].schema["type"] == "integer"


def test_override_is_keyed_on_name_and_location_together():
    """The same name may legally sit in both the path and the query, so claiming it in one must not
    drop it from the other."""
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {
            "/a/{f}": {
                "parameters": [
                    {"name": "f", "in": "path", "required": True, "schema": {"type": "string"}},
                    {"name": "f", "in": "query", "schema": {"type": "string"}},
                ],
                "get": {
                    "operationId": "get_a_f",
                    "parameters": [
                        {"name": "f", "in": "query", "schema": {"type": "integer"}}
                    ],
                    "responses": {},
                },
            }
        },
    }
    contract, _ = build_contract(document)
    operation = contract.operations[0]
    assert [param.name for param in operation.path_params] == ["f"]
    assert [field.name for field in operation.query] == ["f"]
    assert operation.query[0].schema["type"] == "integer"


def test_header_parameters_are_skipped_with_a_warning():
    """The pymsg transport has no headers; the envelope is what a header would have been used for."""
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {
            "/a": {
                "get": {
                    "operationId": "get_a",
                    "parameters": [{"name": "X-Trace", "in": "header", "schema": {"type": "string"}}],
                    "responses": {},
                }
            }
        },
    }
    contract, warnings = build_contract(document)
    assert contract.operations[0].query == []
    assert any("header" in warning for warning in warnings)


def test_success_status_is_the_lowest_2xx():
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {
            "/a": {
                "post": {
                    "operationId": "post_a",
                    "responses": {"201": {"description": "made"}, "409": {"description": "no"}},
                }
            }
        },
    }
    contract, _ = build_contract(document)
    assert contract.operations[0].success_status == 201


def test_missing_operation_id_is_derived_like_the_router():
    document = {
        "info": {"title": "T", "version": "1"},
        "x-pymsg": {"topic": TOPIC, "api_version": 2},
        "paths": {"/cabinets/{type}": {"get": {"responses": {}}}},
    }
    contract, warnings = build_contract(document)
    assert contract.operations[0].operation_id == "get_cabinets_type"
    assert any("derived" in warning for warning in warnings)


def test_a_document_with_no_paths_is_fatal():
    with pytest.raises(ContractError, match="no paths"):
        build_contract({"info": {}, "x-pymsg": {"topic": TOPIC, "api_version": 2}, "paths": {}})


def test_load_document_reports_a_missing_file(tmp_path):
    with pytest.raises(ContractError, match="no such file"):
        load_document(tmp_path / "nope.json")


def test_load_document_reports_bad_json(tmp_path):
    target = tmp_path / "bad.json"
    target.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ContractError, match="not valid JSON"):
        load_document(target)


def test_the_real_document_loads(real_document):
    contract, _ = build_contract(real_document)
    assert len(contract.operations) == 13
    ids = {operation.operation_id for operation in contract.operations}
    assert "get_cabinets_type_name" in ids
    assert "patch_types_key_overrides" in ids
