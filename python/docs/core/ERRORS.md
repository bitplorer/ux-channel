<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Server error mapping (uxchannel 0.1)

## Contract

Every action response is a **Result**:

```json
{ "ok": false, "ops": [], "error": { "code": "validation", "message": "…", "fields": {}, "retryable": false }, "meta": { … } }
```

HTTP status is a **secondary** signal for caches/proxies/browsers.  
**Clients must branch on `ok` / `error.code`, not only status.**

Source of truth: [`ux_channel/error_map.py`](../../src/ux_channel/protocol/error_map.py).

## Code → HTTP status

| Code | HTTP | Kind | Default retryable |
|------|------|------|-------------------|
| `unauthorized` | 401 | auth | no |
| `cap_expired` | 401 | auth | no; `ux-channel.js` [renews the Cap](../client/JS_RUNTIME.md#expired-caps) |
| `forbidden` | 403 | auth | no |
| `confirmation_required` | 403 | auth | no |
| `bad_request` | 400 | protocol | no |
| `validation` | 422 | validation | no |
| `not_found` | 404 | protocol | no |
| `payload_too_large` | 413 | protocol | no |
| `upgrade_required` | 426 | protocol | no |
| `conflict` | 409 | protocol | no |
| `rate_limited` | 429 | network | **yes** |
| `timeout` | 504 | network | no; **yes** if it only [waited for its turn](#one-action-after-the-other) |
| `unavailable` | 503 | network | no; **yes** from ux-channel itself, before the action |
| `render_error` | 500 | refresh | no |
| `internal` | 500 | protocol | no |
| `encode_error` | 500 | protocol | no |
| `not_implemented` | 501 | protocol | no |
| `cancelled` | 503 | network | no; only after-hooks see it |
| *(unknown)* | **422** | protocol | no |

## Who emits what

| Layer | Typical codes |
|-------|----------------|
| Preflight (origin, header, rate, size) | `forbidden`, `payload_too_large`, `rate_limited`, `upgrade_required` |
| Cap / auth | `unauthorized`; `cap_expired` when the lifetime is the only reason. A page from before a sign-in or sign-out gets a message for the visitor; the `ux_channel.security` log has the reason |
| Registry (unknown action, bad args) | `not_found`, `bad_request` |
| Action `raise ActionError` / `ch.fail.*` | `validation`, `forbidden`, … |
| Region paint total failure | `render_error`, outside an action. After one: [`meta.not_shown`](RESULT.md#done-but-not-shown) |
| Handler crash | `internal` |
| Encode / limits | `encode_error`, `payload_too_large`, for a failed Result. After an action that succeeded: [`meta.not_shown`](RESULT.md#done-but-not-shown) |
| An async action stopped after `action_timeout_s`, or a `TimeoutError` in an action | `timeout`: part of the work may be done. A sync action cannot be stopped: it runs to its end, and the caller gets its Result, also when it is late |
| Action cancelled, by a timeout of the app or a shutdown | `cancelled`, for the after-hooks; the caller gets the cancel at once, see [below](#a-cancelled-request) |

## Product API (`ch.fail`)

```python
return ch.fail.auth()                    # unauthorized
return ch.fail.forbidden()
return ch.fail.rate()                    # rate_limited
return ch.fail.valid(fields, region=…, html=…)  # validation + morph
return ch.fail.code("conflict", "Already paid")
```

```python
raise ActionError("validation", "Bad email", fields={"email": ["required"]})
```

## Meta enrichment (`ensure_error_meta`)

On every failed Result leaving `ActionRegistry._finalize` and host adapters:

| meta key | Meaning |
|----------|---------|
| `error_kind` | Client kind (`auth`, `validation`, `refresh`, …) |
| `http_status` | Status that hosts will use |
| `error.retryable` | `true` for `rate_limited`, if it was `null` |

## Hosts

| Host | Mapper |
|------|--------|
| FastAPI | `_status_for` → `http_status_for` |
| Starlette | `http_status_for` |
| Raw ASGI | `status_for` → `http_status_for` |

## Batch

Batch envelope uses `200` if merged `ok`, else **422** (individual items keep their own Result codes).

## Client alignment

Browser maps `error.code` → toast/kind in [CLIENT_ERRORS.md](CLIENT_ERRORS.md).  
Prefer `meta.error_kind` when present (server-authoritative).

```js
uxChannel.on("channel:error", ({ error, entry, result }) => {
  const kind = (result.meta && result.meta.error_kind) || entry.kind;
  ...
});
```

## Batch error code mapping

Per-item codes still use the **same** table as solo actions (`ERROR_HTTP_STATUS`).
The envelope **aggregates** them; it does not invent new codes.

### Mapping path

```text
batch[i].error.code
        │
        ▼
  http_status_for(item)     → item_statuses[i]
  kind_for_code(code)       → kind_counts
        │
        ▼
  Aggregate
    error_codes[]     codes in failure order
    item_codes[]      parallel to batch (null if ok)
    code_counts{}     frequency per code
    kind_counts{}     frequency per kind
    code_http{}       code → HTTP for codes present
    worst_code/kind   lowest severity among failures
        │
        ▼
  batch_http_status
    all_ok     → 200
    mixed      → 207  (HTTP does not pick a single error code)
    all_error  → ERROR_HTTP_STATUS[worst_code]  (via status severity)
    envelope   → single Result code (e.g. payload_too_large → 413)
```

### Example meta

```json
{
  "status_mode": "mixed",
  "http_status": 207,
  "item_statuses": [200, 422, 401],
  "item_codes": [null, "validation", "unauthorized"],
  "error_codes": ["validation", "unauthorized"],
  "code_counts": { "validation": 1, "unauthorized": 1 },
  "kind_counts": { "validation": 1, "auth": 1 },
  "code_http": { "validation": 422, "unauthorized": 401 },
  "worst_code": "unauthorized",
  "worst_kind": "auth"
}
```

On **mixed (207)** clients must not treat `worst_code` as “the” batch error —
apply each item. `worst_*` is for logging/metrics only.

On **all_error** the envelope HTTP status equals `code_http[worst_code]`
(severity order may prefer 401 over 422 even if validation appeared first).

### Severity (HTTP) used for worst

`500 → 504 → 503 → 501 → 429 → 401 → 403 → 413 → 409 → 404 → 400 → 426 → 422`

Ties: first failed item with that status wins.

### Diagnostics

```python
from ux_channel.protocol.error_map import map_batch_error_codes

summary = map_batch_error_codes(envelope)
# { status_mode, http_status, worst_code, code_counts, ... }
```

## Batch retry

Opt-in per-item retry for **retryable** failures only.

### Request body (`POST /ux-channel/batch`)

| Field | Default | Meaning |
|-------|---------|---------|
| `intents` | required | The list of Intents; the answer has their Results in `batch`, in the same order |
| `retry_retryable` | `false` | Enable retries |
| `max_retries` | `1` | Extra attempts after the first (capped at 5) |
| `retry_backoff_ms` | `50` | Sleep between attempts |

### What is retryable?

`retryable` says that the action has not started, so sending the call again cannot do the work twice. `ux-channel.js`
sends a call again by itself only then. Set it to `true` in an action only if nothing was done.
An action that did some work and then returns the Result of another call has to take the mark off.
A call that has used up its once-Cap is never `retryable`.

Uses `item_is_retryable(Result)`:

1. `error.retryable is True` → yes  
2. `error.retryable is False` → no  
3. else → `should_retry(code)`: only `rate_limited`

**Not** retried by default: `validation`, `unauthorized`, `forbidden`, …

### Response `meta.retry`

```json
{
  "enabled": true,
  "max_retries": 1,
  "backoff_ms": 50,
  "attempts": [1, 2],
  "retried_indices": [1],
  "recovered": 1,
  "exhausted": 0
}
```

| Field | Meaning |
|-------|---------|
| `attempts` | Dispatch count per returned item |
| `retried_indices` | Items that got at least one extra attempt |
| `recovered` | Failed then succeeded after retry |
| `exhausted` | Still retryable-fail after all attempts |

### Safety

- **Default off** — actions may not be idempotent.
- **Once-caps**: spent right before the action runs. A refused call (login, role, rate limit, arguments) keeps its cap, and so does one that did not get the action's lock in time; after the action has started, also when it fails, sign a fresh one. Only refused values (`validation`) bring a new one, in `meta.once_cap`. `ux-channel.js` puts it on the control after a single call; after a batch, your code does.
- `stop_on_error` runs **after** that item’s retry budget.
- Prefer retries for pure reads / refresh actions.

### Python

```python
from ux_channel.transport.batch import dispatch_batch, item_is_retryable

out = dispatch_batch(
    registry,
    items,
    retry_retryable=True,
    max_retries=2,
    retry_backoff_ms=25,
)
```

## Backoff strategies

Shared module: `ux_channel.backoff` (used by batch retry).

| Strategy | Formula (attempt = failures so far) | When |
|----------|-------------------------------------|------|
| `fixed` | `base_ms` | Default; simple 1–2 retries |
| `linear` | `base_ms * attempt` | Mild growth |
| `exponential` | `min(max, base * factor**(attempt-1))` | Server load, rate limits |
| `exponential_full_jitter` | `U(0, exp)` | **Best against thundering herd** |
| `exponential_equal_jitter` | `exp/2 + U(0, exp/2)` | Bounded + spread |

### Batch request fields

| Field | Default | Role |
|-------|---------|------|
| `retry_backoff_ms` | 50 | Base delay |
| `retry_backoff_max_ms` | 5000 | Cap |
| `retry_backoff_strategy` | `fixed` | See table |
| `retry_backoff_factor` | 2.0 | Exponential multiplier |

### Response `meta.retry.backoff` + `delays_ms`

```json
"retry": {
  "enabled": true,
  "max_retries": 3,
  "backoff": { "strategy": "exponential", "base_ms": 50, "max_ms": 5000, "factor": 2.0 },
  "backoff_ms": 50,
  "attempts": [4],
  "delays_ms": [[50, 100, 200]],
  "retried_indices": [0],
  "recovered": 0,
  "exhausted": 1
}
```

### Recommendations

| Context | Strategy |
|---------|----------|
| Batch max_retries ≤ 1 | `fixed` (default) |
| Rate limit / multi-tenant fan-in | `exponential_full_jitter` |
| Deterministic tests | `fixed` or `exponential` with `rng` seeded via `BackoffPolicy` |
| Client-side re-POST of failed items | Same policy; add jitter so tabs don’t align |

```python
from ux_channel.transport.backoff import BackoffPolicy, compute_backoff_ms

policy = BackoffPolicy(strategy="exponential_full_jitter", base_ms=50, max_ms=2000)
wait = policy.delay_ms(attempt=2)
```

## Retry-After override

When a failure carries **Retry-After** (HTTP header or `meta.retry_after` seconds),
batch backoff and clients treat it as a **minimum** wait (mode `max`, default).

### Sources (first hit)

1. `Result.meta.retry_after` / `retry_after_s`
2. `error.details.retry_after`
3. HTTP `Retry-After` header (delta-seconds or HTTP-date)

### Modes (`retry_after_mode`)

| Mode | Wait |
|------|------|
| `max` (default) | `max(computed_backoff_ms, retry_after_s * 1000)` |
| `replace` | `retry_after_s * 1000` only |
| `min` | `min(computed, ra_ms)` (rarely useful) |

### Producers

```python
return Result.failure("rate_limited", "slow down", retryable=True, retry_after=30)
# the limit per visitor sets retry_after to the wait until the next call fits
# HTTP adapters default Retry-After: 5 header for 429 if meta omits it
```

### Batch

```python
dispatch_batch(..., retry_retryable=True, retry_after_mode="max")
# meta.retry.delay_details[i][j] =
#   { computed_ms, retry_after_s, wait_ms, override, strategy, mode }
```

### HTTP

`POST /ux-channel/action` and `/ux-channel/batch` set `Retry-After` from result meta when status is 429 (or any mapped failure that carries meta).

### Client

`ux-channel.js` merges the header into `result.meta.retry_after` and emits `channel:retryAfter`.

## One action after the other

A sync action waits while a call of the same function, or of the same object for a method, still runs. An async action
does not wait. A framework that knows its components, such as ux-compose, can go further: all actions of one component,
sync and async, then run one after the other **for each visitor**, in the order they came. So two quick clicks cannot
save over each other.

- Another visitor and another component do not wait. A component whose state all visitors share has one line for all.
  The visitors take turns in it, one call each, so a call can wait for two actions of every other visitor who waits: keep them short.
- The visitor is the subject of the verified capability, under which the session state is stored. A guest has one too.
- An action may call another action of its own component. It runs at once, as a part of the first one, and the next
  click waits for both. Two that it starts at the same time (`asyncio.gather`) are not kept apart: await one, then the other.
- A call waits 10 seconds at most (a plain sync action: 30). Then the answer is `timeout` with `retryable: true`: the
  action has not started, and a once-Cap is not spent. At most 8 calls of one visitor wait in one line, counted like the
  rate limit; the next one gets this answer at once.
- The log line `action_busy` names the action that waited, the one that runs, and the ones the call came from. Two
  components that call each other at the same time are found there.

**It protects one server process.** With several workers two calls can still run at the same time, also with Redis. What
must be right, such as money or stock, needs its own check in the database: a transaction, a lock, or a condition in the update.

## A cancelled request

An action runs in a task of its own. When its request is cancelled, for example by a time limit in a middleware,
the request ends at once. An async handler gets the cancel; a sync handler runs on in its thread. The rest, such as
the after-hooks, the idempotency key and the audit entry, is finished in the background.

- **What belongs to the request may be closed by then.** A database session from a FastAPI dependency ends with the
  request, while a sync action still uses it. Open it in the action instead.
- **A repeat with the same idempotency key right after the cancel** can be told that the first call is still in
  progress. Its slot in `max_in_flight` is also taken until the action has ended.
- **A ContextVar that a handler sets** is not seen by the code that called `async_dispatch`. What the caller has set
  is there in the handler.
- **At shutdown** such actions get 3 seconds, before your own shutdown code runs. After that a warning in the log
  says how many still run.
