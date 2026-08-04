-- schemagen UI: export the OpenAPI document to a folder the user picks.
--
-- Finds a router (the in-process one today, a pymsg fetch once schemagen is its own plugin),
-- renders the document, then writes it with pyui.select_folder + the centralised JSON writer
-- (division_ns.io.write). Kept separate from openapi.lua so the emitter stays a pure transform
-- with no host dependencies.

if not division_ns then division_ns = {} end
division_ns.schemagen = division_ns.schemagen or {}
local schemagen = division_ns.schemagen

schemagen.DEFAULT_FILENAME = "openapi.json"

-- OFF BY DEFAULT. Set from main() through the dialog, exactly like division_ns.itest.enabled:
-- when false the Schema panel is never added to the panel list, so schema generation has no
-- production surface at all. Nothing here has side effects at load, so a disabled schemagen
-- costs one table.
schemagen.enabled = schemagen.enabled or false

---Locate a route contract to render.
---
---Today: the in-process router. When schemagen becomes its own plugin this is the ONE function to
---change -- send `GET /routes` to the main plugin and return its routes/schemas instead. Returns
---nil plus a reason when no router can be reached, so the caller can report it rather than write
---an empty document.
---@return table|nil contract  { routes = table[], schemas = table }
---@return string|nil reason
function schemagen.find_contract(topic)
	local api = division_ns.api
	if not (api and type(api.describe_routes) == "function") then
		return nil, "no pymsg router found (division_ns.api.describe_routes is unavailable)"
	end
	local routes = api.describe_routes(topic)
	if type(routes) ~= "table" or #routes == 0 then
		return nil, "the router reported no routes"
	end
	local schemas = type(api.describe_schemas) == "function" and api.describe_schemas() or {}
	return { routes = routes, schemas = schemas }
end

---Render + write the OpenAPI document.
---
---Destination: pass `path` to write straight there, otherwise the user picks a folder
---(division_ns.io.write falls back to the plugin folder when no picker is available).
---@param opts? { topic?: "api"|"ui", filename?: string, path?: string, use_picker?: boolean, title?: string, version?: any }
---@return { ok: boolean, path?: string, storage?: string, reason?: string, routes?: integer }
function schemagen.export(opts)
	opts = opts or {}
	local contract, reason = schemagen.find_contract(opts.topic)
	if not contract then return { ok = false, reason = reason } end

	local document = schemagen.build_openapi({
		routes = contract.routes,
		schemas = contract.schemas,
		title = opts.title,
		version = opts.version,
	})

	local writer = division_ns.io
	if not (writer and writer.write) then
		return { ok = false, reason = "division_ns.io.write is unavailable" }
	end
	local result = writer.write(document, {
		filename = opts.filename or schemagen.DEFAULT_FILENAME,
		path = opts.path,
		-- Default to asking the user where to put it; io.write degrades to the plugin folder.
		use_picker = opts.use_picker ~= false,
		storage_key = "schemagen_openapi",
	})
	result.routes = #contract.routes
	return result
end

---Export and tell the user what happened. For a button / menu handler.
---@param opts? table forwarded to schemagen.export
---@return table result
function schemagen.export_with_feedback(opts)
	local result = schemagen.export(opts)
	local message
	if result.ok then
		message = string.format("Wrote OpenAPI for %d route(s) to %s",
			result.routes or 0, tostring(result.path))
	else
		message = "Could not write the OpenAPI document: " .. tostring(result.reason)
	end
	if pyui and type(pyui.alert) == "function" then pcall(pyui.alert, pyloc(message)) end
	return result
end

-- ---------------------------------------------------------------------------
-- Panel
-- ---------------------------------------------------------------------------

---The Schema panel: report what the router offers, then write the document to a folder the user
---chooses. Only ever built when schemagen.enabled is true.
---
---No topic selector: pymsg/serve.lua now serves a single topic (api.TOPIC_API), so every route is
---exported. `spec.topic` survives as metadata and still rides along as `x-topic` per operation.
---@param dialog_handle DialogHandle
---@param col_tbl col_tbl
---@return ControlNode
function schemagen.panel(dialog_handle, col_tbl)
	local start_col = col_tbl[1]
	local end_col = col_tbl[#col_tbl] or start_col + 2
	local node = { name = "schemagen", controls = {}, subcontrols = {} }
	local controls = node.controls

	controls.group = dialog_handle:create_group_box({ start_col, end_col }, pyloc("Schema Generation"))

	local contract, reason = schemagen.find_contract()
	local found_text
	if contract then
		local schema_count = 0
		for _ in pairs(contract.schemas or {}) do schema_count = schema_count + 1 end
		found_text = string.format("Router found: %d route(s), %d shared schema(s).",
			#contract.routes, schema_count)
	else
		found_text = "No router found: " .. tostring(reason)
	end
	controls.found = dialog_handle:create_label({ start_col, end_col }, pyloc(found_text))

	controls.status = dialog_handle:create_label({ start_col, end_col },
		pyloc("Choose a folder to write openapi.json into."))

	controls.export = dialog_handle:create_button({ start_col, end_col },
		pyloc("Export OpenAPI (choose folder)..."))
	controls.export:enable_control(contract ~= nil)
	controls.export:set_on_click_handler(function()
		local result = schemagen.export({ use_picker = true })
		local message
		if result.ok then
			message = string.format("Wrote %d route(s) to %s", result.routes or 0, tostring(result.path))
		else
			message = "Failed: " .. tostring(result.reason)
		end
		controls.status:set_control_text(pyloc(message))
	end)

	controls.group_end = dialog_handle:end_group_box()
	return node
end

---Panel-list entry, appended by cabinet_configurator_dialog only when schemagen is enabled.
function schemagen.panel_entry()
	return {
		key = "schemagen",
		label = pyloc("Schema"),
		create = schemagen.panel,
	}
end

return division_ns
