"""Read an OpenAPI 3.1 document exported by schemagen into a codegen-ready model.

This is the only module that knows the document's shape. Everything downstream works on the
dataclasses below, so a future input format (a raw ``GET /routes`` contract dump, say) means a
second loader here and no change anywhere else.

Two things are deliberately NOT taken from the OpenAPI structures:

* **Path parameter order.** ``openapi.lua`` sorts the ``parameters`` array alphabetically, so
  ``/cabinets/{type}/{name}`` lists ``name`` before ``type``. Order is not semantic in OpenAPI, so
  that is legal -- but a generated positional signature would be silently reversed. Order comes
  from the path string, which is the only place it actually exists.
* **The pymsg topic.** Per-operation ``x-topic`` is the ROUTE's internal label ("api"/"ui"), not a
  pymsg topic. The real, guid-qualified topic comes from the root ``x-pymsg`` block.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: A path segment is a parameter iff it is *entirely* ``{name}`` -- matching pymsg/serve.lua's
#: ``piece:match("^{(.+)}$")``. ``/a{b}c`` is a literal segment to the router, not a parameter.
_SEGMENT_PARAM = re.compile(r"^\{(.+)\}$")

#: Every method OpenAPI defines on a path item, in the order a reader expects them rather than the
#: order the JSON happens to use. All of them are generated: whether a given transport accepts
#: ``trace`` is the service's business, and silently dropping an operation the document declared
#: would be worse than emitting one the router refuses.
_METHOD_ORDER = ["get", "post", "put", "patch", "delete", "head", "options", "trace"]


class ContractError(Exception):
    """The document cannot be turned into a client, and saying why is more useful than a guess."""


@dataclass
class Field:
    """One query or body field."""

    name: str
    schema: dict[str, Any]
    required: bool = False

    @property
    def description(self) -> str | None:
        value = self.schema.get("description")
        return value if isinstance(value, str) else None


@dataclass
class PathParam:
    """One ``{name}`` segment, in path order."""

    name: str
    schema: dict[str, Any]
    #: True when this is the LAST segment of the path. pymsg/serve.lua lets a trailing parameter
    #: swallow the remainder of the path, so a trailing value may contain "/" and a non-trailing
    #: one may not -- the generated client enforces exactly that asymmetry.
    tail: bool = False

    @property
    def description(self) -> str | None:
        value = self.schema.get("description")
        return value if isinstance(value, str) else None


@dataclass
class Operation:
    method: str
    path: str
    operation_id: str
    path_params: list[PathParam] = field(default_factory=list)
    query: list[Field] = field(default_factory=list)
    body: list[Field] = field(default_factory=list)
    body_required: bool = False
    summary: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    success_status: int = 200
    deprecated: bool = False
    mutating: bool = False
    needs_session: bool = False
    needs_geometry: bool = False

    @property
    def route(self) -> str:
        return f"{self.method} {self.path}"


@dataclass
class Contract:
    title: str
    version: str
    publisher: str | None
    topic: str
    api_version: Any
    operations: list[Operation] = field(default_factory=list)
    source: str = "openapi.json"


def load_document(path: str | Path) -> dict[str, Any]:
    """Read and parse the document, with errors that name the file."""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ContractError(f"no such file: {target}") from None
    except OSError as exc:
        raise ContractError(f"could not read {target}: {exc}") from None
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError(f"{target} is not valid JSON: {exc}") from None
    if not isinstance(document, dict):
        raise ContractError(f"{target} must hold a JSON object, got {type(document).__name__}")
    return document


def path_param_names(path: str) -> list[str]:
    """The ``{name}`` segments of a path, in path order.

    Only whole segments count, so this matches what the router will actually bind.
    """
    names = []
    for piece in path.split("/"):
        match = _SEGMENT_PARAM.match(piece)
        if match:
            names.append(match.group(1))
    return names


def _resolve(schema: Any, document: dict[str, Any], _seen: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Follow ``$ref`` into ``components/schemas``, leaving unresolvable refs as-is.

    Cycle-safe: a ref chain that returns to something already followed stops rather than
    recursing, because a self-referencing DTO is legal and must not hang the generator.
    """
    if not isinstance(schema, dict):
        return {}
    ref = schema.get("$ref")
    if not isinstance(ref, str):
        return schema
    if ref in _seen:
        return {}
    prefix = "#/components/schemas/"
    if not ref.startswith(prefix):
        return {}
    target = document.get("components", {}).get("schemas", {}).get(ref[len(prefix):])
    if not isinstance(target, dict):
        return {}
    return _resolve(target, document, _seen | {ref})


def _default_operation_id(method: str, path: str) -> str:
    """Mirror pymsg/serve.lua's ``default_operation_id`` so ids match with or without the doc.

    Lua's ``[^%w]+`` is alphanumerics only, hence the explicit character class here rather than
    Python's ``\\W``, which also keeps underscores.
    """
    slug = path.replace("{", "").replace("}", "")
    slug = re.sub(r"[^0-9A-Za-z]+", "_", slug).strip("_")
    return f"{method.lower()}_{slug or 'root'}"


def _success_status(responses: Any, warnings: list[str], route: str) -> int:
    """The lowest declared 2xx, since that is the one a handler returns on the happy path."""
    if not isinstance(responses, dict):
        return 200
    codes = []
    for key in responses:
        try:
            code = int(key)
        except (TypeError, ValueError):
            continue
        if 200 <= code < 300:
            codes.append(code)
    if not codes:
        return 200
    return min(codes)


def _fields_from_body(operation: dict[str, Any], document: dict[str, Any]) -> tuple[list[Field], bool]:
    body = operation.get("requestBody")
    if not isinstance(body, dict):
        return [], False
    content = body.get("content")
    if not isinstance(content, dict):
        return [], False
    media = content.get("application/json")
    if not isinstance(media, dict):
        return [], False
    schema = _resolve(media.get("schema"), document)
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return [], bool(body.get("required"))
    required = schema.get("required")
    required_set = set(required) if isinstance(required, list) else set()
    fields = [
        Field(name=name, schema=_resolve(node, document), required=name in required_set)
        for name, node in sorted(properties.items())
    ]
    return fields, bool(body.get("required"))


def _merged_parameters(node: dict[str, Any], shared: Any) -> list[Any]:
    """Path-item ``parameters`` apply to every operation on that path; the operation's own win.

    OpenAPI keys the override on the (name, in) pair, not on name alone -- the same name may legally
    appear once in the path and once in the query.
    """
    own = node.get("parameters") or []
    if not isinstance(shared, list) or not shared:
        return list(own) if isinstance(own, list) else []
    if not isinstance(own, list):
        own = []
    claimed = {
        (item.get("name"), item.get("in")) for item in own if isinstance(item, dict)
    }
    inherited = [
        item
        for item in shared
        if isinstance(item, dict) and (item.get("name"), item.get("in")) not in claimed
    ]
    return inherited + list(own)


def _build_operation(
    method: str,
    path: str,
    node: dict[str, Any],
    document: dict[str, Any],
    warnings: list[str],
    shared_parameters: Any = None,
) -> Operation:
    route = f"{method.upper()} {path}"
    order = path_param_names(path)
    if len(set(order)) != len(order):
        raise ContractError(
            f"{route} repeats a path parameter name; the router binds only the first, "
            "so the pattern is ambiguous and cannot be generated"
        )

    # Parameters, indexed by name so the path's order can drive the signature.
    declared: dict[str, dict[str, Any]] = {}
    query: list[Field] = []
    for parameter in _merged_parameters(node, shared_parameters):
        if not isinstance(parameter, dict):
            continue
        name = parameter.get("name")
        if not isinstance(name, str):
            continue
        location = parameter.get("in")
        schema = _resolve(parameter.get("schema"), document)
        if location == "path":
            declared[name] = schema
        elif location == "query":
            query.append(Field(name=name, schema=schema, required=parameter.get("required") is True))
        else:
            warnings.append(
                f"{route}: parameter '{name}' is in '{location}', which the pymsg transport has "
                "no equivalent for (there are no headers); it was skipped"
            )
    query.sort(key=lambda item: item.name)

    for name in order:
        if name not in declared:
            # The router surfaces every path param as a required string even when a route
            # declares nothing, so an absent descriptor is normal, not an error.
            declared[name] = {"type": "string"}

    segments = [piece for piece in path.split("/") if piece]
    tail_name = None
    if segments:
        match = _SEGMENT_PARAM.match(segments[-1])
        if match:
            tail_name = match.group(1)

    path_params = [
        PathParam(name=name, schema=declared[name], tail=(name == tail_name)) for name in order
    ]
    body, body_required = _fields_from_body(node, document)

    operation_id = node.get("operationId")
    if not isinstance(operation_id, str) or not operation_id:
        operation_id = _default_operation_id(method, path)
        warnings.append(f"{route}: no operationId in the document; derived '{operation_id}'")

    tags = node.get("tags")
    return Operation(
        method=method.upper(),
        path=path,
        operation_id=operation_id,
        path_params=path_params,
        query=query,
        body=body,
        body_required=body_required,
        summary=node.get("summary") if isinstance(node.get("summary"), str) else None,
        description=node.get("description") if isinstance(node.get("description"), str) else None,
        tags=[tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [],
        success_status=_success_status(node.get("responses"), warnings, route),
        deprecated=node.get("deprecated") is True,
        mutating=node.get("x-mutating") is True,
        needs_session=node.get("x-needs-session") is True,
        needs_geometry=node.get("x-needs-geometry") is True,
    )


def build_contract(
    document: dict[str, Any],
    *,
    topic: str | None = None,
    publisher: str | None = None,
    api_version: Any = None,
    source: str = "openapi.json",
) -> tuple[Contract, list[str]]:
    """Turn a parsed document into a :class:`Contract`.

    ``topic`` / ``publisher`` / ``api_version`` override the root ``x-pymsg`` block, which is how
    a document exported before that block existed can still be generated from.

    Returns the contract and a list of non-fatal warnings worth showing the user.
    """
    warnings: list[str] = []

    addressing = document.get("x-pymsg")
    if not isinstance(addressing, dict):
        addressing = {}

    resolved_topic = topic or addressing.get("topic")
    if not isinstance(resolved_topic, str) or not resolved_topic:
        raise ContractError(
            "the document carries no pymsg topic, so a generated client would have nothing to "
            "address.\n"
            "Either re-export it from a plugin with the x-pymsg block (pytha_REST/openapi.lua), or "
            "pass --topic 'PUBLISHER-GUID/TOPIC' explicitly."
        )
    if "/" not in resolved_topic:
        # A bare topic resolves against the CALLING plugin's guid (.wiki/pymsg.md), so a client in
        # any other plugin would look up a topic its own guid never published and find nothing.
        raise ContractError(
            f"topic '{resolved_topic}' is not guid-qualified. A generated client lives in a "
            "DIFFERENT plugin, and pymsg resolves a bare topic against the caller's own guid -- "
            "so this would always find zero handlers. Use the long form 'PUBLISHER-GUID/TOPIC'."
        )

    resolved_publisher = publisher or addressing.get("publisher")
    if not isinstance(resolved_publisher, str) or not resolved_publisher:
        resolved_publisher = resolved_topic.split("/", 1)[0]

    resolved_version = api_version if api_version is not None else addressing.get("api_version")
    if resolved_version is None:
        raise ContractError(
            "the document carries no api_version, and the router rejects any message whose "
            "envelope omits it (pymsg/serve.lua returns unsupported_version).\n"
            "Re-export with the x-pymsg block, or pass --api-version N."
        )

    info = document.get("info") if isinstance(document.get("info"), dict) else {}
    paths = document.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise ContractError("the document declares no paths, so there is nothing to generate")

    operations: list[Operation] = []
    for path in sorted(paths):
        node = paths[path]
        if not isinstance(node, dict):
            continue
        shared = node.get("parameters")
        present = [method for method in _METHOD_ORDER if isinstance(node.get(method), dict)]
        for method in present:
            operations.append(
                _build_operation(method, path, node[method], document, warnings, shared)
            )

    if not operations:
        raise ContractError("the document declares paths but no operations on them")

    contract = Contract(
        title=str(info.get("title") or "pymsg API"),
        version=str(info.get("version") or "0"),
        publisher=resolved_publisher,
        topic=resolved_topic,
        api_version=resolved_version,
        operations=operations,
        source=source,
    )
    return contract, warnings
