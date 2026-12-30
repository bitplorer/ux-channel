<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Client error handling (ux-channel.js 0.1)

## Goals

1. One path for **protocol**, **network**, **validation**, **refresh**, and **op** failures.
2. Apps can observe everything without re-implementing fetch.
3. Stock UX (toasts / field highlights) is optional and non-duplicating.

## Events

| Event | When | `detail` |
|-------|------|----------|
| `channel:beforeApply` | Before ops | `{ result, preventApply, source }` — set `preventApply=true` to cancel |
| `channel:applyCancelled` | Cancelled apply | same |
| `channel:error` | Any `reportError` / failed Result | `{ result, error, kind, source, entry }` |
| `channel:fieldErrors` | `error.fields` painted | `{ fields }` |
| `channel:refreshErrors` | `meta.refresh_errors` | `{ result, errors, source }` |
| `channel:opError` | Single op threw | `{ op, index, error, result }` |
| `channel:networkError` | fetch timeout / offline | `{ error, message, result }` |
| `channel:afterApply` / `channel:applied` | After ops | result |
| `channel:push` / `channel:pushError` | SSE | topic / reason |
| `channel:wsError` | WebSocket | reason / code |

Kinds on `channel:error.kind`: `protocol` · `validation` · `auth` · `refresh` · `network` · `op` · `transport` · `stale` · `copy` · `unknown`.

## API

```js
// Listen (returns off())
const off = uxChannel.on("channel:error", (d) => {
  console.log(d.kind, d.error, d.entry);
});

// Configure
uxChannel.configure({
  autoToast: true,           // stock error toasts
  toastRefreshErrors: false, // toast partial refresh_errors
  fieldErrors: true,         // paint error.fields
  logSize: 40,
  dedupeMs: 2500,            // identical toast dedupe window
});

// Debug / support
uxChannel.lastErrors(20);
uxChannel.clearErrorLog();
uxChannel.reportError("custom", { message: "…", toast: true });

// Field helpers
uxChannel.applyFieldErrors({ email: ["Required"] });
uxChannel.clearFieldErrors();
```

## Body attributes

```html
<body
  data-channel-endpoint="/ux-channel/action"
  data-channel-dev
  data-channel-auto-toast="0"
  data-channel-toast-refresh-errors
  data-channel-field-errors="1"
  data-channel-error-log="50"
>
```

## Field errors (server)

```python
return Result.failure(
    "validation",
    "Fix the form",
    fields={"email": ["Required"], "qty": ["Must be ≥ 1"]},
)
```

```html
<input name="email" />
<span data-channel-error="email" hidden></span>
```

Client sets `aria-invalid`, `.ux-field-error`, and `role="alert"` on the message node.
It looks only in the form that sent the action. An answer without a sender (a push) looks in the whole page.

The message of a `validation` failure is a toast, unless a `morph` in the same Result painted it in an
element with `role="alert"`.

## Network / HTTP

| Condition | Behavior |
|-----------|----------|
| Timeout / offline | Synthetic `Result` (`timeout`/`network`), `channel:networkError`, toast once, `err.handled`. Not `retryable`: the action may have run, and the notice says so |
| Non-JSON 4xx/5xx | Synthetic failure → applyResult |
| 503/504 with `error.retryable: true` | Sent once more by itself: the action has not started. Any other failure is shown, and the visitor decides |
| 429 | Warning toast + body apply |

## Op isolation

If one op throws (bad selector, bridge crash) or the client refuses all of its HTML, remaining ops still run; `channel:opError` fires; toast only in **dev**.

## Cancel apply

```js
uxChannel.on("channel:beforeApply", (d) => {
  if (d.result.meta && d.result.meta.skip_client) d.preventApply = true;
});
```

## SSE / WS

Same `applyResult(result, { source })` path. Transport blips → `channel:pushError` / `channel:wsError`. Queue overflow on server drops **oldest** (prefer fresh morphs).

A lost connection comes back by itself: [Lost live connections](../client/JS_RUNTIME.md#lost-live-connections).
When the client gives up, it sends `channel:error` with the kind `auth` and the code `push_ended`, and tells the visitor.

## Recommended app pattern

```js
uxChannel.configure({ autoToast: false }); // use design-system toasts

uxChannel.on("channel:error", ({ kind, error, entry }) => {
  if (kind === "validation") return; // fields already painted
  app.toast.error(error.message);
  if (entry.retryable) app.showRetry();
});

uxChannel.on("channel:refreshErrors", ({ errors }) => {
  app.metrics.increment("uid.refresh_errors", errors.length);
});
```
