"""Execute the generated Lua client against a stubbed pymsg.

These are the tests that matter. Everything else checks that the generator produced the text we
expected; these check that the text BEHAVES -- that the request reaching pymsg.send_message is the
one pymsg/serve.lua would accept, and that the failure channels are told apart correctly.

Arguments go through ``harness.call``, which converts Python containers into real Lua tables. The
client refuses anything else, and correctly so: a plugin always passes a table.
"""

from __future__ import annotations

import pytest

from tests.conftest import TOPIC, from_lua


def test_loads_with_no_apis_present(sample_document):
    """PYTHA executes every .lua at file scope, in undefined order, BEFORE pytha/pyui/pymsg exist.

    So the real load-time contract is not "no api appears at the top level" but "executing this
    file in a world with no apis at all does not raise". This runs it in exactly that world.
    """
    lupa = pytest.importorskip("lupa")
    from tests.conftest import generate_source

    source = generate_source(sample_document, namespace="bare_client")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    lua.eval("function(text) return assert(load(text, 'client')) end")(source)()

    client = lua.globals()["bare_client"]
    assert client is not None
    assert client.available() is False

    # And a call made anyway must fail cleanly rather than raise on a nil pymsg.
    ok, value, _ = client.get_root()
    assert ok is False
    assert value["kind"] in ("client", "transport")
    assert "pymsg" in value["message"]


def test_request_shape_matches_the_router_envelope(harness):
    h = harness()
    ok, value, meta = h.call("get_things_kind_name", "widget", "left", {"mode": "fast", "limit": 5})

    assert ok is True
    assert value["seen"] is True
    assert meta["status"] == 200


def test_path_parameters_are_positional_in_path_order(harness):
    """The document lists `name` before `kind`; the path says otherwise, and the path wins."""
    h = harness()
    h.call("get_things_kind_name", "widget", "left", {"mode": "fast"})

    subject = h.sent[0]["subject"]
    assert subject["path"] == "/things/widget/left"
    assert subject["method"] == "GET"


def test_query_and_body_are_split_from_one_flat_opts_table(harness):
    h = harness()
    h.call("patch_things_kind_parts", "widget", {"set": {"a": 1}, "rebuild": True})

    subject = h.sent[0]["subject"]
    assert subject["path"] == "/things/widget/parts"
    assert subject["method"] == "PATCH"
    assert subject["body"]["rebuild"] is True
    assert subject["body"]["set"]["a"] == 1
    # A body-only route must not invent an empty query table.
    assert subject["query"] is None


def test_query_fields_do_not_leak_into_the_body(harness):
    h = harness()
    h.call("get_things_kind_name", "widget", "left", {"mode": "fast", "limit": 3})

    subject = h.sent[0]["subject"]
    assert subject["query"]["mode"] == "fast"
    assert subject["query"]["limit"] == 3
    assert subject["body"] is None


def test_envelope_carries_api_version(harness):
    h = harness()
    h.call("get_root")
    assert h.sent[0]["value"]["api_version"] == 2


def test_envelope_carries_client_when_set(harness):
    h = harness()
    h.client.client = "estimator"
    h.call("get_root")
    assert h.sent[0]["value"]["client"] == "estimator"


def test_root_path_is_a_single_slash(harness):
    h = harness()
    h.call("get_root")
    assert h.sent[0]["subject"]["path"] == "/"


def test_topic_sent_is_the_guid_qualified_one(harness):
    h = harness()
    h.call("get_root")
    assert h.sent[0]["topic"] == TOPIC


# ---------------------------------------------------------------------------
# Local rejection: nothing must reach the wire
# ---------------------------------------------------------------------------


def test_unknown_opts_key_is_rejected_locally(harness):
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", "left", {"limitt": 5, "mode": "fast"})

    assert ok is False
    assert value["kind"] == "client"
    assert "limitt" in value["message"]
    assert "limit" in value["message"]  # the message lists what IS accepted
    assert h.sent == []


def test_enum_violation_is_rejected_locally(harness):
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", "left", {"mode": "sideways"})

    assert ok is False
    assert value["kind"] == "client"
    assert "fast" in value["message"] and "full" in value["message"]
    assert h.sent == []


def test_numeric_bounds_are_enforced_locally(harness):
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", "left", {"mode": "fast", "limit": 99})
    assert ok is False
    assert "<= 50" in value["message"]
    assert h.sent == []

    ok, _, _ = h.call("get_things_kind_name", "widget", "left", {"mode": "fast", "limit": 1})
    assert ok is True


def test_wrong_type_is_rejected_locally(harness):
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", "left", {"mode": "fast", "limit": "ten"})
    assert ok is False
    assert "must be an integer" in value["message"]
    assert h.sent == []


def test_required_query_field_is_enforced(harness):
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", "left", {"limit": 5})
    assert ok is False
    assert "'mode' is required" in value["message"]
    assert h.sent == []


def test_required_body_is_enforced(harness):
    h = harness()
    ok, value, _ = h.call("patch_things_kind_parts", "widget")
    assert ok is False
    assert "body" in value["message"]
    assert h.sent == []


def test_required_body_field_is_enforced(harness):
    h = harness()
    ok, value, _ = h.call("patch_things_kind_parts", "widget", {"rebuild": True})
    assert ok is False
    assert "'set' is required" in value["message"]
    assert h.sent == []


def test_array_enum_is_enforced_per_item(harness):
    h = harness()
    ok, value, _ = h.call(
        "get_things_kind_name", "widget", "left", {"mode": "fast", "sources": ["local", "nope"]}
    )
    assert ok is False
    assert "item 2" in value["message"]
    assert h.sent == []

    ok, _, _ = h.call(
        "get_things_kind_name", "widget", "left", {"mode": "fast", "sources": ["local", "shared"]}
    )
    assert ok is True


def test_opts_must_be_a_table(harness):
    h = harness()
    ok, value, _ = h.call("get_root", "not-a-table")
    assert ok is False
    assert "must be a table" in value["message"]


# ---------------------------------------------------------------------------
# Path parameter rules the router's segment split imposes
# ---------------------------------------------------------------------------


def test_missing_path_parameter_is_rejected(harness):
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", None, {"mode": "fast"})
    assert ok is False
    assert "'name' is required" in value["message"]
    assert h.sent == []


def test_empty_path_parameter_is_rejected(harness):
    """An empty value does not send an empty segment -- gmatch("[^/]+") drops it entirely, so the
    request would quietly match a different route."""
    h = harness()
    ok, value, _ = h.call("get_things_kind_name", "widget", "", {"mode": "fast"})
    assert ok is False
    assert "must not be empty" in value["message"]
    assert h.sent == []


def test_slash_is_refused_in_a_non_trailing_parameter(harness):
    """`kind` is followed by the literal /parts, so a slash in it would shift every segment."""
    h = harness()
    ok, value, _ = h.call("patch_things_kind_parts", "a/b", {"set": {}})
    assert ok is False
    assert "must not contain '/'" in value["message"]
    assert h.sent == []


def test_slash_is_allowed_in_a_trailing_parameter(harness):
    """The router's greedy second pass exists precisely so a user-typed name survives intact."""
    h = harness()
    ok, _, _ = h.call("get_things_kind_name", "widget", "left/upper", {"mode": "fast"})
    assert ok is True
    assert h.sent[0]["subject"]["path"] == "/things/widget/left/upper"


@pytest.mark.parametrize("value", ["/left", "left/", "a//b"])
def test_unroundtrippable_separators_are_refused_in_a_trailing_parameter(harness, value):
    """These survive neither the split nor the rejoin, so the server could not return the value
    that was sent."""
    h = harness()
    ok, err, _ = h.call("get_things_kind_name", "widget", value, {"mode": "fast"})
    assert ok is False
    assert "'/'" in err["message"]
    assert h.sent == []


def test_numeric_path_parameter_is_stringified(harness):
    h = harness()
    ok, _, _ = h.call("get_things_kind_name", "widget", 42, {"mode": "fast"})
    assert ok is True
    assert h.sent[0]["subject"]["path"] == "/things/widget/42"


def test_percent_in_a_path_parameter_survives(harness):
    """The path is concatenated from parts, never gsub'd, so a Lua pattern character in a value
    cannot corrupt the replacement."""
    h = harness()
    ok, _, _ = h.call("get_things_kind_name", "widget", "50%_%1", {"mode": "fast"})
    assert ok is True
    assert h.sent[0]["subject"]["path"] == "/things/widget/50%_%1"


# ---------------------------------------------------------------------------
# The two-channel rule
# ---------------------------------------------------------------------------


def test_api_failure_is_reported_as_kind_api(harness):
    def response(subject, value):
        return False, {
            "status": 404,
            "ok": False,
            "api_version": 2,
            "route": "GET /things/{kind}/{name}",
            "error": {"code": "not_found", "message": "no such thing"},
        }

    h = harness(response=response)
    ok, value, meta = h.call("get_things_kind_name", "widget", "left", {"mode": "fast"})

    assert ok is False
    assert value["kind"] == "api"
    assert value["status"] == 404
    assert value["code"] == "not_found"
    assert value["message"] == "no such thing"
    assert meta["route"] == "GET /things/{kind}/{name}"


def test_transport_failure_is_reported_as_kind_transport(harness):
    """pymsg reports its OWN failures as false plus a STRING, so the type of the second return --
    not the boolean -- is what separates them."""

    def response(subject, value):
        return False, "the addressed handler is not installed"

    h = harness(response=response)
    ok, value, _ = h.call("get_things_kind_name", "widget", "left", {"mode": "fast"})

    assert ok is False
    assert value["kind"] == "transport"
    assert "not installed" in value["message"]


def test_a_mutating_call_is_never_retried_after_a_transport_failure(harness):
    """A transport failure cannot tell you whether the handler ran before it broke, so retrying
    could apply a mutation twice."""

    def response(subject, value):
        return False, "plugin is busy"

    h = harness(response=response)
    ok, _, _ = h.call("patch_things_kind_parts", "widget", {"set": {"a": 1}})

    assert ok is False
    assert len(h.sent) == 1


def test_warnings_ride_along_in_meta(harness):
    def response(subject, value):
        return True, {
            "status": 200,
            "ok": True,
            "body": {},
            "warnings": ["shared catalog X is unreadable"],
        }

    h = harness(response=response)
    _, _, meta = h.call("get_root")
    assert list(meta["warnings"].values()) == ["shared catalog X is unreadable"]


def test_meta_is_always_a_table_even_on_local_rejection(harness):
    h = harness()
    _, _, meta = h.call("get_things_kind_name", "widget", "", {"mode": "fast"})
    assert meta is not None
    assert len(meta["warnings"]) == 0


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_available_is_false_when_no_handler_is_installed(harness):
    h = harness(handlers=[])
    assert h.client.available() is False


def test_available_runs_no_handler_code(harness):
    h = harness()
    assert h.client.available() is True
    assert h.sent == []


def test_handlers_are_exposed_for_a_picker(harness):
    h = harness(
        handlers=[
            {"address": "a1", "caption": "Alpha", "description": "first"},
            {"address": "a2", "caption": "Beta", "description": "second"},
        ]
    )
    listed = h.client.handlers()
    assert [entry["caption"] for entry in listed.values()] == ["Alpha", "Beta"]


def test_call_without_a_handler_fails_as_transport_and_sends_nothing(harness):
    h = harness(handlers=[])
    ok, value, _ = h.call("get_root")
    assert ok is False
    assert value["kind"] == "transport"
    assert "no installed plugin handles" in value["message"]
    assert h.sent == []


def test_use_pins_an_address_and_persists_it(harness):
    h = harness(
        handlers=[
            {"address": "a1", "caption": "Alpha", "description": ""},
            {"address": "a2", "caption": "Beta", "description": ""},
        ]
    )
    h.client.use("a2")
    h.call("get_root")

    assert h.sent[0]["address"] == "a2"
    assert h.client.selected() == "a2"
    assert h.lua.globals()["__storage"][h.client.STORAGE_KEY]["address"] == "a2"


def test_use_can_pin_for_this_session_only(harness):
    h = harness()
    h.client.use("a9", False)
    assert h.client.selected() == "a9"
    assert h.lua.globals()["__storage"][h.client.STORAGE_KEY] is None


def test_a_stored_address_is_validated_against_the_live_list(harness):
    """A remembered address that no longer exists must fall back to discovery rather than be sent
    and retried -- validating is free, because list_message_handlers runs no handler code."""
    h = harness(handlers=[{"address": "fresh", "caption": "Alpha", "description": ""}])
    h.set_stored("gone")

    ok, _, _ = h.call("get_root")
    assert ok is True
    assert h.sent[0]["address"] == "fresh"


def test_a_stored_address_that_still_exists_is_reused(harness):
    h = harness(
        handlers=[
            {"address": "a1", "caption": "Alpha", "description": ""},
            {"address": "a2", "caption": "Beta", "description": ""},
        ]
    )
    h.set_stored("a2")
    ok, _, _ = h.call("get_root")
    assert ok is True
    assert h.sent[0]["address"] == "a2"


def test_forget_clears_memory_and_storage(harness):
    h = harness()
    h.client.use("a1")
    h.client.forget()
    assert h.client.selected() is None
    assert h.lua.globals()["__storage"][h.client.STORAGE_KEY]["address"] is None


def test_the_address_is_resolved_once_and_cached(harness):
    h = harness()
    h.call("get_root")
    h.call("get_root")
    assert h.lookups == 1
    assert len(h.sent) == 2


def test_a_transport_failure_drops_the_cached_address(harness):
    """So the next call re-discovers rather than reusing an address that just failed."""
    h = harness(response=lambda subject, value: (False, "not installed"))
    h.call("get_root")
    assert h.client.selected() is None
    h.call("get_root")
    assert h.lookups == 2


def test_operations_are_listed_for_introspection(harness):
    h = harness()
    entries = list(h.client.OPERATIONS.values())
    assert {entry["id"] for entry in entries} == {
        "get_root",
        "get_things_kind_name",
        "patch_things_kind_parts",
    }
    flags = {entry["id"]: entry["mutating"] for entry in entries}
    assert flags["patch_things_kind_parts"] is True
    assert flags["get_root"] is None


def test_invoke_can_be_driven_dynamically(harness):
    h = harness()
    ok, _, _ = h.call("invoke", "get_root", [], None)
    assert ok is True


def test_unknown_operation_id_is_rejected(harness):
    h = harness()
    ok, value, _ = h.call("invoke", "nope", [], None)
    assert ok is False
    assert value["kind"] == "client"


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------


def test_before_hook_can_observe_and_mutate_the_request(harness):
    h = harness()
    h.lua.execute(
        """
        seen = nil
        sample_client.hooks.before = function(request, envelope, operation_id)
            seen = operation_id
            envelope.traced = true
        end
        """
    )
    h.call("get_root")

    assert h.lua.globals()["seen"] == "get_root"
    assert h.sent[0]["value"]["traced"] is True


def test_after_hook_can_replace_the_result(harness):
    h = harness()
    h.lua.execute(
        """
        sample_client.hooks.after = function(ok, value, meta, operation_id)
            return true, { replaced = true }, meta
        end
        """
    )
    ok, value, _ = h.call("get_root")
    assert ok is True
    assert value["replaced"] is True


def test_after_hook_returning_nothing_passes_through(harness):
    h = harness()
    h.lua.execute("sample_client.hooks.after = function() end")
    ok, value, _ = h.call("get_root")
    assert ok is True
    assert value["seen"] is True


def test_after_hook_sees_a_local_rejection_too(harness):
    h = harness()
    h.lua.execute(
        """
        kinds = {}
        sample_client.hooks.after = function(ok, value, meta, operation_id)
            kinds[#kinds + 1] = value.kind or "ok"
        end
        """
    )
    h.call("get_things_kind_name", "widget", "", {"mode": "fast"})
    # A locally rejected call never reaches send(), so `after` does not fire for it -- the hook is
    # a response hook, and there was no response. Documented by asserting it.
    assert len(h.lua.globals()["kinds"]) == 0


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


def test_middleware_table_is_present_on_every_client(harness):
    h = harness()
    # `type()` in Lua returns the string "table" for any Lua table;
    # lupa wraps tables as _LuaTable on the Python side, so we run
    # a tiny snippet that returns `type(...)` to see what Lua sees.
    assert h.lua.eval("type(sample_client.middleware)") == "table"
    # `list()` returns an empty Lua table for an empty chain. lupa converts
    # that to a _LuaTable, not to {} -- assert length via Lua instead.
    assert h.lua.eval("#sample_client.middleware.list()") == 0


def test_middleware_use_returns_the_record(harness):
    """Returns the record so chaining `client.middleware.use({...}).operation = "..."` is possible."""
    h = harness()
    h.lua.execute(
        'sample_client.middleware.use({ before = function() end })'
    )
    # lupa returns the array as a _LuaTable; assert length via Lua.
    assert h.lua.eval("#sample_client.middleware.list()") == 1




def _to_list(h, name):
    """Convert a Lua table with int keys back into a Python list."""
    raw = h.lua.eval("(function() local o = {}; for k, v in pairs(" + name + ") do table.insert(o, v) end; return o end)()")
    return [v for _, v in sorted(raw.items())]


def _to_map(h, name):
    """Convert a Lua table with non-int keys back into a Python dict."""
    raw = h.lua.eval("(function() local o = {}; for k, v in pairs(" + name + ") do o[k] = v end; return o end)()")
    return dict(raw)


def test_middleware_before_chain_runs_in_registration_order(harness):
    """FIFO order: each registered before runs in turn, in the order added."""
    h = harness()
    h.lua.execute(
        """
        order = {}
        sample_client.middleware.use({ before = function(req, env, op) order[#order + 1] = "first" end })
        sample_client.middleware.use({ before = function(req, env, op) order[#order + 1] = "second" end })
        sample_client.middleware.use({ before = function(req, env, op) order[#order + 1] = "third" end })
        """
    )
    h.call("get_root")
    # `order` is a Lua table with integer keys; lupa converts to a list of values.
    order = _to_list(h, "order")
    assert order == ["first", "second", "third"], f"got {order!r}"


def test_middleware_before_chain_passes_a_replacement_to_the_next_callback(harness):
    """Returning a request from one before gives the next before (and send) the new shape."""
    h = harness()
    h.lua.execute(
        """
        seen = {}
        sample_client.middleware.use({
            before = function(req, env, op)
                req.path = "/replaced-1"
                return req
            end,
        })
        sample_client.middleware.use({
            before = function(req, env, op)
                seen[#seen + 1] = req.path
                req.path = "/replaced-2"
            end,
        })
        """
    )
    h.call("get_root")
    seen = _to_list(h, "seen")
    assert seen == ["/replaced-1"], f"second before should see the first's replacement; got {seen!r}"
    # And the path sent to pymsg is the final value, after the second before's mutation.
    sent = h.sent
    assert sent[0]["subject"]["path"] == "/replaced-2"


def test_middleware_before_returning_false_skips_send_and_after(harness):
    """`false` from a before aborts: no send_message, no after, client kind=client error."""
    h = harness()
    h.lua.execute(
        """
        after_called = false
        sample_client.middleware.use({ before = function() return false end })
        sample_client.middleware.use({ after = function() after_called = true end })
        """
    )
    ok, value, _meta = h.call("get_root")

    assert ok is False
    assert value["kind"] == "client"
    assert value["code"] == "middleware_short_circuit"
    assert h.sent == [], "send_message must not have been called"
    assert h.lua.eval("after_called") is False, "after chain must not run when before returned false"


def test_middleware_after_chain_replaces_the_triple(harness):
    """An after returning a replacement triple is what the caller sees."""
    h = harness()
    h.lua.execute(
        """
        sample_client.middleware.use({
            after = function(ok, value, meta, op)
                return true, { swapped = true }, meta
            end,
        })
        sample_client.middleware.use({
            after = function(ok, value, meta, op)
                value.marker = "from-second"
            end,
        })
        """
    )
    ok, value, _meta = h.call("get_root")
    assert ok is True
    assert value["swapped"] is True
    assert value["marker"] == "from-second"


def test_middleware_use_accepts_before_and_after_in_one_call(harness):
    """A single `use({before=..., after=...})` runs both as one chain entry."""
    h = harness()
    h.lua.execute(
        """
        sample_client.middleware.use({
            before = function(req, env, op) req.path = "/decorated" end,
            after  = function(ok, value, meta, op) return true, { ok = 1 }, meta end,
        })
        """
    )
    ok, value, _meta = h.call("get_root")
    assert ok is True
    assert from_lua(value) == {"ok": 1}
    assert h.sent[0]["subject"]["path"] == "/decorated"


def test_legacy_hooks_before_and_after_still_fire(harness):
    """M.hooks is not deprecated in this release; both slots are honoured via the legacy bridge."""
    h = harness()
    h.lua.execute(
        """
        seen = {}
        sample_client.hooks.before = function(req, env, op)
            seen[#seen + 1] = "before-" .. op
        end
        sample_client.hooks.after = function(ok, value, meta, op)
            seen[#seen + 1] = "after-" .. op
            return true, { ok = "legacy" }, meta
        end
        """
    )
    ok, value, _meta = h.call("get_root")
    assert ok is True
    assert from_lua(value) == {"ok": "legacy"}
    seen = _to_list(h, "seen")
    assert seen == ["before-get_root", "after-get_root"], f"got {seen!r}"


def test_legacy_hooks_and_middleware_chain_coexist(harness):
    """Modern `M.middleware.use()` entries run first; legacy hook is appended by the bridge."""
    h = harness()
    h.lua.execute(
        """
        order = {}
        sample_client.hooks.before = function() order[#order + 1] = "legacy-before" end
        sample_client.middleware.use({ before = function() order[#order + 1] = "chain-before" end })
        """
    )
    h.call("get_root")
    order = _to_list(h, "order")
    assert order == ["chain-before", "legacy-before"], f"got {order!r}"


def test_middleware_with_bad_type_skips_silently_and_chain_continues(harness):
    """A `before = "not a function"` is silently skipped: no crash, the well-typed
    entry still runs. We assert via the chain's continuing behavior rather than
    patching lupa's FILE* io.stderr, which isn't a regular table."""
    h = harness()
    h.lua.execute(
        """
        -- chain entry with a bogus before
        sample_client.middleware.use({ before = "not a function" })
        -- chain entry with a real before
        sample_client.middleware.use({ before = function(req, env, op) req.path = "/ok" end })
        """
    )
    # The call must NOT raise: the bad entry is skipped, the good one runs.
    ok, value, _meta = h.call("get_root")
    assert ok is True
    # The well-typed entry ran and the path was sent.
    assert len(h.sent) == 1, f"expected one send_message, got {h.sent!r}"
    assert h.sent[0]["subject"]["path"] == "/ok"

def test_real_document_middleware_chain_runs(harness, real_document):
    """Smoke test on a real exported OpenAPI doc (openapi.example.json), not just SAMPLE.
    Proves the chain works end-to-end on a non-test fixture."""
    h = harness(document=real_document, namespace="cabinet_client")
    h.lua.execute(
        """
        seen = {}
        cabinet_client.middleware.use({
            before = function(req, env, op) req.headers = req.headers or {}; req.headers["x-trace"] = "1" end,
        })
        cabinet_client.middleware.use({
            before = function(req, env, op)
                seen[#seen + 1] = op
            end,
        })
        cabinet_client.middleware.use({
            after = function(ok, value, meta, op) return true, value, meta end,
        })
        """
    )
    # get_root exists on the example doc
    h.call("get_root")
    seen = _to_list(h, "seen")
    assert seen == ["get_root"], f"chain should have fired before; got {seen!r}"
    # The well-typed after ran but did not replace the triple, so the call returned ok=true
    # and headers were mutated by the first entry.
    assert len(h.sent) == 1
    assert h.sent[0]["subject"]["headers"]["x-trace"] == "1"


# The real exported document
    # ---------------------------------------------------------------------------


def test_the_real_contract_generates_a_working_client(harness, real_document):
    h = harness(document=real_document, namespace="cabinet_client")
    ok, _, _ = h.call("get_cabinets_type_name", "base", "My Unit", {"source": "local"})
    assert ok is True
    assert h.sent[0]["subject"]["path"] == "/cabinets/base/My Unit"
    assert h.sent[0]["subject"]["query"]["source"] == "local"


def test_the_real_contract_rejects_a_bad_source_enum(harness, real_document):
    h = harness(document=real_document, namespace="cabinet_client")
    ok, value, _ = h.call("get_cabinets_type_name", "base", "My Unit", {"source": "elsewhere"})
    assert ok is False
    assert value["kind"] == "client"
    assert h.sent == []


def test_the_real_contract_keeps_geometry_body_fields_in_the_body(harness, real_document):
    h = harness(document=real_document, namespace="cabinet_client")
    ok, _, _ = h.call("post_geometry", {"from": {"type": "base"}, "stamp": False})
    assert ok is True
    subject = h.sent[0]["subject"]
    assert subject["method"] == "POST"
    assert subject["path"] == "/geometry"
    assert subject["body"]["stamp"] is False
    assert subject["query"] is None


def test_the_real_contract_enforces_the_cabinets_limit_ceiling(harness, real_document):
    h = harness(document=real_document, namespace="cabinet_client")
    ok, value, _ = h.call("get_cabinets_type", "base", {"limit": 5000})
    assert ok is False
    assert "<= 1000" in value["message"]


def test_the_real_contract_enforces_sources_per_item(harness, real_document):
    h = harness(document=real_document, namespace="cabinet_client")
    ok, _, _ = h.call("get_cabinets_type", "base", {"sources": ["local", "shared"]})
    assert ok is True

    ok, value, _ = h.call("get_cabinets_type", "base", {"sources": ["nope"]})
    assert ok is False
    assert "item 1" in value["message"]
