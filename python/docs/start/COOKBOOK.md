<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Cookbook — uxchannel 0.1

## Counter

`ch.shared` holds one value for every visitor: they all count together.

```python
@ch.region
def counter(ctx):
    n = ch.shared.get("n", 0)
    return f'<span data-channel-id="counter">{n}</span>'

@ch.on(refresh=[counter])
def inc():
    ch.shared.change("n", lambda n: (n or 0) + 1, default=0)
    return ch.done()
```

## Flash message region

`st.session` holds one value per visitor. Mint the Cap with `sub=`, see
[STATE.md](../state/STATE.md).

```python
from ux_channel import state
from ux_channel.render import esc

st = state(ch)
message = st.session("flash", "")

@ch.region
def flash(ctx):
    return f'<div data-channel-id="flash">{esc(message())}</div>'

@ch.on(refresh=[flash])
def save():
    message.set("Saved")  # stays until the next set or message.reset()
    return ch.done()
```

## Form with trust + validation

```python
@ch.on(name="Profile.save")
def save(email: str = ""):
    if "@" not in email:
        return ch.fail.valid({"email": ["Required"]}, message="Invalid")
    return ch.done(notice="Saved", refresh=["profile.card"])
```

Wire: `ch.control(save)` without trust for free-typed fields; use `trust_user_id=…` for sealed identity.

## Multi-region refresh

```python
@ch.on(refresh=["kpi.row", "chart.main", "flash.bar"])
def apply_filters(period: str = "7d"):
    st.session("period", "7d").set(period)  # each visitor has a filter
    return ch.done(notice=f"Period {period}")
```

## Call action from TestClient

```python
cap = ch.mint("inc", {})
r = client.post(
    "/ux-channel/action",
    json={"action": "inc", "args": {}, "cap": cap},
    headers={"X-Channel": "1"},
)
```

## Live board (SSE)

```python
ch.live.publish("sarrafa.board", "board.ticker", "board.rates")
# HTML: attr_string(ch.body_attrs(push_topic="sarrafa.board"))
```

See [SSE.md](../asgi/SSE.md).

