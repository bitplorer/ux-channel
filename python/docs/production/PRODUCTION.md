<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Production — ux-channel 0.1

### Brand lines

| Layer | Name |
|-------|------|
| **PyPI / pip** | `ux-channel` |
| **Import** | `ux_channel` |
| **CLI** | **`uxchannel`** |

Companion document stack: [STACK.md](../start/STACK.md) · checklist: [PRODUCTION_CHECKLIST.md](PRODUCTION_CHECKLIST.md)

## Checklist

- [ ] Secret ≥ 32 random chars via `UX_CHANNEL_SECRET`
- [ ] `ChannelConfig.production(secret=…)` or `ChannelConfig.from_env()`
- [ ] `require_cap=True`, `require_channel_header=True` (production defaults)
- [ ] HTTPS at the edge
- [ ] Escape all user strings in region HTML
- [ ] Multi-worker: Redis (`REDIS_URL` / `with_redis`) — never memory stores across workers
- [ ] More than one app on a Redis server: each has its own `redis_prefix`; another database number does not separate pushes ([why](../state/STATE.md#which-store-holds-it))
- [ ] `allowed_origins` if browser Origin ≠ Host
- [ ] Never `trusted_proxy=True` without edge XFF rewrite
- [ ] Probes: `GET /ux-channel/health`, `GET /ux-channel/ready`
- [ ] Trace off or token-gated; `observe=otel` only with exporter owned by the app
- [ ] Full security notes: [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md)

## Bootstrap

```python
import os
from fastapi import FastAPI
from ux_channel import Channel, ChannelConfig

app = FastAPI()
ch = Channel(
    app,
    config=ChannelConfig.production(secret=os.environ["UX_CHANNEL_SECRET"]),
)
```

Both examples need `REDIS_URL` in the environment: production refuses to start unless its
workers share the used once-Caps and idempotency keys.

Or from the environment, with `UX_CHANNEL_ENV=production` and `UX_CHANNEL_SECRET` set:

```python
ch = Channel(app)  # UX_CHANNEL_*
```

If `UX_CHANNEL_ENV` is missing, that is a development Channel, and the log says so. `Channel(app,
config=ChannelConfig.from_env())` is production then, and does not start without a secret.

## Start uvicorn with `--reset-contextvars`

Without it, an HTTP request can start with the `ContextVar` values of the
request before it on the same connection, which can be another visitor's: when
it is pipelined, or when the one before it had a body over 64 KB. The flag
gives each HTTP request a fresh context. It needs uvicorn 0.45 or newer.

- A `ContextVar` your app sets while it is imported is not visible in HTTP
  requests. Give it a `default=`, or use lifespan state (`request.state`).
- `decimal.getcontext()` is such a `ContextVar`: a rounding mode or precision
  set on it at import is lost in every HTTP request, without an error, and
  prices can change (2.125 becomes 2.12 instead of 2.13). Set it on
  `decimal.DefaultContext` instead, at import, before any thread starts.
- uvicorn does not apply the flag to a WebSocket. Set your own `ContextVar`s
  for each connection.
- gunicorn has no such option. Use a subclass of its uvicorn worker with
  `CONFIG_KWARGS = {**UvicornWorker.CONFIG_KWARGS, "reset_contextvars": True}`
  (not tested). Take `UvicornWorker` from the `uvicorn-worker` package:
  `uvicorn.workers` is deprecated.

## Environment variables

`Channel(app)` without `config=` and `from_env()` start from the defaults of `ChannelConfig.production()` or `ChannelConfig.development()`
and change only what a variable sets; an empty one counts as not set. Switches take `1`/`true`/`yes`/`on` or
`0`/`false`/`no`/`off`. A value it cannot read stops the start and names the variable.

| Variable | Meaning |
|----------|---------|
| `UX_CHANNEL_SECRET` | **Required** HMAC secret (≥32) |
| `REDIS_URL` | **Required** unless you pass shared stores or set `allow_memory_stores=True` (one worker) |
| `UX_CHANNEL_ENV` | `production` / `development`. Counts wherever the code names no environment. Not set: `from_env()` takes `production`, `Channel(app)` without `config=` takes `development` and logs a warning. Development is open, also with a secret: no `X-Channel` header needed, no limit per address. Not for a server that strangers can reach |
| `UX_CHANNEL_STATE_FILE` | A file for `ch.state` instead of `REDIS_URL`, both together raise: the processes of one machine share it. See [STATE.md](../state/STATE.md#which-store-holds-it) |
| `UX_CHANNEL_PATH` | Control-plane mount (default **`/ux-channel`**; not `/_uid`) |
| `UX_CHANNEL_MAX_REQUEST_BYTES` | Largest body of any POST route, forms and MCP calls included (default 256000); of `/upload` it limits the Intent, not the files. Counted while it arrives; more is a 413. It does not cover a form or stream that your own middleware or dependency reads first, nor how long a slow body may take: limit those in your proxy |
| `UX_CHANNEL_MAX_UPLOADS`, `UX_CHANNEL_MAX_UPLOADS_PER_VISITOR`, `UX_CHANNEL_UPLOAD_MIN_BYTES_PER_S` | Uploads at once per worker (default 8) and of one visitor (2), and the lowest speed (32000). Leave room for them in the temporary folder. See [Files](../asgi/FASTAPI.md#files) |
| `UX_CHANNEL_ACTION_TIMEOUT_S` | Seconds until an async action is stopped. A sync one runs to its end |
| `UX_CHANNEL_MAX_IN_FLIGHT` | Actions at once per worker, off by default. Set it: it bounds how many wait for a slow Redis ([why](REDIS_RESILIENCE.md#what-waits-meanwhile)) |
| `UX_CHANNEL_RATE_LIMIT_PER_MINUTE`, `UX_CHANNEL_RATE_LIMIT_BURST` | Calls of one visitor to one action (default 300, 60; 0 per minute = off). See [FASTAPI.md](../asgi/FASTAPI.md) |
| `UX_CHANNEL_ADDRESS_LIMIT_PER_MINUTE`, `UX_CHANNEL_ADDRESS_LIMIT_BURST` | Calls of one address to all actions, per worker (default 3000, 600; 0 per minute = off) |
| `UX_CHANNEL_MAX_CAP_AGE` | Life of a Cap in seconds (default 900 in production, 3600 in development) |
| `UX_CHANNEL_ALLOWED_ORIGINS` | Comma-separated origins. Absolute redirects stay on their hosts |
| `UX_CHANNEL_NAVIGATE_ALLOWED_HOSTS` | Other hosts for absolute redirects, instead of those of the origins |
| `UX_CHANNEL_HEALTH_LIST_ACTIONS` | List action names on /health (avoid public prod) |
| `UX_CHANNEL_PUSH_TOKEN` | Shared SSE secret |
| `UX_CHANNEL_PUSH_REQUIRE_AUTH` | Fail-closed SSE (default on in production) |
| `UX_CHANNEL_OBSERVE` | `off` \| `otel`; `dev` only in development. `otel` turns tracing on, in production without payloads |
| `UX_CHANNEL_TRACE`, `UX_CHANNEL_TRACE_HTTP` | Tracing and its `/trace` routes (default off in production, on in development) |
| `UX_CHANNEL_MIN_CLIENT_VERSION` | Optional client gate |

## Scaling

| Concern | Single worker | Multi worker |
|---------|---------------|--------------|
| Caps | Stateless HMAC | Same secret on all pods |
| Once / idempotency / rate | Memory OK for dev | **Redis** |
| Draft / state | Memory | Redis / DB |
| Static JS | `/ux-channel/static` | CDN optional; **one package copy** |

## Client body

```html
<body data-channel-endpoint="/ux-channel/action">
```

Prefer `ch.body_attrs()` / `ch.runtime().scripts`.

## With ux-dom

```python
from ux_dom import Document
from ux_dom.runtime import XElement, Htmx, Csp, Channel as ChannelScripts

document = Document(...).use(XElement(), Htmx(), Csp.auto(), ChannelScripts.optional())
# ChannelScripts is UxChannelRuntime — tags only; Channel(app) still owns /ux-channel
```

See [STACK.md](../start/STACK.md). CSRF: host meta optional; **`X-Channel: 1` always**.

## Ops probes

| Path | Role |
|------|------|
| `GET /ux-channel/health` | Liveness |
| `GET /ux-channel/ready` | Ready or not, by status code |
| `ch.doctor()` | Go/no-go for this Channel's config and stores: [the rows](../security/SECURITY_AUDIT.md#the-doctor-checks) |
| `uxchannel doctor` | The same for a sample Channel, not your app |
| `uxchannel dashboard` | Operator model (observe-only) |
