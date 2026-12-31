<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

**First-time users:** [START_HERE.md](../../../START_HERE.md) (mental model, caps, mistakes, checklist).

# How to use ux-channel 0.1.2

### Brand lines

| Layer | Name |
|-------|------|
| **PyPI / pip** | `ux-channel` |
| **Import** | `ux_channel` |
| **CLI** | **`uxchannel`** |


## 1. Install

Install from GitHub: the packages are not on PyPI yet.

```bash
pip install "ux-channel[fastapi] @ git+https://github.com/bitplorer/ux-channel.git#subdirectory=python"
# optional: redis, pydantic
pip install "ux-channel[fastapi,redis] @ git+https://github.com/bitplorer/ux-channel.git#subdirectory=python"
```

Python **3.14+**.

```bash
uxchannel info
uxchannel doctor
uxchannel profile
uxchannel dashboard

Error patterns: [ERROR_HANDLING.md](./ERROR_HANDLING.md)
```

## 2. Boot on FastAPI

```python
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from ux_channel import Channel, ChannelConfig, Region

app = FastAPI()
ch = Channel(
    app,
    config=ChannelConfig.development(
        secret="dev-secret-key-32chars-minimum!!!!",
        allow_memory_stores=True,
    ),
)
```

Production:

```python
import os
ch = Channel(
    app,
    config=ChannelConfig.production(secret=os.environ["UX_CHANNEL_SECRET"]),
)
```

Details: [FASTAPI.md](../asgi/FASTAPI.md).

## 3. Regions (SSR slots)

```python
@ch.region
def cart_badge(ctx):
    n = ch.shared.get("n", 0)
    return f'<span data-channel-id="cart_badge">Cart ({n})</span>'

# paint
ch.html(cart_badge)           # wrapped fragment
ch.html("cart_badge")         # by uid string
```

A region may return a ux-dom element, and `ch.patch(uid, element)` takes one. It is sent as its HTML, with the text
in it escaped. In a string of your own, write `{element}` or `str(element)`.

### Class regions

```python
class CartBadge(Region):
    def render(self, ctx):
        n = self.ch.shared.get("n", 0)
        return f'<span data-channel-id="{self.uid}">Cart ({n})</span>'

    @Region.action  # wire name defaults to "{uid}.{method}"
    def add(self, product_id: str = "sku"):
        with self.ch.shared.edit("n", default=0) as slot:
            slot.value += 1

badge = ch.use(CartBadge)  # mounts region + actions
```

## 4. Actions

```python
@ch.on(refresh=[cart_badge])
def add(product_id: str = "sku"):
    ch.shared.change("n", lambda n: (n or 0) + 1, default=0)
    return ch.done(notice=f"Added {product_id}")

@ch.on(name="Orders.place", auth=True, once=True)
async def place(order_id: str):
    # await db...
    return ch.done(notice="Placed", refresh=["orders.list"])
```

| Return | Meaning |
|--------|---------|
| `ch.done(...)` | Success + optional notice + refresh |
| `ch.fail.valid(...)` | Field errors + optional morph |
| `ch.fail.auth()` | Unauthorized |
| `None` (with decorator toast/refresh) | Same as `ch.done` defaults |
| `Result` / op list | Low-level encode path |

Async `async def` actions are supported and **do run** (registration preserves async).

`once=True`: a Cap of this action works one time, for example to place an order. If the action refuses the
values (`ch.fail.valid(...)` or `ActionError("validation", ...)`), the answer brings a new Cap for the same
control, so the visitor can correct the field and send again. No other failure does.

- **Refuse before you change anything.** An action that charges a card and then refuses the values is run again,
  and charges a second time.
- **Check in the action what may have changed**, such as an item that is sold out by now. The button only shows how
  things were when the page was painted.
- The new Cap ends when the old one would have, however often the values are refused.

## 5. Controls (wire the DOM)

```python
# signed trust args (server-sealed)
attrs = ch.control(add, trust_product_id="sku").as_dict()
# → data-channel-action, data-channel-args, data-channel-cap

# ux-dom
button("Add", type="button", **ch.control(add, trust_product_id="sku").as_ux_dom())
```

Client JS posts Intent to `/ux-channel/action` with the cap. Tampered sealed args → `unauthorized`.

## 6. Shared state (atomic RMW)

`ch.shared` holds **one value for every visitor**. What one visitor typed or chose goes
into `st.session`, see [STATE.md](../state/STATE.md).

`get` + `set` are each atomic; **the pair is not**.

```python
# preferred
with ch.shared.edit("n", default=0) as slot:
    slot.value += 1

async with ch.shared.edit("n", default=0) as slot:  # inside async actions
    slot.value += 1

ch.shared.change("n", lambda n: (n or 0) + 1, default=0)
ch.shared.merge("board", title=title)
```

```python
from ux_channel import state

st = state(ch)
form = st.session("form", {})  # one per visitor: mint the Cap with sub=

@ch.on
def keep(email: str = ""):
    form.merge(email=email)
```

## 7. Page shell

```python
from ux_channel.render.kit import attr_string, demo_scripts

@app.get("/", response_class=HTMLResponse)
def index():
    return f"""<!doctype html>
<html>
<head>{demo_scripts(ch)}</head>
<body {attr_string(ch.body_attrs())}>
  {ch.html(cart_badge)}
  <button type="button" {ch.control(add, trust_product_id="sku")}>Add</button>
</body>
</html>"""
```

## 8. Intent / Result (wire)

**Intent (client → server)**

```json
{
  "v": "1",
  "action": "add",
  "args": { "product_id": "sku" },
  "cap": "<hmac token>",
  "request_id": "req_…"
}
```

**Result (server → client)**

```json
{
  "v": "1",
  "ok": true,
  "ops": [
    { "op": "morph", "target": "[data-channel-id=\"cart_badge\"]", "html": "…" },
    { "op": "toast", "message": "Added sku", "level": "info" }
  ],
  "meta": { "action": "add", "duration_ms": 1.2, "runtime": "0.1.2" }
}
```

Dangerous navigate schemes (`javascript:`, `data:`, `//…`) are stripped server-side.

## 9. Security checklist

- Long secret (`UX_CHANNEL_SECRET`)
- Production: `ChannelConfig.production`
- Escape user content in region HTML
- Multi-worker: Redis for nonce / rate / state
- See [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md)

## 10. Hooks

```python
@ch.before
def rate(intent, args):
    ...
    return None  # or Result.fail(...)

@ch.after
def audit(intent, result):
    return result  # must return Result (None is ignored)
```

An after-hook may decorate a failed Result but cannot turn it into `ok=True`:
the registry keeps the failure and logs `after_hook_refusal_kept`. Only a
Result the handler produced is stored under an `idempotency_key`.

An after-hook that raises changes nothing: the error is logged as `after_hook_failed` with the name of the hook,
the later hooks run, and the caller gets the Result. The action has already run, and an error would make the
visitor do it again. So do not rely on an after-hook to keep something from the caller; decide that in the
action, or in a before-hook: when that raises, the action does not run.

While a call runs, a second one with its key is refused with `unavailable` and "in progress". When
that lasts, the action may have run: its worker died, its Result could not be stored, or an after-hook
refused it. The key is free again after an hour, and then the same key
runs the action again. An action that itself failed frees its key at once.

A retry with the same key gets the stored Result after it passes every check again (Cap, principal, policy,
before-hooks), also when its once-Cap is spent. The key counts per caller and action:

- The caller is the principal: its id and its `*_id` claims, such as `tenant_id`. Leave out a `*_id` claim that
  changes between requests, such as a token id, or a retry looks like a new caller and runs again.
- Put the tenant in a claim whose name ends in `_id`. Any other claim that differs, such as `tenant`, is refused
  with `conflict`; only `iat`, `exp`, `nbf` and `jti` may change between retries.
- Put only stable, plain claims in `claims`. A copied token holds values that change when it is refreshed, such as
  `at_hash`, `uti` or `aio`, and a retry after the refresh is then refused with `conflict`.
- Guests who share one principal id, such as `Principal(id="guest")`, are one caller: one guest can get another
  guest's Result, and his own action does not run. Return `None` for guests, or mark an id that you give to each
  one, such as from a visitor cookie: `Principal(id=..., guest=True)`. Without the mark each new id gets its own share
  of the store (below), and a visitor who asks for many ids can fill it for everybody.
- Leave `session_id` and other ids that are new at each sign-in out of `claims`: each sign-in would be a new caller
  with its own share.
- Without a principal the caller is whoever holds the same Cap. With `require_cap=False` and no principal
  nothing tells callers apart, and one page cached for many visitors gives them one Cap. Use a key there that is
  random for each visitor, not one rendered into the page.
- A visitor without a principal who gets a new Cap, for example by reloading the page, is a new caller: the same key
  runs the action again. A payment by such a visitor needs its own duplicate check.
- One caller may hold a tenth of the store: 5,000 keys within an hour by default. More keyed calls get
  `unavailable` and do not run. All guests, marked or without a principal, share half of the store, so one guest who
  uses it up blocks the keyed calls of the other guests for up to an hour. The default rate limit slows that down but
  does not prevent it: it allows 300 calls a minute for each action and address, so two actions reach 25,000 calls in an
  hour. A lower `address_limit_per_minute` (all actions of one address, 3,000 by default) or a larger `max_keys=` makes it
  harder. For a caller that needs more, such as a batch service, give the store `max_keys=` or `max_per_caller=`.
- The same key with other args, form, target, roles, scopes, Cap scopes or signed Cap `extra` is refused with
  `conflict`.

Async hooks work on sync dispatch when no event loop is running.

## 11. Testing

```python
from fastapi.testclient import TestClient
from ux_channel import Intent

client = TestClient(app)
cap = ch.mint("add", {"product_id": "sku"})
r = client.post(
    "/ux-channel/action",
    json={"action": "add", "args": {"product_id": "sku"}, "cap": cap},
    headers={"X-Channel": "1"},
)
assert r.json()["ok"]
```

## 12. Diagnostics

```python
ch.diagnose()
# path, action_endpoint, actions, regions, environment, ...
```

## Next

[EXAMPLES.md](../dx/EXAMPLES.md) · [REGIONS.md](../regions/REGIONS.md) · [API.md](API.md) · [PRODUCTION.md](../production/PRODUCTION.md)

## 13. Live SSE (no clicks)

Server publishes Results; browser EventSource applies them automatically.

```python
# body: attr_string(ch.body_attrs(push_topic="live.board"))
ch.live.publish("live.board", ticker_region)
```

Full guide: [SSE.md](../asgi/SSE.md) · demo: `examples/sse_live_ticker/`.

## I/O channel on mesh (not a driver)

Full constitution: [IO_CHANNEL.md](../workplace/IO_CHANNEL.md).

```python
from ux_channel.foundations.io_channel import IoGate, claim_from_ticket_claims, run_checked
from ux_channel.io_adapters import ScannerAdapter, LightsAdapter, LabDutAdapter
```

1. Build `IoRoomClaim` from a ticket (`claim_from_ticket_claims`).
2. `run_checked(gate, adapter, method, args, claim=…, quantity=…)` for commands.
3. Adapter events → `gate.check_event` → same `@ch.on` / `agents(ch).dispatch` as buttons.
4. Never put device drivers in core — implement `IoAdapter` in app code.

Demo: `examples/io_mesh_workplace/`.

## Workplace (policy-shaped room)

```python
from ux_channel.workplace import workplace

wp = workplace(ch, ticket={"room": "pos", "peer_id": "c1", "scopes": ["pos", "add"]})
wp.allow(scanner)
wp.dispatch("add_line", {"sku": "X"})
wp.run_io("pos.scanner", "read")
```

Full guide: [WORKPLACE.md](../workplace/WORKPLACE.md).

## Three surfaces (button · agent · adapter)

See [THREE_SURFACES.md](../workplace/THREE_SURFACES.md).

```python
from ux_channel.workplace import issue_mesh_membership, workplace_from_membership

# in each request, not once at start: the claim expires
mem = issue_mesh_membership(ch, "pos", sub="c1", scopes=["pos", "add", "scan"])
wp = workplace_from_membership(ch, mem).allow(scanner)
wp.control(add_line, trust_sku="X")
wp.dispatch("add_line", {"sku": "X"})
```

## Profile (first-class DX)

```bash
uxchannel profile
uxchannel profile --out ./reports/p95 --json-report
```

Writes `reports/p95/report.html`, `latency.json`, and `profile.speedscope.json`
(open in speedscope.app). App source is never modified.
