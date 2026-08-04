-- schemagen integration point: the GET /openapi.json route.
--
-- This is the ONE file that ties schemagen to the host plugin's router. When schemagen becomes
-- its own plugin, this file is what changes: instead of registering a route here and reading the
-- in-process router, the separate plugin fetches `GET /routes` from the main plugin over pymsg and
-- calls schemagen.build_openapi({ routes = ... }). openapi.lua itself needs no changes -- it
-- already takes the contract as input.

if not division_ns then division_ns = {} end
division_ns.api = division_ns.api or {}
division_ns.api.routes = division_ns.api.routes or {}

local api = division_ns.api

---Load order between this file and pymsg/serve.lua is undefined and PYTHA makes one pass, so
---api.route may not exist yet. Registration is a pure table write both files create with `or {}`,
---so it is safe to do directly (same pattern as pymsg/routes/meta.lua).
---@param spec table
local function route(spec)
	if type(api.route) == "function" then return api.route(spec) end
	spec.topic = spec.topic or "api"
	spec.id = spec.method .. " " .. spec.path
	api.routes[spec.id] = spec
end

route({
	method = "GET", path = "/openapi.json",
	summary = "OpenAPI 3.1 document generated from the route contract.",
	description = "Point any OpenAPI 3.1 tool at this. The transport is pymsg, not HTTP: each "
		.. "operation's x-topic names the message topic to send on.",
	mutating = false, needs_session = false, needs_geometry = false,
	query = {
		topic = { type = "string", allowed = { "api", "ui", "all" }, default = "all",
			description = "Which topic's routes to include; default all." },
	},
	responses = { [200] = { description = "The OpenAPI 3.1 document." } },
	fn = function(req)
		local topic = api.want_string(req.query, "topic", { allowed = { "api", "ui", "all" }, default = "all" })
		if topic == "all" then topic = nil end
		return division_ns.schemagen.build_openapi({ topic = topic })
	end,
})

return division_ns
