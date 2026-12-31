<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# FastAPI integration — uxchannel 0.1

## Install

```bash
pip install "ux-channel[fastapi] @ git+https://github.com/bitplorer/ux-channel.git#subdirectory=python"
# or editable: pip install -e ".[fastapi]"
```

## Bootstrap (recommended)

```python
from fastapi import FastAPI
from ux_channel import Channel, ChannelConfig

app = FastAPI()
ch = Channel(
    app,
    config=ChannelConfig.development(secret="…", allow_memory_stores=True),
)
```

`Channel` creates the registry and mounts the HTTP surface on your FastAPI or Starlette app.

In production leave `config=` out and set the variables, `UX_CHANNEL_ENV=production`,
`UX_CHANNEL_SECRET` and `REDIS_URL`:

```python
ch = Channel(app)
```

Without `config=`, each field of `ChannelConfig` that has a `UX_CHANNEL_*` variable is read from it. With
`config=` only the config counts, except that `REDIS_URL`, `UX_CHANNEL_REDIS_PREFIX` and `UX_CHANNEL_STATE_FILE` fill a field that is not set.
`secret=` replaces `UX_CHANNEL_SECRET`; next to `config=` it raises. Everything else is a field of the config,
such as `path`, `cek` or `require_cap`.

### Lower-level (same mount)

```python
from ux_channel import ActionRegistry
from ux_channel.host.config import ChannelConfig
from ux_channel.asgi.fastapi import mount_channel

cfg = ChannelConfig.development(secret="…")
reg = ActionRegistry.from_config(cfg)  # applies cek adapter when cfg.cek != "off"
mount_channel(app, reg)
```

A registry has one config. Without one of its own it takes the config of its
first `Channel` or mount, with every setting in it, unless it already answered a
call or signed a Cap. Another config later is a `ValueError` that names the
settings that differ. The same settings again are fine, and so is a mount without a
config: it has the rules of the registry.

`cfg.redis_url` or env `REDIS_URL` puts its stores on Redis, as `Channel(app)`
does (all but `ch.state`, which only a `Channel` has). Stores you pass are kept:

```python
from ux_channel.redis_extra import RedisIdempotencyStore, RedisNonceStore

reg = ActionRegistry.from_config(
    ChannelConfig.production(secret=os.environ["UX_CHANNEL_SECRET"]),
    nonce_store=RedisNonceStore(client),  # a Redis client of your own
    idempotency_store=RedisIdempotencyStore(client),
)
```

### Production needs shared stores

A used once-Cap and a used `idempotency_key` must be known to every worker and
after a restart. In production `Channel(app)`, `mount_channel` and
`ActionRegistry.from_config` raise `ValueError` when the nonce store or the
idempotency store is missing or lives in one process. The message names the
store. `allow_memory_stores=True` accepts that for a single worker. With a nonce store of
your own that keeps its keys in memory, an agent's confirmation is then one-time
per worker only.

## HTTP surface (default path `/ux-channel`)

| Method | Path | Purpose |
|--------|------|---------|
| **POST** | `/ux-channel/action` | Intent → Result (`application/ux-channel+json` or JSON) |
| **POST** | `/ux-channel/batch` | `{"intents": [...]}` → their Results |
| **POST** | `/ux-channel/upload` | An Intent with [files](#files) → Result |
| **GET** | `/ux-channel/health` | Liveness |
| **GET** | `/ux-channel/ready` | Ready or not; details [with the token](OBSERVABILITY.md#operator-routes) |
| **GET** | `/ux-channel/version` | Library / protocol info ([token in production](OBSERVABILITY.md#operator-routes)) |
| **GET** | `/ux-channel/static/*` | Client JS (`ux-channel.js`, bridge, inspector) |
| **GET** | `/ux-channel/catalog` | Action catalog: only in development, or with `health_list_actions=True` |
| **GET** | `/ux-channel/metrics` | Prometheus, if configured ([token in production](OBSERVABILITY.md#operator-routes)) |
| **GET** | `/ux-channel/push/{topic}` | SSE push |
| **GET/POST** | `/ux-channel/trace*` | Inspector (token in production) |

Every POST route takes a JSON object, with a JSON `Content-Type` (`application/json`,
`application/ux-channel+json`, `application/uid+json`, `text/json`, `text/plain`). `/action`
also takes forms (`application/x-www-form-urlencoded`, `multipart/form-data`); `/upload` takes
only `application/ux-channel+upload`; `/whip` and `/whep` take SDP. A missing or other type is a 400; the MCP routes also
take a POST without a body. CXB is a library codec, not an HTTP format,
whatever the type says.

A body that cannot be read is a 400 too, and nothing runs: JSON that is cut off, not UTF-8, not
an object or nested more than 32 levels, `NaN`, a whole number over 64 bits, and a string with half
a surrogate pair. So is a field of the wrong type, also an empty one (`"args": []`). In a
batch, one entry that is not an Intent refuses the whole batch.

Change the prefix with the field `path` of the config or with `UX_CHANNEL_PATH`.

Behind a reverse proxy that **overwrites** `X-Forwarded-For`, pass
`Channel(app, config=cfg, trusted_proxy=True)`. Without it all visitors who are not
signed in have the address of the proxy and share one limit. A proxy that only appends to the
header is not enough: the first address counts, and the client can write that one. It
would then get a new rate limit with every request. The option covers every limit that
counts by address: `POST /action` and `/batch`, `/ws` and the WebRTC routes.

Two limits hold for calls. `0` per minute turns one off.

| `ChannelConfig` | Counts | Default |
|---|---|---|
| `rate_limit_per_minute`, `rate_limit_burst` | the calls of one visitor to one action, on every route (`/action`, `/batch`, `/ws`, MCP); with Redis across all workers | 300, 60 |
| `address_limit_per_minute`, `address_limit_burst` | the calls of one address to all actions, on `/action` and `/batch`; per worker process, so four workers allow up to four times as much | 3000, 600 |

`ChannelConfig.development` sets the first one far higher and turns the second one off.

A visitor is the principal, or the client address when nobody is signed in. An IPv6 address
counts as its `/64` network. If your `auth_resolver` gives guests an id, such as one from a
cookie, mark it: `Principal(id=..., guest=True)`. A guest counts by address, because a client
that drops its cookie gets a new id each time.

A route of your own that dispatches must pass `request=` (the ASGI request), `client=` (an
address, which you need behind a proxy) or `principal=`. `None` is fine: clients that nobody
knows share one budget. A dispatch that is given none of the three is a call of the app itself,
such as a job, or an action or a hook that runs another action, and has no limit.

A text field that sends while its visitor types (`data-channel-on="input"`) waits 300 ms after
each key, so it makes at most 200 calls a minute. With 180 ms, typing made 137 to 157 in a
measurement. Raise the limit if your fields use a shorter `delay:`. The limit per address is an estimate, not a
measurement: a whole office or mobile network can be one address.

No setting limits an action over all visitors, because one of them could then use it up for
the others. To protect a slow action, use `max_in_flight`, or a `@ch.before` hook that counts
`intent.action` with a `MemoryRateLimiter`.

In a batch each entry counts, and so does each automatic retry of one: it is as much work as
an `/action`. For the address, a batch that does not fit now is a 429 and runs nothing; one
with more entries than `address_limit_burst` can never fit and is a 413, as is any batch with
more than 16. With `stop_on_error` the entries that no longer run count for the address too.
When its budget runs out during the retries, the entry keeps its last error. An address with nothing left is
refused before the body is read, so `Retry-After` is then the wait for one call; the next
answer gives the one for the whole batch. The limit per visitor refuses single entries.

`static_path=` goes to the FastAPI mount the same way.

`Channel` and `mount_channel` drop no argument. One that
contradicts `config=` raises `ValueError`; one that cannot be used raises `TypeError`.
`environment` is `development` or `production`; any other name raises, also in
`UX_CHANNEL_ENV`. What `config=` says wins. Without it
`UX_CHANNEL_ENV` decides, and without that they start as `development` and log a warning that says so.
A start that fails adds no routes to the app. One app can have more than one Channel, each with its own
`path`; a second one at the same path raises `ValueError`.

**Action URL is always** `{path}/action` — e.g. `/ux-channel/action`, not bare `/ux-channel`.

## HTML shell

```python
from ux_channel.render.kit import demo_scripts

@app.get("/", response_class=HTMLResponse)
def index():
    return f"""<!doctype html>
<html>
<head>
  {demo_scripts(ch)}
</head>
<body {ch.body_attrs()}>
  {ch.html(my_region)}
  <button {ch.control(my_action)}>Go</button>
</body>
</html>"""
```

Write more attributes next to `{ch.body_attrs()}`. `ch.body_attrs() | {"class": "shop"}` is a plain dict, and an f-string
prints it as one.

`ch.body_attrs()` sets at least:

- `data-channel-endpoint="/ux-channel/action"`
- dev flags when in development (`data-channel-dev`, inspector)

## Forms without JavaScript

`ux-channel.js` posts a form as JSON. For browsers without JavaScript, give the same form an
`action` and hidden fields. `_ux_cap` holds the Cap and `_ux_args` the signed values, as JSON:

```python
add = ch.control("Cart.add", trust={"sku": sku})
f"""<form method="post" action="/ux-channel/action" {add.attr_string}>
  <input type="hidden" name="_ux_action" value="{add.action}">
  <input type="hidden" name="_ux_cap" value="{add.cap}">
  <input type="hidden" name="_ux_args" value="{attr_escape(json.dumps({"sku": sku}))}">
  <input name="note"> <button>Add</button>
</form>"""
```

(`attr_escape` is in `ux_channel.render.html`.)

- **A Cap is not a permission check.** It says that your page offered this button to this visitor.
  The action still checks role and ownership itself: both can change while the page is open.
- **Signed values** cannot be changed, and win over a typed field of the same name. The visitor can
  read them, so put no secret in there. A form without signed values needs no `_ux_args`. A form
  that has one of these hidden fields twice is refused.

- **Fields** reach the handler as keyword arguments, as they do from `ux-channel.js`. A name that
  occurs more than once arrives as a list. A form has at most 1000 fields. Names that start with
  `_` are left out; `ux-channel.js` leaves out only `_ux_...`, so with `**fields` a handler
  sees the others.
- **Success is a redirect (303)** back to the page with the form, or to where the Result navigates
  (another site must be in `navigate_allowed_hosts`).
  The page is painted fresh, so patches are no loss, but **a toast is not shown**: put what the
  visitor must know on the page. The page is the `Referer`, if it is on the same host, else `/`.
- **A refusal is a 422 with the page painted again**, so the typed text is not lost. Your app paints
  it, see below. Without that, the visitor gets the error and a link back. A refusal that navigates
  ("log in first") redirects like a success; the typed text is lost then.
- **A post that no action sees** (a foreign origin, too large, too many requests) gets the short page
  too, with its own status: 403, 413, 429.
- **A button that must not run twice** (place an order) gets a Cap for one use:
  `ch.control("Order.place", once=True)`. A second click gets the answer of the first one, and
  "still working" while that one runs. If other text was typed, the answer says that the first one
  went through. A click after a failure is refused, with a fresh page to try again. Workers must
  share the idempotency store, as they do with Redis: without that, a second click that reaches
  another worker is told that the Cap was used.
- **Files** need `enctype="multipart/form-data"`, and an action that [takes files](#files). The whole
  form has to fit `max_request_bytes` (256 KB by default); more is a 413. `ux-channel.js` does not
  send files yet, so leave `{save.attr_string}` out of a form that has one.
- **Origin** must be there and allowed, since a form cannot send the channel header. Browsers send
  it; a script that posts a form sends `X-Channel: 1` instead.
  On a page with `Referrer-Policy: no-referrer` the browser sends `Origin: null` with a form, as a
  sandboxed frame does, and the answer is a 403. Use `same-origin` or
  `strict-origin-when-cross-origin` on that page.

### Paint the page after a refusal

```python
@ch.form_page
async def paint(request, page, result, form):
    html = render(page, error=result.error, typed=form, cap_extra={"page": page})
    return HTMLResponse(html)
```

- `page` is the path and query of the page with the form. `result.error` has `code`, `message` and
  `fields` (messages per field). `form` has the typed values without files. **Leave password fields
  empty.** Escape everything else as usual.
- Give the new Caps `cap_extra={"page": page}`. The browser now stands on `/ux-channel/action`, so
  the next `Referer` no longer names the page; the signed Cap does.
- The status 200 becomes 422, or 429 with `Retry-After` after too many posts. A redirect or an error
  that you return goes out as it is (a 307 or 308 as 303, or the browser would post the form
  again there): check again whether the visitor may see the page. `Cache-Control: private, no-store` is set. Send that header with every
  page that has Caps: a shared cache would hand the Caps of one visitor to another.
- With `result.error.code == "unavailable"` the first click may still be running. Do not offer the
  form again then: its new Cap for one use would let the visitor order twice.
- If the function returns `None`, the visitor gets the short page. If it fails, the error is also logged.

The parser is `python-multipart`, part of the `asgi`, `fastapi` and `starlette` extras. Without it
the log says so at startup, and form posts get a 503.

## Files

An action takes files only if it says so. Without `uploads=` a file is refused, on every route.

```python
from ux_channel import Result, Uploads

@ch.on("Doc.add", uploads=Uploads("files", max_bytes=20_000_000, max_files=5, types=(".pdf", ".png")))
async def add(ctx, files, folder: str):
    for file in files:                      # Starlette's UploadFile
        await store(folder, new_id(), file) # a name of your own, never file.filename
    return Result.success()
```

- `files` is always a list, empty when there is no file. `max_bytes` is for each file and has to be
  written; `max_files` is 1 and `types` allows any ending unless you say otherwise.
- **The names, sizes and endings are checked before a file is read**, with the Cap, the roles and the
  limits. All files arrive, or the action does not run.
- **Copy what you keep.** The files are temporary and gone when the action has ended, also after an error.
- **`file.filename` is text to show**, escaped like any other. It has no folder, but never make a path of
  it. There is no `content_type`: like the ending, it would only be what the visitor says. A `.png` can
  hold HTML. When you serve such a file, send `Content-Disposition: attachment` and
  `X-Content-Type-Options: nosniff`, best from another host name.
- An agent, a batch and a WebSocket cannot send files. With `verify_form_in_cap=True` no action of the
  registry takes any: a Cap cannot cover a file.

There are two ways to send them. A plain form needs no JavaScript, but the whole form has to fit
`max_request_bytes` ([see above](#forms-without-javascript)). `POST /ux-channel/upload` has no such limit,
and only the limits of the action hold. `ux-channel.js` uses it for a control made with `ch.control`, and shows the
progress: [Files in a form](../client/JS_RUNTIME.md#files-in-a-form). A client of your own sends one body:

```js
const intent = new TextEncoder().encode(JSON.stringify({
  action, cap, args, form: {note: "hi"}, files: files.map((f) => ({name: f.name, size: f.size})),
}));
const length = new DataView(new ArrayBuffer(4));
length.setUint32(0, intent.length);
fetch("/ux-channel/upload", {
  method: "POST",
  headers: {"X-Channel": "1", "Content-Type": "application/ux-channel+upload"},
  body: new Blob([length, intent, ...files]),
});
```

What the route does, in this order: the Origin and `X-Channel` (always asked for, also with
`require_channel_header=False`), the limit per address, the Intent (at most `max_request_bytes`), its Cap,
the roles, the rules for the files, a place, the limit per visitor and the before-hooks. Then it reads the files.

| `ChannelConfig` | Limits | Default |
|---|---|---|
| `max_uploads` | uploads at once, per worker process | 8 |
| `max_uploads_per_visitor` | those of one visitor: the principal, or the address when nobody is signed in. An office behind one address shares them | 2 |
| `upload_min_bytes_per_s` | the lowest speed. An upload may last 30 seconds plus its size divided by this, and 30 seconds without a byte end it | 32000 |

The time starts with the files. How long the Intent in front of them may take is up to your proxy, as on every
route; an upload has no place yet then.

The places protect the disk, not the uploads of others: a few addresses can keep all of them busy. If people who
are not signed in can upload, limit the connections in the proxy too.

An upload keeps its place until its files are closed, so the disk holds at most `max_uploads` ×
`max_files` × `max_bytes` for each worker process. Files over 1 MB are in the temporary folder of the system. The slot of
`max_in_flight` is asked for only when all bytes are there; if none is free, the visitor has to send again.

**What changes while the bytes come:**

- `auth_resolver` is asked again right before the action, and the roles are checked again. If the person
  signed out, is somebody else or lost the role, nothing runs. This sees only what the resolver can see: a
  session in a store, yes; a signed cookie that has everything in it still says the same.
- The before-hooks have run before the files and do not run again.
- The Cap counts when the upload starts and may end meanwhile. One for one use is used up at the end, so it
  must still be valid then. After a refusal it can be used again.

**A proxy in front** has a limit of its own for a body: `client_max_body_size` in nginx is 1 MB. nginx also
takes the whole body before it asks your app (`proxy_request_buffering`). Then the checks above still
hold, but they do not save the transfer, and the lowest speed is not that of the visitor: limit the time in the proxy.
Your own middleware must not read the body either, or the whole file is in memory.

## Browser security

Production JSON POSTs require:

| Check | Config |
|-------|--------|
| Custom header `X-Channel: 1` on `/action` and `/batch` | `require_channel_header=True` (prod default) |
| Origin allowlist / same-origin | `allowed_origins` / `enforce_same_origin` |
| Capability token on mutating actions | `require_cap=True` |

The shipped client (`ux-channel.js`) sends the channel header automatically.

## Routes of an add-on

A library that brings its own routes under the Channel's path adds them with `add_route`. The checks
run first, and the route is called only if they pass. The same call works on Starlette.

```python
from ux_channel.asgi import add_route

async def has_ticket(request):              # None lets it in; it cannot read the body
    if not ticket_ok(request.headers.get("x-my-ticket")):
        return JSONResponse({"error": "no ticket"}, status_code=403)

async def join(request, body, address):     # body: the JSON object
    return JSONResponse({"room": body.get("room")})

add_route(app, ch.registry, "/join", join, per_minute=60, access=has_ticket)
```

| Check | Turned off by |
|-------|---------------|
| The Origin, by the rule of the config | nothing |
| `X-Channel: 1`, as for `ch.csrf_guard`; not for a GET | `without={"header": "why"}` |
| `per_minute` calls of one address, per worker | `without={"limit": "why"}`, or the app's `address_limit_per_minute=0` |
| `access`: who may call it | `without={"access": "why"}` |
| The size of the body: `max_request_bytes`, or less with `max_bytes` | nothing |
| A JSON body | `without={"json": "why"}`; `body` is then bytes |

A route that names no limit or no `access`, and does not turn it off, is a `ValueError` at the start.
What is turned off is logged with its reason. A GET must not change anything: a link or an image on
another site can call it. Behind a proxy, the address is counted as `mount_channel` of the same app
was told with `trusted_proxy`.

`add_socket` does the same for a WebSocket, also on both hosts:

```python
from ux_channel.asgi import add_socket

async def my_ticket(request):               # returns the ticket, "" if none is needed
    ticket = request.query_params.get("ticket", "")
    if not ticket_ok(ticket):
        raise PermissionError("no ticket")  # the reason that the client gets
    return ticket

async def chat(socket, address):
    async for message in socket:            # each a JSON object
        await socket.send({"echo": message})

add_socket(app, ch.registry, "/chat", chat, per_minute=60, access=my_ticket)
```

| Check | Turned off by |
|-------|---------------|
| The Origin, by the rule of the config | nothing |
| `per_minute` new sockets of one address, per worker | `without={"limit": "why"}`, or the app's `address_limit_per_minute=0` |
| `access`: who may open it | `without={"access": "why"}` |
| Each message: `ws_messages_per_minute` per ticket, or per address without one | the config |
| Each message: `ws_max_message_bytes` and a JSON object | nothing |
| `ch.revoke_ticket` of the ticket that `access` returned closes the socket | nothing |

A refused socket and a revoked one close with 1008. A message over a limit or not JSON gets
`{"type": "error", "error": "why"}`, and the socket stays open. When `chat` returns, the socket closes.

For tickets of its own the add-on names a kind at the start, once in every process, also in one that
only revokes:

```python
seats = ch.registry.revocations.add_kind("my-addon-seat-v1", max_age=300)

ticket = seats.sign(user.id, room="lobby")  # "" for a ticket that is nobody's
claims = seats.read(ticket)                 # {"room": "lobby", "sub": ..., "jti": ...}
```

`read` raises `PermissionError` for a ticket that is too old, revoked, or not of this kind. `add_socket`
closes the socket with that reason. `ch.revoke_ticket` and `ch.revoke_subject` end these tickets, and
the sockets open with them, like the Channel's own. `jti` is different in each ticket: use it to count
per ticket. `read` waits for the store of the revokes, so call it with `off_loop`, see below.

If the add-on lets people into something outside the app, such as a call on another server, that
server has to be told of a revoke:

```python
def signed_out(claims):
    ...   # one ticket: all its claims, with "jti"; ch.revoke_subject: only {"sub": ...}

seats = ch.registry.revocations.add_kind("my-addon-seat-v1", max_age=300, on_revoke=signed_out)
```

- It runs once for each `ch.revoke_ticket` of such a ticket, also an expired one, and for each
  `ch.revoke_subject`, whether or not that person has a ticket of this kind.
- **Only in the process where the revoke is called.** So each process that may revoke has to add
  the kind with `on_revoke`; the other workers are not told, nor another Channel in this process.
- It runs in a thread, after the revoke is stored. The revoke does not wait for it, and neither do
  other add-ons. An error is logged and not tried again. Give your requests a time limit: four run
  at once, the next ones wait, and the process waits for them when it ends.
- If the store is down, it runs too, and `revoke_ticket` or `revoke_subject` raises. After a second
  try it has run twice.

A ticket that you sign in another way ends only with `ch.revoke_ticket`: the Channel cannot read
whose it is.

Three more helpers:

```python
from ux_channel.asgi import off_loop, trace_authorized
from ux_channel.security import rate_limiter

budget = rate_limiter(ch.registry, "calls", rate_per_minute=180, burst=40)   # after the mount

claims = await off_loop([ch.registry.revocations], seats.read, ticket, lane="connect")
if not await off_loop([budget], budget.allow, claims["jti"], lane="connect"):
    ...                                     # answer 429
```

| Name | What it does |
|------|--------------|
| `rate_limiter` | A budget per key, shared by all workers when the Channel has a Redis. Make it once, at the start: a new one per request limits nothing. `allow` raises when that Redis is down: refuse the call then |
| `off_loop(stores, fn, *args, lane="connect")` | Runs `fn(*args)` in a thread, so a slow store does not hold the worker. Without a thread only if each of `stores` is one of the Channel's own in memory |
| `trace_authorized(request, ch.config)` | True if the request may see an operator page such as `/metrics`: it has the `trace_token`; or none is set, the config says development, and the Origin fits |

## Auth with FastAPI

`/action` and `/batch` give their request to `ch.registry.auth_resolver`. When your own route
dispatches, name the caller: pass the request, or the principal if you know it.

```python
from ux_channel import Principal
from ux_channel.security import client_ip_from_scope

@app.post("/import")
async def import_file(request: Request):
    # trusted_proxy: the same value as for the mount. True only behind your own proxy.
    client = client_ip_from_scope(request.scope, trusted_proxy=True)
    result = await ch.registry.async_dispatch(intent, request=request, client=client)

# in tests / custom host:
result = ch.registry.dispatch(intent, principal=Principal.of("user-1", roles=["admin"]))
```

Both count for that one dispatch only. Without them the action has no caller, unless
another action dispatched it: then it runs for the caller of that one.

```python
@ch.on(name="Admin.x", auth=True, roles=["admin"])
def admin_only():
    return ch.done()
```

`auth=True` reads the principal from the dispatch ContextVar (no need for a `principal` parameter on the handler).

## What an add-on opens

An add-on gives what it opens, such as a store with a thread or a connection, to the registry:

```python
rooms = ch.registry.keep("rooms", MyRooms(ch.registry.redis_url), shared=True)
```

`rooms.close()`, if there is one, runs in a thread when the app stops, after the Channel's own stores.
It runs again after each further start of the app. It has to end by itself:
there is no time limit, and the app stops only after it. One that raises is logged, and the others still
close. `shared` says if all workers see the same data. With `shared=False`, `ch.doctor()` names it in
its `one_process` row.

## Starlette

```python
from ux_channel.asgi.starlette import mount_channel_starlette
mount_channel_starlette(app, reg)
```

Same security knobs as FastAPI.

## See also

[HOW_TO.md](../start/HOW_TO.md) · [PRODUCTION.md](../production/PRODUCTION.md) · [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md)

## Live SSE push

```python
ch.body_attrs(push_topic="live.board")
# GET /ux-channel/push/live.board — EventSource auto-wired by ux-channel.js
```

See [SSE.md](SSE.md) and `examples/sse_live_ticker/`.

## WebSocket

| | |
|--|--|
| **WS** | `/ux-channel/ws` |
| Query | `token`, `ticket`, `topics` |
| Docs | [WEBSOCKET.md](WEBSOCKET.md) |
