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
| `meta` | `action`, `duration_ms`, `runtime`, `once_cap` (a new Cap after refused values), `not_shown` ([below](#done-but-not-shown)), … |

## Common ops

| `op` | Purpose |
|------|---------|
| `morph` | Patch DOM at `target` with `html` |
| `toast` | User message |
| `navigate` / `push_url` | Navigation (unsafe schemes stripped) |
| `refresh` | Paint the elements in `targets` as the page shows them now ([the page fetches itself](../client/JS_RUNTIME.md#paint-a-part-of-the-page-again)) |
| `swap` | Paint the element anew (morph) |
| `bridge.*` | npm bridge lifecycle |
| `signal.set` | Set `path` to `value`; `null` clears it |
| `seq` / `timer.set` / `timer.clear` / `invoke` | Ops that carry or cancel other ops |
| `noop` | Dropped / no-op |

Schema file: [`ux-channel-result.schema.json`](../ux-channel-result.schema.json).


## Done, but not shown

An action that has run and succeeded does not answer with a failure only because its page could not be updated:
the visitor would do the work a second time. When its page cannot be updated, the Result is `ok=true` with one notice, "Done, but this page could not be
updated. Reload it.", and `meta.not_shown` says why, for callers that show no notice:

| `meta.not_shown` | Why |
|------------------|-----|
| `payload_too_large` | Over `max_html_bytes`, `max_ops` or `max_result_bytes`. The log has the size and the limit |
| `render_error` | No region could be painted, or the painting raised |
| `encode_error` | What the action returned is no Result, op or HTML with a target, or cannot be written as JSON |

If it is too large, all paints are left out (ops with `html` or `props`) and the others are sent. If that is still
too large, only `navigate`, `reload` and `push_url` are. A repeat with the same `idempotency_key` gets the same answer.
A Result that is a failure itself stays one, also when it is too large. So does the refusal of an after-hook.

## Refresh errors (0.1)

What `ch.done` and `ch.refresh` return. An action that returns the first two answers as [above](#done-but-not-shown).

| Case | Result |
|------|--------|
| All uids missing/crash, no notice | `ok=false`, `error.code=render_error`, `meta.refresh_errors` |
| All fail **with** notice | `ok=false`, same error, ops include **warning** toast (not a false success) |
| Partial fail | `ok=true`, morph survivors, `meta.refresh_errors` |
| `go=` after failed refresh | As above, with the `navigate` op. From an action the browser follows it |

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
