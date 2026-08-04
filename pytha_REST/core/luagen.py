"""Emit a Lua pymsg client from a :class:`~pytha-REST.core.contract.Contract`.

The generated file is one flat Lua module per service. Shape:

* a shared core -- discovery, validation, one ``invoke`` -- written once, and
* one thin named function per operation, ``<method>_<path>``, matching the router's own
  ``operation_id``.

Keeping the machinery shared rather than inlining validation per operation matters here: PYTHA
runs plugins under an instruction and memory budget (.wiki/Lua-Runtime.md), so a 40-route service
should cost one validator and 40 one-line wrappers, not 40 copies of the validator.

Nothing in the output touches ``pytha``/``pyui``/``pymsg`` at load time. PYTHA executes every
``.lua`` at file scope before any api exists, in undefined order, so the file does table writes
only and resolves everything else on first call.
"""

from __future__ import annotations

import re
from typing import Any

from .contract import Contract, Operation
from .naming import lua_argument_names

_SEGMENT_PARAM = re.compile(r"^\{(.+)\}$")

#: Constraints that are carried into the generated spec, keyed by the JSON Schema name, valued by
#: the field name used in the emitted Lua. ``pattern`` is deliberately absent -- see the note in
#: the generated header.
_NUMERIC = {
    "minimum": "min",
    "maximum": "max",
    "exclusiveMinimum": "exclusive_min",
    "exclusiveMaximum": "exclusive_max",
    "multipleOf": "multiple_of",
}
_LENGTH = {"minLength": "min_length", "maxLength": "max_length"}
_ITEMS = {"minItems": "min_items", "maxItems": "max_items"}


def flatten(text: str) -> str:
    """Collapse a string to one line, for text that will land in a ``--`` comment.

    Lua ends a line comment at CR *or* LF, so an unflattened newline in a summary turns the rest of
    that text into code. Everything written into a comment goes through here or
    :func:`comment_lines`; string *literals* are safe already because :func:`lua_string` escapes
    both characters.
    """
    return re.sub(r"\s+", " ", text).strip()


def comment_lines(text: str, prefix: str = "---") -> list[str]:
    """Split multi-line text into one prefixed comment line each, on CR, LF or CRLF."""
    return [prefix + chunk.rstrip() for chunk in re.split(r"\r\n|\r|\n", text)]


def lua_string(text: str) -> str:
    """Quote a Lua string literal.

    Control characters use the zero-padded ``\\ddd`` form on purpose: Lua reads up to three digits
    after a backslash, so an unpadded ``\\9`` immediately followed by a literal ``0`` would be
    parsed as ``\\90``.
    """
    out = ['"']
    for char in text:
        code = ord(char)
        if char == '"':
            out.append('\\"')
        elif char == "\\":
            out.append("\\\\")
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif code < 32 or code == 127:
            out.append("\\%03d" % code)
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def lua_value(value: Any) -> str:
    """Render a JSON-ish Python value as a Lua literal."""
    if value is None:
        return "nil"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return "nil"
        return repr(value)
    if isinstance(value, str):
        return lua_string(value)
    if isinstance(value, (list, tuple)):
        return "{ " + ", ".join(lua_value(item) for item in value) + " }"
    if isinstance(value, dict):
        parts = []
        for key in sorted(value, key=str):
            rendered = lua_value(value[key])
            if isinstance(key, str) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
                parts.append(f"{key} = {rendered}")
            else:
                parts.append(f"[{lua_value(key)}] = {rendered}")
        return "{ " + ", ".join(parts) + " }"
    return lua_string(str(value))


def build_path_parts(path: str, order: list[str]) -> list[Any]:
    """Split a path into literal chunks and 1-based path-parameter indices.

    ``/cabinets/{type}/{name}`` becomes ``["/cabinets/", 1, "/", 2]``, which the generated client
    concatenates. Building the path this way rather than with ``gsub`` avoids Lua pattern escaping
    entirely -- a parameter value containing ``%`` would otherwise corrupt the replacement.

    Only whole ``{name}`` segments are parameters, matching the router; ``/a{b}c`` stays literal.
    """
    parts: list[Any] = []
    literal = ""
    for index, segment in enumerate(path.split("/")):
        if index > 0:
            literal += "/"
        match = _SEGMENT_PARAM.match(segment) if segment else None
        if match:
            if literal:
                parts.append(literal)
                literal = ""
            parts.append(order.index(match.group(1)) + 1)
        else:
            literal += segment
    if literal:
        parts.append(literal)
    return parts or ["/"]


def _field_spec(schema: dict[str, Any], warnings: list[str], where: str) -> dict[str, Any]:
    """Reduce a JSON Schema node to the constraints the client actually enforces."""
    spec: dict[str, Any] = {}
    declared = schema.get("type")
    if isinstance(declared, str):
        spec["type"] = declared
    elif isinstance(declared, list):
        # openapi.lua emits ["string", "null"] for a nullable field.
        names = [name for name in declared if isinstance(name, str) and name != "null"]
        if len(names) == 1:
            spec["type"] = names[0]
        elif names:
            spec["type"] = names

    is_array = spec.get("type") == "array"

    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        if is_array:
            # An `enum` on an ARRAY field means the permitted ITEM values. openapi.lua maps the
            # router's `allowed` straight to `enum` whatever the type, so `sources` arrives as
            # type=array + enum=[local,resource,shared] -- which read literally would demand the
            # whole array equal one of those strings. Per-item is the only reading that matches
            # the route, and it is called out here so the interpretation is never invisible.
            spec["allowed_items"] = enum
            warnings.append(
                f"{where}: enum on an array field is enforced per ITEM "
                f"({', '.join(str(item) for item in enum)})"
            )
        else:
            spec["allowed"] = enum

    if "const" in schema:
        spec["const"] = schema["const"]

    if spec.get("type") in ("integer", "number"):
        for source, target in _NUMERIC.items():
            if isinstance(schema.get(source), (int, float)) and not isinstance(schema.get(source), bool):
                spec[target] = schema[source]
    if spec.get("type") == "string":
        for source, target in _LENGTH.items():
            if isinstance(schema.get(source), int):
                spec[target] = schema[source]
    if is_array:
        for source, target in _ITEMS.items():
            if isinstance(schema.get(source), int):
                spec[target] = schema[source]
        items = schema.get("items")
        if isinstance(items, dict) and isinstance(items.get("type"), str):
            spec["items_type"] = items["type"]

    return spec


def _describe_field(name: str, spec: dict[str, Any], schema: dict[str, Any], required: bool) -> str:
    """A one-line ``---@field``-ish annotation for the doc comment."""
    kind = spec.get("type") or "any"
    if isinstance(kind, list):
        kind = "|".join(kind)
    lua_kind = {
        "integer": "integer",
        "number": "number",
        "string": "string",
        "boolean": "boolean",
        "array": "table",
        "object": "table",
    }.get(kind, "any")
    notes = []
    if spec.get("allowed"):
        notes.append("one of " + ", ".join(str(item) for item in spec["allowed"]))
    if spec.get("allowed_items"):
        notes.append("items from " + ", ".join(str(item) for item in spec["allowed_items"]))
    if "default" in schema:
        # Rendered as Lua, not Python: a doc comment reading "default False" in a Lua file is a
        # small lie that costs someone a debugging session.
        notes.append(f"server default {lua_value(schema['default'])}")
    description = schema.get("description")
    if isinstance(description, str) and description:
        notes.append(description.rstrip("."))
    suffix = ("  -- " + flatten("; ".join(notes))) if notes else ""
    return f"{flatten(name)}{'' if required else '?'}: {lua_kind}{suffix}"


def _operation_spec_lines(operation: Operation, warnings: list[str]) -> list[str]:
    """The ``SPECS.<id> = { ... }`` block for one operation."""
    order = [param.name for param in operation.path_params]
    lines = [f"SPECS.{operation.operation_id} = {{"]
    lines.append(f"\tmethod = {lua_string(operation.method)},")
    lines.append(f"\troute = {lua_string(operation.route)},")
    lines.append(f"\tpath_build = {lua_value(build_path_parts(operation.path, order))},")

    if operation.path_params:
        rendered = ", ".join(
            "{ name = %s, tail = %s }" % (lua_string(param.name), "true" if param.tail else "false")
            for param in operation.path_params
        )
        lines.append(f"\tpath_params = {{ {rendered} }},")

    accepts: list[str] = []
    for surface, fields in (("query", operation.query), ("body", operation.body)):
        if not fields:
            continue
        lines.append(f"\t{surface} = {{")
        for item in fields:
            spec = _field_spec(item.schema, warnings, f"{operation.route} {surface}.{item.name}")
            lines.append(f"\t\t[{lua_string(item.name)}] = {lua_value(spec)},")
            accepts.append(item.name)
        lines.append("\t},")
        required = [item.name for item in fields if item.required]
        if required:
            lines.append(f"\trequired_{surface} = {lua_value(sorted(required))},")

    if operation.body_required:
        lines.append("\tbody_required = true,")
    lines.append(f"\taccepts = {lua_string(', '.join(sorted(accepts)) or '(nothing)')},")
    lines.append("}")
    return lines


def _operation_function_lines(operation: Operation) -> list[str]:
    """The documented wrapper for one operation."""
    lines: list[str] = []
    # A summary is a one-liner by contract, so it is flattened rather than split; a description is
    # long form and may legitimately be many lines.
    lines.append("---" + flatten(operation.summary or operation.route))
    lines.append("---")
    if operation.description:
        lines += comment_lines(operation.description)
        lines.append("---")
    lines.append(f"---`{flatten(operation.route)}` -> {operation.success_status}")

    flags = []
    if operation.mutating:
        flags.append("MUTATING")
    if operation.needs_session:
        flags.append("needs a session")
    if operation.needs_geometry:
        flags.append("creates or deletes elements")
    if flags:
        lines.append(f"---{'; '.join(flags)}.")
    if operation.deprecated:
        lines.append("---@deprecated")

    args = []
    safe_names = lua_argument_names([param.name for param in operation.path_params])
    for param, arg in zip(operation.path_params, safe_names):
        args.append(arg)
        notes = []
        if param.description:
            notes.append(param.description.rstrip("."))
        if param.tail:
            notes.append('may contain "/"')
        # "#" is LuaLS's separator between a parameter's type and its description.
        suffix = (" # " + flatten("; ".join(notes))) if notes else ""
        lines.append(f"---@param {arg} string|number{suffix}")

    fields = [(item, "query") for item in operation.query] + [(item, "body") for item in operation.body]
    if fields:
        rendered = ", ".join(
            _describe_field(item.name, _field_spec(item.schema, [], ""), item.schema, item.required).split("  --")[0]
            for item, _ in fields
        )
        lines.append(f"---@param opts? {{ {flatten(rendered)} }}")
        for item, surface in fields:
            spec = _field_spec(item.schema, [], "")
            described = _describe_field(item.name, spec, item.schema, item.required)
            lines.append(f"---  {surface}.{described}")
    else:
        lines.append("---@param opts? table  this operation declares no query or body fields")

    lines.append("---@return boolean ok")
    lines.append("---@return table value  the response body, or an error table when ok is false")
    lines.append("---@return table meta  { status, route, api_version, warnings }")
    signature = ", ".join(args + ["opts"])
    lines.append(f"function M.{operation.operation_id}({signature})")
    packed = ", ".join(args)
    lines.append(f"\treturn M.invoke({lua_string(operation.operation_id)}, {{ {packed} }}, opts)")
    lines.append("end")
    return lines


_PRELUDE = '''
-- ---------------------------------------------------------------------------
-- Identity
-- ---------------------------------------------------------------------------

---The guid-qualified topic this client sends on. A BARE topic would be resolved against THIS
---plugin's guid, not the publisher's, and would always find zero handlers -- so the long form is
---not optional here (.wiki/pymsg.md).
M.TOPIC = __TOPIC__
M.PUBLISHER = __PUBLISHER__

---The envelope contract version. The router rejects any message that omits it.
M.API_VERSION = __API_VERSION__

---Optional free-form identifier for this caller, sent as the envelope's `client` field.
M.client = M.client or nil

---Where a pinned handler address is remembered between sessions.
M.STORAGE_KEY = M.STORAGE_KEY or __STORAGE_KEY__

---Request/response hooks. `before(request, envelope, operation_id)` may mutate either table, or
---return a replacement request. `after(ok, value, meta, operation_id)` may return a replacement
---(ok, value, meta) triple; returning nothing passes the original through. ONE callback per slot --
---for N callbacks, use `M.middleware.use({...})` (preferred for new code).
M.hooks = M.hooks or {}

---Request/response middleware. `before(request, envelope, operation_id)` and
---`after(ok, value, meta, operation_id)` keep the same signatures as the legacy
---hooks above; the difference is that N callbacks can be registered and they run
---FIFO. `use({ before = ..., after = ... })` returns the record it created so
---callers can carry a handle to it. Returning `false` from a `before` skips
---send_message and skips the `after` chain; otherwise every registered `before`
---runs and any returned table replaces the request for the next callback and
---for `send_message`. `list()` returns a copy of the chain -- an entry
---whose `before`/`after` is not a function is silently skipped with a stderr
---note rather than raising, so a typo at registration does not break every
---subsequent call. NOTE: `M.middleware._chain` is the live storage; prefer
---`M.middleware.list()` for introspection.
M.middleware = M.middleware or { _chain = {} }
M.middleware.use = function(record)
	if type(record) ~= "table" then
		error("middleware.use: a table is required", 2)
	end
	local index = #M.middleware._chain + 1
	M.middleware._chain[index] = record
	return record
end
M.middleware.list = function()
	local out = {}
	for index, entry in ipairs(M.middleware._chain or {}) do
		out[index] = entry
	end
	return out
end

local state = { address = nil, checked_storage = false }

-- ---------------------------------------------------------------------------
-- Failure shape
-- ---------------------------------------------------------------------------

local EMPTY = {}

---@param kind "client"|"transport"|"api"
local function fail(kind, message, extra)
	local err = { kind = kind, message = message }
	if extra then
		for key, value in pairs(extra) do err[key] = value end
	end
	return false, err, { warnings = EMPTY }
end

-- ---------------------------------------------------------------------------
-- Validation
-- ---------------------------------------------------------------------------

local TYPE_LABEL = {
	string = "a string",
	number = "a number",
	integer = "an integer",
	boolean = "a boolean",
	array = "an array (a Lua table)",
	object = "an object (a Lua table)",
}

local function label_of(expected)
	if expected == nil then return "any value" end
	if type(expected) == "table" then
		local names = {}
		for index, name in ipairs(expected) do names[index] = TYPE_LABEL[name] or name end
		return table.concat(names, " or ")
	end
	return TYPE_LABEL[expected] or expected
end

local function is_integer(value)
	if type(value) ~= "number" then return false end
	if math.type then return math.type(value) == "integer" or value % 1 == 0 end
	return value % 1 == 0
end

local function type_matches(expected, value)
	if expected == nil then return true end
	if type(expected) == "table" then
		for _, name in ipairs(expected) do
			if type_matches(name, value) then return true end
		end
		return false
	end
	if expected == "string" then return type(value) == "string" end
	if expected == "boolean" then return type(value) == "boolean" end
	if expected == "number" then return type(value) == "number" end
	if expected == "integer" then return is_integer(value) end
	if expected == "array" or expected == "object" then return type(value) == "table" end
	-- An unrecognised type name is not grounds for rejecting a value the server may well accept.
	return true
end

local function joined(list)
	local out = {}
	for index, value in ipairs(list) do out[index] = tostring(value) end
	return table.concat(out, ", ")
end

local function one_of(list, value)
	for _, candidate in ipairs(list) do
		if candidate == value then return true end
	end
	return false
end

---@return string|nil message  nil when the value is acceptable
local function check_field(surface, name, spec, value)
	local where = surface .. " field '" .. name .. "'"

	if not type_matches(spec.type, value) then
		return where .. " must be " .. label_of(spec.type) .. ", got " .. type(value)
	end
	if spec.const ~= nil and value ~= spec.const then
		return where .. " must be " .. tostring(spec.const)
	end
	if spec.allowed and not one_of(spec.allowed, value) then
		return where .. " must be one of: " .. joined(spec.allowed) .. " (got " .. tostring(value) .. ")"
	end

	if type(value) == "number" then
		if spec.min and value < spec.min then
			return where .. " must be >= " .. tostring(spec.min) .. ", got " .. tostring(value)
		end
		if spec.max and value > spec.max then
			return where .. " must be <= " .. tostring(spec.max) .. ", got " .. tostring(value)
		end
		if spec.exclusive_min and value <= spec.exclusive_min then
			return where .. " must be > " .. tostring(spec.exclusive_min)
		end
		if spec.exclusive_max and value >= spec.exclusive_max then
			return where .. " must be < " .. tostring(spec.exclusive_max)
		end
		if spec.multiple_of and spec.multiple_of ~= 0 and value % spec.multiple_of ~= 0 then
			return where .. " must be a multiple of " .. tostring(spec.multiple_of)
		end
	end

	if type(value) == "string" then
		local length = utf8 and utf8.len(value) or #value
		if type(length) ~= "number" then length = #value end
		if spec.min_length and length < spec.min_length then
			return where .. " must be at least " .. tostring(spec.min_length) .. " characters"
		end
		if spec.max_length and length > spec.max_length then
			return where .. " must be at most " .. tostring(spec.max_length) .. " characters"
		end
	end

	if spec.type == "array" and type(value) == "table" then
		local count = #value
		if spec.min_items and count < spec.min_items then
			return where .. " needs at least " .. tostring(spec.min_items) .. " item(s), got " .. tostring(count)
		end
		if spec.max_items and count > spec.max_items then
			return where .. " takes at most " .. tostring(spec.max_items) .. " item(s), got " .. tostring(count)
		end
		for index = 1, count do
			local item = value[index]
			if spec.items_type and not type_matches(spec.items_type, item) then
				return where .. " item " .. tostring(index) .. " must be "
					.. label_of(spec.items_type) .. ", got " .. type(item)
			end
			if spec.allowed_items and not one_of(spec.allowed_items, item) then
				return where .. " item " .. tostring(index) .. " must be one of: "
					.. joined(spec.allowed_items) .. " (got " .. tostring(item) .. ")"
			end
		end
	end

	return nil
end

---Turn one path parameter into a path segment.
---
---The router splits a path with `gmatch("[^/]+")`, which DROPS empty pieces -- so an empty value
---does not send an empty segment, it removes one, and the request quietly matches a different
---route or none at all. Hence the explicit rejections here rather than trusting the server to
---notice.
---@return string|nil text, string|nil why
local function path_segment(param, value)
	if value == nil then
		return nil, "path parameter '" .. param.name .. "' is required"
	end
	local text
	if type(value) == "string" then
		text = value
	elseif type(value) == "number" then
		text = tostring(value)
	else
		return nil, "path parameter '" .. param.name .. "' must be a string or a number, got " .. type(value)
	end
	if text == "" then
		return nil, "path parameter '" .. param.name .. "' must not be empty"
	end
	if param.tail then
		-- A TRAILING parameter may contain "/": the router retries matching with the last
		-- parameter swallowing the remainder, which is what lets a user-typed cabinet name
		-- through intact. What it cannot survive is a separator that vanishes when the path is
		-- split and rejoined, so those are refused rather than silently altered.
		if text:sub(1, 1) == "/" or text:sub(-1) == "/" or text:find("//", 1, true) then
			return nil, "path parameter '" .. param.name .. "' must not begin or end with '/' "
				.. "or contain '//' -- the router would drop the empty segment and you would not "
				.. "get back the value you sent"
		end
	elseif text:find("/", 1, true) then
		return nil, "path parameter '" .. param.name .. "' must not contain '/' -- it is not the "
			.. "last segment of the path, so a '/' would shift every segment after it"
	end
	return text, nil
end

-- ---------------------------------------------------------------------------
-- Discovery
-- ---------------------------------------------------------------------------

---Every installed handler for this topic, as { address, caption, description }, sorted by caption.
---
---A pure look-up: pymsg runs NO handler code for this, so it is safe to call on a dialog's paint
---path or to probe whether the service exists at all.
---@return table[]
function M.handlers()
	if type(pymsg) ~= "table" or type(pymsg.list_message_handlers) ~= "function" then
		return {}
	end
	local ok, list = pcall(pymsg.list_message_handlers, M.TOPIC)
	if not ok or type(list) ~= "table" then return {} end
	return list
end

---Is any plugin offering this service right now?
---@return boolean
function M.available()
	return #M.handlers() > 0
end

---Pin one specific handler, by an address from M.handlers().
---
---Addresses are stable across sessions and across an upgrade of the handler's plugin, so a user's
---choice is worth remembering; pass `false` as `remember` to pin for this session only.
---@param address string
---@param remember? boolean  default true
---@return boolean ok, string|nil why
function M.use(address, remember)
	if type(address) ~= "string" or address == "" then
		return false, "an address from M.handlers() is required"
	end
	state.address = address
	state.checked_storage = true
	if remember ~= false and type(pyio) == "table" and type(pyio.save_values) == "function" then
		pcall(pyio.save_values, M.STORAGE_KEY, { address = address })
	end
	return true, nil
end

---The address currently in use, if one has been resolved or pinned.
---@return string|nil
function M.selected()
	return state.address
end

---Forget the pinned handler, in memory and in storage, so the next call re-discovers.
function M.forget()
	state.address = nil
	state.checked_storage = false
	if type(pyio) == "table" and type(pyio.save_values) == "function" then
		pcall(pyio.save_values, M.STORAGE_KEY, {})
	end
end

local function stored_address()
	if type(pyio) ~= "table" or type(pyio.load_values) ~= "function" then return nil end
	local ok, values = pcall(pyio.load_values, M.STORAGE_KEY)
	if not ok or type(values) ~= "table" then return nil end
	if type(values.address) == "string" and values.address ~= "" then return values.address end
	return nil
end

---@return string|nil address, string|nil why
local function resolve()
	if state.address then return state.address, nil end

	local list = M.handlers()
	if #list == 0 then
		if type(pymsg) ~= "table" then
			return nil, "pymsg is unavailable -- this client needs PYTHA V26 or newer"
		end
		return nil, "no installed plugin handles '" .. M.TOPIC .. "'"
	end

	if not state.checked_storage then
		state.checked_storage = true
		local remembered = stored_address()
		if remembered then
			-- Validated against the CURRENT list rather than optimistically sent and retried on
			-- failure. list_message_handlers executes no handler code, so this costs nothing --
			-- and it means a MUTATING request is never sent twice on the strength of a stale
			-- address, which a retry could not rule out (a transport failure cannot tell you
			-- whether the handler ran before it broke).
			for _, entry in ipairs(list) do
				if entry.address == remembered then
					state.address = remembered
					return remembered, nil
				end
			end
		end
	end

	-- Sorted by caption, so "the first one" is at least deterministic. Offer M.handlers() to the
	-- user when more than one plugin answers and the choice matters.
	state.address = list[1].address
	return state.address, nil
end

-- ---------------------------------------------------------------------------
-- Transport
-- ---------------------------------------------------------------------------

---Run the middleware chain. For `before`: each entry's `before` (if any) gets
---the (possibly already-mutated) request; a returned table replaces it for the
---next callback; returning exactly `false` aborts the call and skips send.
---For `after`: each entry's `after` (if any) gets the (possibly already-mutated)
---triple; a non-nil first return replaces the triple; nil passes through.
---An entry whose function is not callable (typo, wrong type) is silently
---skipped with a stderr note -- a bad registration does not break every
---subsequent call.
---@param kind "before"|"after"
---@param a any
---@param b any
---@param c any
---@return any a
---@return any b
---@return any c
---@return boolean short_circuited
---Honour legacy `M.hooks.before` / `M.hooks.after` if a caller set them BEFORE this file
---loaded (load order is undefined in PYTHA). Re-checking on every call would let callers swap
---the slot at runtime, which is a footgun; we only honour what was present at first call.
---Installed as the last chain entry so modern `M.middleware.use({...})` entries run first; the
---legacy slot is the fallback.
local legacy_bridge_installed = false
local function install_legacy_bridge()
	if legacy_bridge_installed then return end
	legacy_bridge_installed = true
	if type(M.hooks.before) == "function" or type(M.hooks.after) == "function" then
		M.middleware._chain[#M.middleware._chain + 1] = {
			before = M.hooks.before,
			after = M.hooks.after,
		}
	end
end

local function run_chain(kind, a, b, c, operation_id)
	for index, entry in ipairs(M.middleware._chain or {}) do
		local fn = entry[kind]
		if type(fn) == "function" then
			local r1, r2, r3 = fn(a, b, c, operation_id)
			if kind == "before" then
				if r1 == false then
					return a, b, c, true
				end
				if type(r1) == "table" then a = r1 end
			else
				if r1 ~= nil then a, b, c = r1, r2, r3 end
			end
		elseif fn ~= nil then
			local what = type(fn)
			io.stderr:write("middleware: " .. kind .. " in chain entry " .. index .. " is not a function (got " .. what .. "); skipping\\n")
		end
	end
	return a, b, c, false
end

local function send(request, envelope)
	if type(pymsg) ~= "table" or type(pymsg.send_message) ~= "function" then
		return fail("client", "pymsg is unavailable -- this client needs PYTHA V26 or newer")
	end
	local address, why = resolve()
	if not address then return fail("transport", why) end

	local called, status, payload = pcall(pymsg.send_message, M.TOPIC, address, request, envelope)
	if not called then
		return fail("transport", "pymsg.send_message raised: " .. tostring(status))
	end

	-- THE TWO-CHANNEL RULE. The service always answers with a TABLE -- `true` for 2xx, `false`
	-- plus `value.status` for 4xx/5xx -- while pymsg ITSELF reports its own delivery failures as
	-- `false` plus a STRING (unknown address, wrong topic, plugin busy, handler raised). So the
	-- TYPE of the second return, not the boolean, is what separates "refused" from "never
	-- arrived".
	if type(payload) ~= "table" then
		-- Most likely a stale address; drop it so the next call re-discovers. Deliberately NOT
		-- retried here: a transport failure cannot tell you whether the handler ran first.
		state.address = nil
		return fail("transport", tostring(payload or "pymsg reported no detail"))
	end

	local meta = {
		status = payload.status,
		route = payload.route,
		api_version = payload.api_version,
		warnings = payload.warnings or EMPTY,
	}
	if status then
		return true, payload.body or {}, meta
	end
	local err = payload.error or EMPTY
	return false, {
		kind = "api",
		status = payload.status,
		code = err.code,
		message = err.message or "the service refused the request",
		detail = err.detail,
	}, meta
end

-- ---------------------------------------------------------------------------
-- Invoke
-- ---------------------------------------------------------------------------

---Call one operation by id. Every generated function is a one-line wrapper over this, and it is
---public so a caller can dispatch dynamically (e.g. from M.OPERATIONS).
---@param operation_id string
---@param path_values table  positional path parameters, in path order
---@param opts? table  query and body fields, flat
---@return boolean ok, table value, table meta
function M.invoke(operation_id, path_values, opts)
	local spec = SPECS[operation_id]
	if not spec then
		return fail("client", "unknown operation '" .. tostring(operation_id) .. "'")
	end

	local values = {}
	for index, param in ipairs(spec.path_params or EMPTY) do
		local text, why = path_segment(param, (path_values or EMPTY)[index])
		if not text then return fail("client", spec.route .. ": " .. why) end
		values[index] = text
	end

	local query, body
	if opts ~= nil then
		if type(opts) ~= "table" then
			return fail("client", spec.route .. ": opts must be a table, got " .. type(opts))
		end
		for key, value in pairs(opts) do
			local field, surface = nil, nil
			if spec.query then field, surface = spec.query[key], "query" end
			if field == nil and spec.body then field, surface = spec.body[key], "body" end
			if field == nil then
				return fail("client", spec.route .. ": unknown field '" .. tostring(key)
					.. "'. Accepts: " .. spec.accepts)
			end
			local why = check_field(surface, tostring(key), field, value)
			if why then return fail("client", spec.route .. ": " .. why) end
			if surface == "query" then
				query = query or {}
				query[key] = value
			else
				body = body or {}
				body[key] = value
			end
		end
	end

	for _, name in ipairs(spec.required_query or EMPTY) do
		if query == nil or query[name] == nil then
			return fail("client", spec.route .. ": query field '" .. name .. "' is required")
		end
	end
	for _, name in ipairs(spec.required_body or EMPTY) do
		if body == nil or body[name] == nil then
			return fail("client", spec.route .. ": body field '" .. name .. "' is required")
		end
	end
	if spec.body_required and body == nil then
		return fail("client", spec.route .. ": a request body is required")
	end

	local out = {}
	for _, part in ipairs(spec.path_build) do
		if type(part) == "number" then
			out[#out + 1] = values[part]
		else
			out[#out + 1] = part
		end
	end

	local request = { method = spec.method, path = table.concat(out) }
	if query then request.query = query end
	if body then request.body = body end

	local envelope = { api_version = M.API_VERSION }
	if M.client ~= nil then envelope.client = M.client end

	install_legacy_bridge()
	local request, envelope, _, short_circuited = run_chain("before", request, envelope, operation_id, operation_id)

	if short_circuited then
		return fail("client", operation_id .. ": short-circuited by middleware", { code = "middleware_short_circuit" })
	end

	local ok, value, meta = send(request, envelope)

	local final_ok, final_value, final_meta = run_chain("after", ok, value, meta, operation_id, operation_id)
	return final_ok, final_value, final_meta
end
'''.strip("\\n")


def _header_lines(contract: Contract, namespace: str, generator: str) -> list[str]:
    """The generated file's banner: what it is, and every convention a caller needs."""
    return [
        "-- GENERATED FILE -- DO NOT EDIT.",
        f"-- Generated by {flatten(generator)} from {flatten(contract.source)}",
        f"-- Service: {flatten(contract.title)} {flatten(str(contract.version))}",
        f"-- Topic:   {flatten(contract.topic)}  (api_version {flatten(str(contract.api_version))})",
        "--",
        "-- A pymsg client. THE TRANSPORT IS NOT HTTP: every call below becomes",
        "--",
        "--   pymsg.send_message(TOPIC, address, { method, path, query, body }, { api_version })",
        "--",
        "-- Method and path are ADDRESSING only. `query` and `body` are Lua tables, not encoded",
        "-- strings, so values keep their types and there is no length limit.",
        "--",
        "-- INSTALLING. Drop this file anywhere in your plugin folder. PYTHA executes every .lua at",
        "-- file scope, in undefined order, before any api exists -- so this file does table writes",
        "-- only and resolves pymsg/pyio on first call. There is nothing to require and no load",
        "-- order to arrange.",
        "--",
        "-- CALLING. Path parameters are positional, in the order they appear in the path. Query and",
        "-- body fields go together in ONE flat opts table; this client knows which surface each",
        "-- field belongs to and splits them for you:",
        "--",
        "--   local ok, value, meta = client.get_cabinets_type(\"base\", { limit = 10 })",
        "--",
        "-- RETURNS. Every operation returns `ok, value, meta`:",
        "--   ok == true   value is the response body table",
        "--   ok == false  value is { kind, message, status, code, detail }",
        "-- where kind is:",
        "--   \"client\"     rejected here; NOTHING was sent",
        "--   \"transport\"  pymsg could not deliver (no handler, wrong topic, plugin busy, handler",
        "--                raised). Whether the handler ran first is UNKNOWABLE, so this client",
        "--                never silently retries -- a mutating call must not be sent twice.",
        "--   \"api\"        the service ran and refused; `status` and `code` say how",
        "-- meta is always a table: { status, route, api_version, warnings }.",
        "--",
        "-- TWO THINGS LUA IMPOSES.",
        "--   * A table cannot hold nil, so OMITTING a key is the only way to say \"not set\". There",
        "--     is no way to send an explicit null.",
        "--   * Element handles and path handles cross pymsg natively -- pass them straight through,",
        "--     never serialise them. Functions do not cross; they arrive as nil.",
        "--",
        "-- WHAT IS NOT CHECKED HERE. `pattern` constraints are not enforced: JSON Schema patterns",
        "-- are ECMA regular expressions and Lua patterns are a different language, so a translation",
        "-- would silently accept or reject the wrong strings. The service validates them. Nested",
        "-- object contents are likewise left to the service; this client checks the fields it was",
        "-- given descriptors for.",
    ]


def generate(contract: Contract, *, namespace: str, generator: str = "pytha-REST") -> tuple[str, list[str]]:
    """Render the Lua client.

    Returns the source text and any warnings raised while reducing schemas to checks.
    """
    warnings: list[str] = []
    lines = _header_lines(contract, namespace, generator)
    lines += [
        "",
        f"if not {namespace} then {namespace} = {{}} end",
        f"local M = {namespace}",
        "",
        f"M.GENERATOR = {lua_string(generator)}",
        f"M.SERVICE = {lua_string(contract.title)}",
        f"M.SERVICE_VERSION = {lua_string(str(contract.version))}",
        "",
        "---Per-operation contract: what to send, and what may go in it. Shared by every wrapper",
        "---below so the validator exists once rather than per route -- PYTHA plugins run under an",
        "---instruction budget, and 40 inlined copies of it would be 40 times the cost.",
        "local SPECS = {}",
        "",
    ]

    prelude = (
        _PRELUDE.replace("__TOPIC__", lua_string(contract.topic))
        .replace("__PUBLISHER__", lua_string(contract.publisher or ""))
        .replace("__API_VERSION__", lua_value(contract.api_version))
        .replace("__STORAGE_KEY__", lua_string(f"{namespace}_handler"[:48]))
    )
    lines += prelude.split("\n")

    lines += [
        "",
        "-- ---------------------------------------------------------------------------",
        "-- Operations",
        "-- ---------------------------------------------------------------------------",
        "",
    ]
    for operation in contract.operations:
        lines += _operation_spec_lines(operation, warnings)
        lines.append("")
        lines += _operation_function_lines(operation)
        lines.append("")

    lines += [
        "-- ---------------------------------------------------------------------------",
        "-- Introspection",
        "-- ---------------------------------------------------------------------------",
        "",
        "---Every operation this client knows, for a picker, a smoke test or a debug panel.",
        "M.OPERATIONS = {",
    ]
    for operation in contract.operations:
        parts = [
            f"id = {lua_string(operation.operation_id)}",
            f"method = {lua_string(operation.method)}",
            f"path = {lua_string(operation.path)}",
        ]
        if operation.summary:
            parts.append(f"summary = {lua_string(operation.summary)}")
        if operation.mutating:
            parts.append("mutating = true")
        if operation.needs_session:
            parts.append("needs_session = true")
        if operation.needs_geometry:
            parts.append("needs_geometry = true")
        lines.append("\t{ " + ", ".join(parts) + " },")
    lines += [
        "}",
        "",
        f"return {namespace}",
        "",
    ]
    return "\n".join(lines), warnings
