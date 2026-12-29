<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Intent & Result — uxchannel 0.1

Wire protocol version field: **`"v": "1"`**.

## Intent

| Field | Role |
|-------|------|
| `v` | Protocol major (`"1"`) |
| `action` | Dotted action name |
| `args` | JSON object |
| `cap` | Capability token (required when `require_cap`) |
| `target` | Optional morph hint |
| `request_id` | Correlation. Letters, digits and `-_.:`, up to 128; any other is replaced by a new one |
| `form` | Progressive enhancement fields (do not override sealed trust) |
| `idempotency_key` | Optional dedupe |
| `meta` | `hello` (what the client can do; `ux-channel.js` always sends it), `trace`, `flow_id`, and any key of your own. **Untrusted input from the browser:** never use it for identity or permission. A `ch.before` / `ch.after` hook can read it, the action cannot |

## Result

| Field | Role |
|-------|------|
| `v` | Protocol major (`"1"`) |
| `ok` | Success flag |
| `ops` | Ordered apply list |
| `error` | `{code, message, fields?}` when not ok |
| `meta` | `action`, `duration_ms`, `runtime`, `once_cap` (a new Cap after refused values), … |

## Common ops

| `op` | Purpose |
|------|---------|
| `morph` | Patch DOM at `target` with `html` |
| `toast` | User message |
| `navigate` / `push_url` | Navigation (unsafe schemes stripped) |
| `swap` | outerHTML-style swap |
| `bridge.*` | npm bridge lifecycle |
| `signal.set` | Set `path` to `value`; `null` clears it |
| `seq` / `timer.set` / `timer.clear` / `invoke` | Ops that carry or cancel other ops |
| `noop` | Dropped / no-op |

Schema file: [`ux-channel-result.schema.json`](../ux-channel-result.schema.json).


## Refresh errors (0.1)

| Case | Result |
|------|--------|
| All uids missing/crash, no notice | `ok=false`, `error.code=render_error`, `meta.refresh_errors` |
| All fail **with** notice | `ok=false`, same error, ops include **warning** toast (not a false success) |
| Partial fail | `ok=true`, morph survivors, `meta.refresh_errors` |
| `go=` after failed refresh | Failure **preserved** (navigate op may still be present; client skips navigate on `ok=false`) |

### Client hooks (`ux-channel.js`)

```js
uxChannel.on("channel:error", ({ result, error }) => { ... });
uxChannel.on("channel:refreshErrors", ({ errors, result }) => { ... });
uxChannel.on("channel:pushError", (d) => { ... });  // SSE transport / bad JSON
uxChannel.on("channel:wsError", (d) => { ... });
// also: channel:beforeApply, channel:afterApply, channel:applied, channel:push
```

See also [CLIENT_ERRORS.md](CLIENT_ERRORS.md) for the browser error plane.

## Batch envelope

`BatchRequest` and `BatchResult` in the schema file. See [ERRORS.md — Batch envelope status](ERRORS.md#batch-envelope-status).
