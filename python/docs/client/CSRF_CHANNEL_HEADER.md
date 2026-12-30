<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# CSRF: channel vs host

## Channel CSRF (stable)

| | |
|--|--|
| Header | `X-Channel: 1` |
| Checked by | `security.channel_header_ok` when `require_channel_header=True` |
| Purpose | Cross-site classic form posts cannot set custom headers; our Intent client can |
| Not | Login, capability, or a token painted on ux-dom buttons |

```text
Intent POST → must include X-Channel: 1  (JSON)
Forms (urlencoded / multipart) → X-Channel: 1, or an Origin that is there and allowed
```

ux-dom / `ch.control(...).as_ux_dom()` only paints **action + cap + args**.  
No CSRF field on the button.

`/action`, `/batch`, `/upload` and `/hello` ask for the header and an allowed Origin, `/upload` also with
`require_channel_header=False`. The other POST routes ask
for a token or a room ticket. Where the config requires none, they refuse an Origin that is not
allowed. They do not ask for the header, because clients outside a browser, such as OBS, use them too.
Only `/action` takes forms, and only from a page of your own origin (see below). With
`require_channel_header=False` it checks only the Origin rule of the config, for forms as for JSON.

## The same check on your own routes

`ch.csrf_guard` refuses a request with 403 if its Origin is not allowed or `X-Channel: 1` is missing.
A plain HTML form cannot send the header; it passes if it comes from a page of your own origin.
A route without it has no such check.

```python
from fastapi import APIRouter, Depends

@app.post("/save", dependencies=[Depends(ch.csrf_guard)])
def save(): ...

api = APIRouter(dependencies=[Depends(ch.csrf_guard)])  # every route of the router

async def save(request):      # Starlette: the first line of the route, without await
    ch.csrf_guard(request)
```

The page sends the header itself:

```js
fetch("/save", {method: "POST", headers: {"X-Channel": "1", "Content-Type": "application/json"}, body: JSON.stringify(data)});
```

- It stops other sites from posting in a visitor's name. It is **no login and no permission check**:
  `curl` can send the header. Check who the visitor is as well.
- It asks also with `require_channel_header=False`.
- A form (`application/x-www-form-urlencoded`, `multipart/form-data`) without the header needs an
  `Origin` that is one of `allowed_origins`. With an empty list it needs the same host, also with
  `enforce_same_origin=False`, and where the browser sends `Sec-Fetch-Site` (https and localhost), the
  same port and scheme too. `allowed_origins` has no wildcard. No Origin, or `null`, is refused.
- On plain http, apart from localhost, a page on another port of the same host can post a form too.
  Set `allowed_origins` to close that.
- Do not send `Referrer-Policy: no-referrer` on a page with a form: the browser then sends
  `Origin: null`. The browser's default, `same-origin` and `strict-origin-when-cross-origin` work.
- It asks on every method. A page that visitors open with a link does not send the header, so keep such
  a GET route out of a guarded router.
- A WebSocket route in a guarded FastAPI router is always refused: keep it in a router of its own.
- The Origin rule is that of the Channel's config: `allowed_origins`, else the same host
  (`enforce_same_origin`).

## Host CSRF (optional, any name)

Framework middleware may want *its* token under *its* header.  
uxchannel **does not validate** that. The client may **forward** it.

```js
// Preferred: tell the client exactly what your stack expects
window.__UX_CHANNEL_CSRF__ = {
  token: "…",
  headers: ["X-My-Middleware-CSRF"]
};
```

Or paint any meta/input whose name looks like csrf/xsrf; the client discovers it heuristically. Then it always sets `X-Channel: 1` **last**.

```python
from ux_channel.security.host_csrf import intent_headers, host_csrf_meta

intent_headers(host_token=tok, forward_as=("X-My-Middleware-CSRF",))
host_csrf_meta(tok, name="whatever-document-expects")
```

## Defaults

| Profile | `require_channel_header` |
|---------|--------------------------|
| production | `True` |
| development() | often `False` (curl demos) |

## Tests

* `tests/client/test_csrf_channel_header_chaos.py` — gate under load  
* `tests/security/test_csrf_guard.py` — `ch.csrf_guard` on FastAPI and Starlette  
* `tests/client/test_host_csrf_agnostic.py` — any host header name  
* `tests/client/test_ux_dom_csrf_coexistence.py` — paint vs wire  

See [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md) · [PRODUCTION_CHECKLIST.md](../production/PRODUCTION_CHECKLIST.md)
