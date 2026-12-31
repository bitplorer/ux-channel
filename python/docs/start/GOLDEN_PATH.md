<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

**First-time users:** [START_HERE.md](../../../START_HERE.md) (mental model, caps, mistakes, checklist).

> **Media-first (application):** prefer ``ch.media.plugin(room, sub=…)`` (``mode='mesh'|'sfu'|'auto'``). ``ch.webrtc`` remains the mesh power plane.

# Golden path — uxchannel 0.1

**Learn only this.** Everything else is power tools or layers.

```python
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from ux_channel import Channel
from ux_channel.render.kit import demo_scripts

app = FastAPI()
ch = Channel(app, secret="dev-secret-key-32chars-minimum!!!!")

@ch.region
def badge(ctx):
    n = ch.shared.get("n", 0) or 0  # one value for every visitor; ch.session has one per visitor
    return f'<span>Cart ({n})</span>'

@ch.on(refresh=[badge])
def add(product_id: str = "sku"):
    ch.shared.incr("n")

@app.get("/", response_class=HTMLResponse)
def index():
    # Production: ux-dom component + **ch.control(...)
    return f"""<!doctype html>
<html>
<head>{demo_scripts(ch)}</head>
<body {ch.body_attrs()}>
  {ch.html(badge)}
  <button type="button" {ch.control(add, trust_product_id="sku")}>Add</button>
</body>
</html>"""
```

## Optional P2P (still application shaped)

```python
ticket = ch.webrtc.sign_ticket("lobby", sub=user_id)
# in page:
#   {demo_scripts(ch)}  # includes ux-webrtc.js when enabled
#   <body {ch.body_attrs(webrtc="lobby")}>
# client: UxWebRTC.join({ room: "lobby", rtcPath: ch.webrtc.path, ticket })
```

## What not to do on day 1

* Import `ActionRegistry` / `mount_channel` by hand  
* Learn SFU/WHIP/scaffold APIs  
* Build UI with `ch.button` in a real product (use ux-dom)  
* Put WebRTC helpers on `from ux_channel import …`  

```python
print(Channel.describe())
```

Next: [API_SURFACE.md](API_SURFACE.md) · [WEBRTC.md](../webrtc/WEBRTC.md) · [SCAFFOLD.md](../dx/SCAFFOLD.md)
