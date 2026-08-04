"""Trace one operation: what would actually go over pymsg, without PYTHA.

This runs the **real generated client** in an embedded Lua interpreter against a stubbed
``pymsg``/``pyio``, then reports the message it produced. Tracing the generated code rather than
recomputing the request in Python is the whole point -- a Python model of the client would agree
with itself and tell you nothing about what the Lua actually does, including its validation.

Needs ``lupa`` (``pip install lupa``). Everything else in pytha-REST is stdlib only, so the dependency
lives here rather than in the generator.
"""

from __future__ import annotations

import json
from typing import Any

from . import luagen
from .contract import Contract, ContractError

#: The stub sits in for the service. It records what it was handed and answers with whatever the
#: caller configured, so all three of the client's failure channels can be traced.
_STUBS = """
_G.__sent = {}
_G.__lookups = 0
_G.pymsg = {
	list_message_handlers = function(topic)
		__lookups = __lookups + 1
		return { { address = __address, caption = "pytha-REST trace", description = "stub" } }
	end,
	send_message = function(topic, address, subject, value)
		__sent[#__sent + 1] = { topic = topic, address = address, subject = subject, value = value }
		return __respond()
	end,
}
-- No persistence during a trace: a remembered address from a real session must not change what is
-- reported here.
_G.pyio = {
	save_values = function() return true end,
	load_values = function() return nil end,
}
"""

TRACE_ADDRESS = "trace-address-1"


class TraceError(Exception):
    """The trace could not be set up (bad operation id, bad arguments, missing lupa)."""


def _from_lua(lupa, value):
    if lupa.lua_type(value) == "table":
        keys = list(value.keys())
        if keys and all(isinstance(key, int) for key in keys):
            return [_from_lua(lupa, value[key]) for key in sorted(keys)]
        return {key: _from_lua(lupa, value[key]) for key in keys}
    return value


def _from_lua_list(lupa, value) -> list:
    """Convert a Lua table known to be an array.

    An EMPTY Lua table is ambiguous -- there is no way to tell an empty array from an empty map --
    and the generic converter has to pick one. Where the shape is known, say so, otherwise a
    ``--json`` consumer sees ``"sent": {}`` for "nothing was sent" and has to handle both types.
    """
    if lupa.lua_type(value) != "table":
        return []
    return [_from_lua(lupa, value[key]) for key in sorted(value.keys())]


def _to_lua(lua, value):
    if isinstance(value, dict):
        return lua.table_from({key: _to_lua(lua, item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return lua.table_from([_to_lua(lua, item) for item in value])
    return value


def parse_token(text: str) -> Any:
    """Read a command-line value as JSON, falling back to a plain string.

    So ``limit=10`` is a number, ``stamp=false`` a boolean, ``from={"type":"base"}`` a table, and
    ``base`` or ``My Unit`` a string. Quoting a numeric string is the one thing this cannot express
    from a shell alone -- use ``key="\\"10\\""`` if a literal "10" is really wanted.
    """
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return text


def split_arguments(tokens: list[str], path_param_count: int) -> tuple[list[Any], dict[str, Any], list[str]]:
    """Split CLI tokens into positional path values and a flat opts table.

    The first ``path_param_count`` tokens are path values, whatever they look like; every token
    after that must be ``key=value``. Consuming positionally first is what lets a path value
    contain an ``=`` without needing to be escaped.
    """
    if len(tokens) < path_param_count:
        raise TraceError(
            f"this operation takes {path_param_count} path parameter(s); got {len(tokens)} "
            "argument(s) in total"
        )
    positional = [parse_token(token) for token in tokens[:path_param_count]]

    notes: list[str] = []
    opts: dict[str, Any] = {}
    for token in tokens[path_param_count:]:
        if "=" not in token:
            raise TraceError(
                f"'{token}' is not a path parameter (this operation takes {path_param_count}) "
                "and is not key=value either"
            )
        key, _, raw = token.partition("=")
        value = parse_token(raw)
        if value is None:
            # A Lua table cannot hold nil, so there is no way to send an explicit null; saying so
            # beats silently dropping the key.
            notes.append(f"{key}=null omitted -- a Lua table cannot hold nil, so null is unsendable")
            continue
        opts[key] = value
    return positional, opts, notes


def _response_channel(response: Any, transport_error: str | None):
    """Pick which of pymsg's two channels the stub answers on.

    Mirrors pymsg/response.lua: a table means the service ran (``true`` for 2xx, ``false`` plus
    ``status`` for 4xx/5xx), while a bare string is pymsg reporting its own delivery failure.
    """
    if transport_error is not None:
        return False, transport_error
    if response is None:
        return True, {"status": 200, "ok": True, "api_version": 2, "body": {}}
    if not isinstance(response, dict):
        raise TraceError("--response must be a JSON object")
    status = response.get("status")
    failed = response.get("ok") is False or (isinstance(status, int) and status >= 400)
    return (not failed), response


def trace(
    contract: Contract,
    *,
    namespace: str,
    operation_id: str,
    tokens: list[str],
    response: Any = None,
    transport_error: str | None = None,
    no_handler: bool = False,
) -> dict[str, Any]:
    """Run one operation through the generated client and report what happened."""
    try:
        import lupa
    except ImportError:  # pragma: no cover - environment dependent
        raise TraceError(
            "tracing needs a Lua interpreter, because it runs the generated client rather than "
            "a Python imitation of it. Install it with: pip install lupa"
        ) from None

    operation = next(
        (item for item in contract.operations if item.operation_id == operation_id), None
    )
    if operation is None:
        available = ", ".join(sorted(item.operation_id for item in contract.operations))
        raise TraceError(f"no operation '{operation_id}'. Available: {available}")

    positional, opts, notes = split_arguments(tokens, len(operation.path_params))
    source, _ = luagen.generate(contract, namespace=namespace)

    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lua.execute(_STUBS)
    lua.globals()["__address"] = None if no_handler else TRACE_ADDRESS
    channel_ok, payload = _response_channel(response, transport_error)
    lua.globals()["__respond"] = lambda: (
        channel_ok,
        payload if isinstance(payload, str) else _to_lua(lua, payload),
    )
    if no_handler:
        # An empty handler list is what "nothing installed" looks like to the client.
        lua.execute("_G.pymsg.list_message_handlers = function() return {} end")

    lua.eval("function(text) return assert(load(text, 'client')) end")(source)()
    client = lua.globals()[namespace]

    function = client[operation_id]
    call_args = [_to_lua(lua, value) if isinstance(value, (dict, list)) else value for value in positional]
    if opts:
        call_args.append(_to_lua(lua, opts))
    ok, value, meta = function(*call_args)

    sent = _from_lua_list(lupa, lua.globals()["__sent"])
    reported_meta = _from_lua(lupa, meta) or {}
    if isinstance(reported_meta, dict):
        reported_meta["warnings"] = _from_lua_list(lupa, meta["warnings"]) if meta else []
    return {
        "operation": {
            "id": operation.operation_id,
            "route": operation.route,
            "method": operation.method,
            "path": operation.path,
            "summary": operation.summary,
            "mutating": operation.mutating,
            "needs_session": operation.needs_session,
            "needs_geometry": operation.needs_geometry,
        },
        "topic": contract.topic,
        "api_version": contract.api_version,
        "path_params": {
            param.name: positional[index]
            for index, param in enumerate(operation.path_params)
        },
        "opts": opts,
        "notes": notes,
        "sent": sent,
        "lookups": lua.globals()["__lookups"],
        "ok": bool(ok),
        "value": _from_lua(lupa, value),
        "meta": reported_meta,
    }


def _dump(value: Any, indent: str = "  ") -> str:
    text = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)
    return "\n".join(indent + line for line in text.split("\n")).lstrip()


def render(result: dict[str, Any]) -> list[str]:
    """Format a trace for a terminal."""
    operation = result["operation"]
    flags = [
        name
        for name, present in (
            ("MUTATING", operation["mutating"]),
            ("needs-session", operation["needs_session"]),
            ("needs-geometry", operation["needs_geometry"]),
        )
        if present
    ]

    lines = [
        f"operation   {operation['id']}   ({operation['route']})",
    ]
    if operation["summary"]:
        lines.append(f"summary     {operation['summary']}")
    if flags:
        lines.append(f"flags       {', '.join(flags)}")
    lines.append(f"topic       {result['topic']}   api_version {result['api_version']}")
    lines.append("")

    if result["path_params"]:
        lines.append("path parameters")
        for name, value in result["path_params"].items():
            lines.append(f"  {name} = {json.dumps(value, ensure_ascii=False)}")
    if result["opts"]:
        lines.append("opts")
        for name in sorted(result["opts"]):
            lines.append(f"  {name} = {json.dumps(result['opts'][name], ensure_ascii=False)}")
    for note in result["notes"]:
        lines.append(f"  note: {note}")
    if result["path_params"] or result["opts"] or result["notes"]:
        lines.append("")

    if result["sent"]:
        message = result["sent"][-1]
        lines.append("pymsg.send_message")
        lines.append(f"  topic   = {json.dumps(message['topic'])}")
        lines.append(f"  address = {json.dumps(message['address'])}")
        lines.append(f"  subject = {_dump(message['subject'], '            ')}")
        lines.append(f"  value   = {_dump(message['value'], '            ')}")
    else:
        lines.append("pymsg.send_message  NOT CALLED -- nothing was sent")
    lines.append("")

    if result["ok"]:
        lines.append("result      ok")
        lines.append(f"body        {_dump(result['value'], '            ')}")
    else:
        error = result["value"] or {}
        kind = error.get("kind", "?")
        headline = {
            "client": "REJECTED LOCALLY -- nothing was sent",
            "transport": "TRANSPORT FAILURE -- pymsg could not deliver",
            "api": "REFUSED BY THE SERVICE",
        }.get(kind, "FAILED")
        lines.append(f"result      {headline}")
        lines.append(f"kind        {kind}")
        if error.get("status") is not None:
            lines.append(f"status      {error['status']}")
        if error.get("code"):
            lines.append(f"code        {error['code']}")
        lines.append(f"message     {error.get('message', '')}")
        if error.get("detail"):
            lines.append(f"detail      {_dump(error['detail'], '            ')}")

    meta = result["meta"] or {}
    warnings = meta.get("warnings") or []
    if warnings:
        lines.append("warnings")
        for warning in warnings:
            lines.append(f"  {warning}")
    return lines
