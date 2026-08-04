# pytha-REST

Codegen for **pymsg** APIs in PYTHA: an OpenAPI 3.1 document in, a ready-to-drop **Lua client** out.

Any plugin that exposes a REST-style router over a pymsg message handler can be described as an
OpenAPI document and consumed from another plugin without a compile-time or load-time dependency
between them. This turns that document into the client.

The transport is not HTTP. A generated call becomes

```lua
pymsg.send_message(TOPIC, address, { method, path, query, body }, { api_version })
```

Method and path are *addressing only* — the document borrows OpenAPI's shape so the tooling
ecosystem works, and the client is what translates that shape back into messages.

## The two halves

**`pytha_REST/` — the generator (Python 3.11+, stdlib only).** A CLI that reads any openapi schema file and
writes a Lua client. Runs outside PYTHA, so it needs no plugin and no sandbox.

**`openapi.lua` / `route.lua` / `ui.lua` — the exporter (Lua).** These live in the plugin and
produce the `openapi.json` the generator consumes. They are `schemagen`, kept in their own
`division_ns.schemagen` namespace so they can be lifted into a separate plugin with minimal change:

- **`openapi.lua`** — `schemagen.build_openapi(opts)`. A pure data transform (no pytha, no pyio)
  rendering a pymsg route contract into an OpenAPI 3.1 document. Reads the contract from
  `opts.routes` / `opts.schemas` if given, otherwise falls back to the in-process router
  (`api.describe_routes` / `api.describe_schemas`).
- **`route.lua`** — the only host coupling: registers `GET /openapi.json` on the router.
- **`ui.lua`** — the Schema panel that writes the document to a folder the user picks.

## Using the generator

```bash
python -m pytha_REST generate openapi.example.json -o cabinet_client.lua
```

Four subcommands, each taking the document as its first argument:

| command | what it does |
| --- | --- |
| `generate SPEC` | write the Lua client. Implied when no subcommand is given, so `pytha-REST openapi.json` works |
| `list SPEC` | print the operations the document declares |
| `check SPEC` | validate and report notes, writing nothing |
| `trace SPEC OP [args…]` | run one operation for real and print the message it would send |

Options shared by all four: `--namespace NAME` (the Lua global to attach to; defaults to a slug of
the service title), `--topic GUID/TOPIC`, `--publisher GUID`, `--api-version N`, `--quiet`.
`generate` adds `-o PATH` (defaults to `<namespace>.lua`; `-` writes to stdout).

### If `python -m pytha_REST` says "No module named pytha_REST"

Check which interpreter you actually have:

```bash
python -c "import sys; print(sys.executable); print(sys.path[0])"
```

If that prints something other than your own Python — a bundled interpreter from another
application, say — it is shadowing yours on `PATH`. Embedded Python distributions ship a `._pth`
file that suppresses the usual path setup, including the current directory, so `-m` can never find
a local package. Either call your real interpreter by full path, or put it (and its `Scripts`
directory) earlier on `PATH`.

## Tracing a call

`trace` runs the **real generated client** in an embedded Lua interpreter against a stubbed
`pymsg`, then prints the message it produced — so you can see exactly what would go over the wire
without PYTHA, a plugin, or a running service. Needs `pip install lupa`; generation itself stays
stdlib only.

```bash
python -m pytha_REST trace openapi.example.json get_cabinets_type_name base "My Unit" source=local
```

```
operation   get_cabinets_type_name   (GET /cabinets/{type}/{name})
flags       needs-session
topic       70E9C62E-…/CABINET-API-1   api_version 2

path parameters
  type = "base"
  name = "My Unit"
opts
  source = "local"

pymsg.send_message
  topic   = "70E9C62E-…/CABINET-API-1"
  address = "trace-address-1"
  subject = {
              "method": "GET",
              "path": "/cabinets/base/My Unit",
              "query": { "source": "local" }
            }
  value   = { "api_version": 2 }

result      ok
```

**Arguments.** The first N tokens are the path parameters *in path order*; every token after that
is `key=value` for the flat opts table. Values are read as JSON when they parse and as plain strings
otherwise, so `limit=10` is a number, `stamp=false` a boolean, `from={"type":"base"}` a table, and
`base` a string. Path values are consumed positionally first, so one containing `=` needs no
escaping.

**Exit code is the call's own outcome** — `0` succeeded, `1` did not, `2` the trace could not be set
up — which makes it usable as a smoke test:

```bash
python -m pytha_REST trace openapi.example.json get_cabinets_type base limit=5000
```

```
pymsg.send_message  NOT CALLED -- nothing was sent

result      REJECTED LOCALLY -- nothing was sent
kind        client
message     GET /cabinets/{type}: query field 'limit' must be <= 1000, got 5000
```

All three failure channels can be simulated, so error handling is traceable too:

```bash
python -m pytha_REST trace openapi.example.json get_types --response '{"status":404,"ok":false,"error":{"code":"not_found","message":"nope"}}'
```

```bash
python -m pytha_REST trace openapi.example.json get_types --transport-error "plugin is busy"
```

```bash
python -m pytha_REST trace openapi.example.json get_types --no-handler
```

`--response` picks its channel the way the router does: an object with `ok: false` or a status of
400 or more is answered on pymsg's failure channel. Add `--json` for a machine-readable trace.

## Getting a document

The document comes from the **running router**, never from parsing source. A plugin author declares
routes with `route()` and PYTHA holds the resulting table; `schemagen` asks that live table what
exists (`api.describe_routes` / `api.describe_schemas`) and renders it. Export it from the **Schema
panel** in PYTHA, or fetch `GET /openapi.json` over pymsg.

That is the only source of truth. Nothing here reads Lua source to work out what the API is — the
route table is built by code that ran, so it already accounts for anything conditional, and a static
reader would be guessing.

`openapi.example.json` is one such export, checked in so the generator can be tested against a
contract it did not invent.

### The topic is not optional

A document with no `x-pymsg` block carries no topic, and the generator refuses to guess — pass one
explicitly:

```bash
python -m pytha_REST generate openapi.json --topic 70E9C62E-E0C1-4AD4-8746-2AD93CFFEEA0/CABINET-API-1 --api-version 2 -o cabinet_client.lua
```

A *bare* topic is resolved against the **calling** plugin's guid, so a generated client that sent
`"api"` would look up a topic its own plugin never published and find zero handlers. The topic must
be the long `PUBLISHER-GUID/TOPIC` form; the generator rejects anything else rather than emitting a
client that silently finds nothing.

`openapi.lua` emits the addressing as a root `x-pymsg` block, so a freshly exported document is
self-describing and needs no flags at all.

Note that per-operation `x-topic` is **not** the pymsg topic — it was the route's internal
`api`/`ui` label, and the current `serve.lua` no longer emits it, there being one message handler
now. Only the root `x-pymsg` block addresses the service.

## The generated client

One flat `.lua` file. Drop it anywhere in a plugin folder: PYTHA loads every `.lua` at file scope
in undefined order before any api exists, so the file does table writes only and resolves
`pymsg`/`pyio` on first call. Nothing to require, no load order to arrange.

```lua
-- path params positional in PATH order; query and body together in one flat opts table
local ok, value, meta = cabinet_configurator_client.get_cabinets_type_name(
    "base", "My Unit", { source = "local" })

local ok, cabinet = cabinet_configurator_client.post_geometry({
    from = { type = "base" },
    dimensions = { width = 600 },
})
```

Every operation returns `ok, value, meta`:

| | |
| --- | --- |
| `ok == true` | `value` is the response body table |
| `ok == false` | `value` is `{ kind, message, status, code, detail }` |

`kind` separates the three ways a call can fail:

- **`client`** — rejected locally; **nothing was sent**. Unknown field, bad enum, out-of-range
  number, missing required field, unusable path parameter.
- **`transport`** — pymsg could not deliver (no handler, wrong topic, plugin busy, handler raised).
- **`api`** — the service ran and refused; `status` and `code` say how.

`meta` is always a table: `{ status, route, api_version, warnings }`.

### Discovery

```lua
local client = cabinet_configurator_client
if not client.available() then return end          -- free; runs no handler code

for _, handler in ipairs(client.handlers()) do     -- caption/description for a picker
    print(handler.caption, handler.address)
end
client.use(chosen_address)                         -- pinned, and remembered across sessions
```

Addresses are stable across sessions and across an upgrade of the handler's plugin, so a user's
choice is worth persisting. A remembered address is **validated against the live handler list**
before first use rather than being sent optimistically and retried — `list_message_handlers` runs
no handler code, so validating is free, and it means a mutating call is never sent twice on the
strength of a stale address. A transport failure cannot tell you whether the handler ran before it
broke, so this client never silently retries.

### Hooks

```lua
client.hooks.before = function(request, envelope, operation_id)
    envelope.client = "estimator"                  -- or return a replacement request
end

client.hooks.after = function(ok, value, meta, operation_id)
    -- return a replacement (ok, value, meta) triple, or nothing to pass through
end
```

`before`/`after` wrap the transport, so `after` does not fire for a call rejected locally — there
was no response to hook.

### What the client checks, and what it does not

Enforced locally, before anything is sent: unknown field names (the message lists what *is*
accepted), declared types, enums, `const`, numeric bounds and `multipleOf`, string lengths, array
lengths and item types, required query/body fields, and a required body.

Not enforced: `pattern`. JSON Schema patterns are ECMA regular expressions and Lua patterns are a
different language, so translating them would silently accept or reject the wrong strings. The
service validates them. Nested object contents are likewise left to the service.

### Path parameters

Positional, in the order they appear in the **path** — not the order the document lists them.
`openapi.lua` sorts the `parameters` array alphabetically, which is legal (order is not semantic in
OpenAPI) but would reverse `/cabinets/{type}/{name}`.

The router splits paths with `gmatch("[^/]+")`, which *drops* empty pieces, so the client refuses
values that would silently change the route:

- an **empty** value — it removes a segment rather than sending a blank one;
- a `/` in a **non-trailing** parameter — it shifts every segment after it;
- a leading `/`, trailing `/`, or `//` in a **trailing** parameter — these cannot survive the split
  and rejoin, so the value returned would not be the value sent.

A `/` *inside* a trailing parameter is allowed: the router retries matching with the last parameter
swallowing the remainder, which is exactly what lets a user-typed cabinet name through intact.

Names that would shadow something the client calls are suffixed — `/cabinets/{type}` generates
`get_cabinets_type(type_, opts)`, because a parameter named `type` would otherwise shadow the
`type()` the validator uses.

### Two things Lua imposes

- A table cannot hold `nil`, so **omitting** a key is the only way to say "not set". There is no
  way to send an explicit null.
- Element handles and path handles cross pymsg **natively** — pass them straight through, never
  serialise them. Functions do not cross; they arrive as `nil`.

### Middleware

`M.middleware.use({ before = fn, after = fn })` registers a callback on the chain. The chain runs
FIFO; every registered `before` runs unless one returns exactly `false`, which aborts the call and
skips the `after` chain. A returned table from a `before` replaces the request for the next
callback and for `send_message`. `after` callbacks see `(ok, value, meta, operation_id)` and may
return a replacement triple (or `nil` to pass through).

```lua
-- Add headers to every outbound call
client.middleware.use({
    before = function(req, env, op) req.headers = req.headers or {} end,
})

-- Log every successful response
client.middleware.use({
    after = function(ok, value, meta, op)
        if ok then print(op .. ": " .. tostring(value.status or "ok")) end
    end,
})

-- Replace the transport for a single operation
client.middleware.use({
    before = function(req, env, op)
        if op == "send_draft" then return false end  -- short-circuit, no send
    end,
})
```

`M.middleware.list()` returns a copy of the chain for introspection. The legacy `M.hooks.before`
and `M.hooks.after` slots are still honoured for this release: whatever's set on them at first
`invoke` is captured by an internal bridge and runs as the last chain entry, so modern
`use({...})` callbacks fire first.

A callback of the wrong type on the chain (typo, wrong shape) is **silently skipped** with a
stderr note rather than raised — a bad registration never breaks subsequent calls.

## Tests

```bash
python -m pytest
```

The suite uses a real Lua interpreter (`lupa`) and **executes** the generated client against a
stubbed `pymsg`/`pyio` rather than grepping the emitted text. Tests that need lupa skip cleanly
without it.

| file | what it covers |
| --- | --- |
| `test_contract.py` | loading and normalising the document |
| `test_naming.py` | Lua-safe names, and the collisions that are refused |
| `test_luagen.py` | literals, path building, properties of the emitted source |
| `test_client_runtime.py` | the client *running*: request shape, every local rejection, both failure channels, discovery, hooks |
| `test_roundtrip.py` | `openapi.lua` → document → generator → a client that dispatches |
| `test_roundtrip_matrix.py` | the same loop across the whole `ApiFieldSpec` vocabulary |
| `test_generic.py` | ~80 deliberately nasty documents: each must produce valid Lua or a named refusal |
| `test_trace.py` | `trace`: argument parsing, channel selection, exit codes, reporting |

`test_generic.py` is the genericity guard. Anything that parses but misbehaves is the failure mode
it exists to catch, so the cases that once did exactly that have behavioural tests of their own —
a newline in a `summary` used to end the `---` comment and turn prose into code; an `operationId`
of `invoke` replaced the dispatcher with a wrapper that called itself; a path parameter named
`opts` produced `function M.op(opts, opts)`, which Lua accepts and where the second binding wins,
so the path value silently vanished.

The suite is mutation-checked: breaking the emitter's bounds handling, path-parameter ordering,
array-item enums, required-field lists, tail flags, string escaping, comment flattening, shared
path-item parameters, or `openapi.lua`'s addressing block each makes it fail.

## Extracting schemagen into its own plugin

1. Move the `.lua` files into the new plugin.
2. Drop `route.lua` (or repurpose it). Instead the new plugin fetches the contract over pymsg:
   `GET /routes -> { routes = [...] }`, and calls
   `schemagen.build_openapi({ routes = those_routes, schemas = those_schemas })`.
3. `openapi.lua` needs **no changes** — it already accepts the contract as input, which is why
   `build_openapi` takes `routes`/`schemas`/`publisher`/`pymsg_topic`/`api_version` as parameters
   rather than reaching into `division_ns.api` directly.
