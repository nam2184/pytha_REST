-- OpenAPI 3.1 emitter  (schemagen: self-contained, extraction-ready)
--
-- Renders a pymsg route contract into an OpenAPI 3.1 document. A pure data transform -- no
-- pytha, no pyio -- so it runs anywhere and is unit-testable.
--
-- SEPARATION: this module depends on NOTHING in the main plugin except the shape of the route
-- contract. build_openapi takes the routes + schemas as INPUT; if you omit them it falls back to
-- the in-process router (api.describe_routes / api.describe_schemas), but a separate plugin can
-- instead fetch `GET /routes` over pymsg and pass the result straight in. That is the whole reason
-- this lives in its own folder under its own `division_ns.schemagen` namespace.
--
-- The transport is NOT HTTP (see pymsg/serve.lua). The document borrows OpenAPI's SHAPE so the
-- generator/doc ecosystem works, but each operation carries `x-topic` (the pymsg topic to send
-- on) and info.description says so, so a generated client is never misled into thinking these
-- are URLs.

if not division_ns then division_ns = {} end
division_ns.schemagen = division_ns.schemagen or {}
local schemagen = division_ns.schemagen

local JSON_TYPE = { table = "object" }  -- our "table" is JSON's "object"

---One field/response descriptor -> a JSON Schema node.
---@param descriptor table
---@return table
local function schema_of(descriptor)
	if type(descriptor) ~= "table" then return {} end
	if descriptor.ref then return { ["$ref"] = "#/components/schemas/" .. descriptor.ref } end

	local schema = {}
	local base = descriptor.integer and "integer" or descriptor.type
	base = base and (JSON_TYPE[base] or base) or nil
	if descriptor.nullable then
		schema.type = base and { base, "null" } or "null"
	elseif base then
		schema.type = base
	end

	if descriptor.description then schema.description = descriptor.description end
	if descriptor.default ~= nil then schema.default = descriptor.default end
	if descriptor.allowed ~= nil then schema.enum = descriptor.allowed end
	if descriptor.const ~= nil then schema.const = descriptor.const end
	if descriptor.format then schema.format = descriptor.format end
	if descriptor.pattern then schema.pattern = descriptor.pattern end
	if descriptor.example ~= nil then schema.example = descriptor.example end
	if descriptor.deprecated then schema.deprecated = true end
	if descriptor.min ~= nil then schema.minimum = descriptor.min end
	if descriptor.max ~= nil then schema.maximum = descriptor.max end
	if descriptor.exclusive_min ~= nil then schema.exclusiveMinimum = descriptor.exclusive_min end
	if descriptor.exclusive_max ~= nil then schema.exclusiveMaximum = descriptor.exclusive_max end
	if descriptor.multiple_of ~= nil then schema.multipleOf = descriptor.multiple_of end
	if descriptor.min_length ~= nil then schema.minLength = descriptor.min_length end
	if descriptor.max_length ~= nil then schema.maxLength = descriptor.max_length end
	if descriptor.min_items ~= nil then schema.minItems = descriptor.min_items end
	if descriptor.max_items ~= nil then schema.maxItems = descriptor.max_items end

	if base == "array" and descriptor.of ~= nil then
		if type(descriptor.of) == "string" then
			schema.items = { type = JSON_TYPE[descriptor.of] or descriptor.of }
		else
			schema.items = schema_of(descriptor.of)
		end
	end

	if descriptor.properties then
		schema.properties = {}
		local required = {}
		for name, field in pairs(descriptor.properties) do
			schema.properties[name] = schema_of(field)
			if field.required then required[#required + 1] = name end
		end
		if #required > 0 then table.sort(required); schema.required = required end
	end
	if descriptor.additional ~= nil then
		if type(descriptor.additional) == "table" then
			schema.additionalProperties = schema_of(descriptor.additional)
		else
			schema.additionalProperties = descriptor.additional
		end
	end
	return schema
end

---A response `schema` is either a name in the registry (a string $ref) or an inline descriptor.
local function schema_ref_or_of(value)
	if type(value) == "string" then return { ["$ref"] = "#/components/schemas/" .. value } end
	return schema_of(value)
end

---Path params (always required) + query params -> OpenAPI parameters, in a stable order.
local function parameters_of(route)
	local params = {}
	for name, field in pairs(route.params or {}) do
		params[#params + 1] = {
			name = name, ["in"] = "path", required = true,
			description = field.description, schema = schema_of(field),
		}
	end
	for name, field in pairs(route.query or {}) do
		params[#params + 1] = {
			name = name, ["in"] = "query", required = field.required == true,
			description = field.description, schema = schema_of(field),
		}
	end
	table.sort(params, function(left, right)
		if left["in"] ~= right["in"] then return left["in"] < right["in"] end
		return left.name < right.name
	end)
	return params[1] and params or nil
end

---Declared body fields -> a requestBody with an object schema.
local function request_body_of(route)
	if type(route.body) ~= "table" or next(route.body) == nil then return nil end
	local properties, required = {}, {}
	for name, field in pairs(route.body) do
		properties[name] = schema_of(field)
		if field.required then required[#required + 1] = name end
	end
	local schema = { type = "object", properties = properties }
	if #required > 0 then table.sort(required); schema.required = required end
	return {
		required = route.body_required == true,
		content = { ["application/json"] = { schema = schema } },
	}
end

---Declared responses, or a bare success response when a route declares none yet.
local function responses_of(route)
	local out = {}
	if type(route.responses) == "table" and next(route.responses) ~= nil then
		for status, response in pairs(route.responses) do
			local entry = { description = response.description or "" }
			if response.schema ~= nil then
				entry.content = { ["application/json"] = { schema = schema_ref_or_of(response.schema) } }
			end
			out[tostring(status)] = entry
		end
	else
		out[tostring(route.status or 200)] = { description = "Success" }
	end
	return out
end

local function operation_of(route)
	local operation = {
		operationId = route.operation_id,
		summary = route.summary,
		description = route.description,
		tags = route.tags,
		responses = responses_of(route),
		-- Not HTTP: which pymsg topic to send this on, plus the router's own flags.
		["x-topic"] = route.topic,
	}
	if route.deprecated then operation.deprecated = true end
	if route.mutating then operation["x-mutating"] = true end
	if route.needs_session then operation["x-needs-session"] = true end
	if route.needs_geometry then operation["x-needs-geometry"] = true end
	local parameters = parameters_of(route)
	if parameters then operation.parameters = parameters end
	local body = request_body_of(route)
	if body then operation.requestBody = body end
	return operation
end

---Build the OpenAPI 3.1 document from a route contract.
---
---@param opts? { routes?: table[], schemas?: table, topic?: "api"|"ui", title?: string, version?: any, description?: string, publisher?: string, pymsg_topic?: string, api_version?: any }
---   routes/schemas: supply them (e.g. fetched from GET /routes over pymsg) or omit to read the
---   in-process router. topic: filter when reading the router. publisher/pymsg_topic/api_version:
---   the addressing block (see below); same deal -- pass them or let them fall back to the router.
---@return table document
function schemagen.build_openapi(opts)
	opts = opts or {}
	local api = division_ns.api

	local routes = opts.routes
	if routes == nil and api and api.describe_routes then routes = api.describe_routes(opts.topic) end
	routes = routes or {}

	local schema_defs = opts.schemas
	if schema_defs == nil and api and api.describe_schemas then schema_defs = api.describe_schemas() end
	schema_defs = schema_defs or {}

	local paths = {}
	for _, route in ipairs(routes) do
		local item = paths[route.path]
		if not item then item = {}; paths[route.path] = item end
		item[route.method:lower()] = operation_of(route)
	end

	local schemas = {}
	for name, descriptor in pairs(schema_defs) do schemas[name] = schema_of(descriptor) end

	local document = {
		openapi = "3.1.0",
		info = {
			title = opts.title or "Cabinet Configurator pymsg API",
			version = tostring(opts.version or (api and api.PLUGIN_VERSION) or "1.0"),
			description = opts.description or (
				"Generated from the pymsg router contract. TRANSPORT IS NOT HTTP: send "
				.. "{ method, path, query, body } as a pymsg message on the topic named in each "
				.. "operation's `x-topic` (api or ui), with value.api_version set. Paths and "
				.. "methods are addressing only."),
		},
		paths = paths,
	}

	-- HOW TO ACTUALLY ADDRESS THIS SERVICE. Without this block the document is undeliverable by
	-- anyone outside this plugin: per-operation `x-topic` is the ROUTE's internal label ("api" or
	-- "ui"), not a pymsg topic, and a client that sent "api" would have it resolved against its
	-- OWN guid and find nothing (see .wiki/pymsg.md -- a bare TOPIC assumes the CALLER's guid).
	-- The real topic is guid-qualified, and the envelope version is not derivable from anything
	-- else in the document, so both are stated here once rather than per operation.
	local publisher = opts.publisher or (api and api.PLUGIN_GUID)
	local pymsg_topic = opts.pymsg_topic or (api and api.TOPIC_API)
	local api_version = opts.api_version or (api and api.API_VERSION)
	if publisher or pymsg_topic or api_version then
		document["x-pymsg"] = {
			publisher = publisher,
			topic = pymsg_topic,
			api_version = api_version,
			-- Spelled out so a generator never has to hardcode the shape: send_message's
			-- `subject` carries the request, its `value` carries the envelope.
			envelope = {
				subject = { "method", "path", "query", "body" },
				value = { "api_version", "client" },
			},
		}
	end

	if next(schemas) ~= nil then document.components = { schemas = schemas } end
	return document
end

return division_ns
