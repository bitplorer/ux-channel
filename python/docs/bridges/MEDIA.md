<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Media bridge (`ch.media`) — mesh + LiveKit SFU

**DX dream, no bloat:** one façade, battle-tested clients, host-owned UI.

```python
p = ch.media.plugin("lobby", sub=user_id)  # auto: sfu if configured else mesh
```

## Modes

| Mode | Transport | Client |
|------|-----------|--------|
| **mesh** | uxchannel `/rtc` | `ux-webrtc.js` |
| **sfu** | LiveKit (default adapter) | **`livekit-client`** (npm/CDN) |
| **auto** | sfu if `sfu_provider` set else mesh | — |

Every mode takes the same room names: letters, digits and `. _ -`, 1 to 64. Any other is a `ValueError`: use an id, not a display name.

## LiveKit production

```python
cfg = ChannelConfig.production(secret)
cfg = replace(cfg,
    sfu_provider="livekit",
    sfu_url=os.environ["LIVEKIT_URL"],
    sfu_api_key=os.environ["LIVEKIT_API_KEY"],
    sfu_api_secret=os.environ["LIVEKIT_API_SECRET"],
)
ch = Channel.boot(app, config=cfg)

p = ch.media.plugin(room_id, sub=user.id, mode="sfu")
# place p.scripts_html + join via UidMedia / livekit-client
```

Or bundle yourself:

```bash
npm i livekit-client
```

```js
import { Room } from "livekit-client";
const { url, token } = JSON.parse(document.getElementById("ux-media-client").textContent);
const room = new Room();
await room.connect(url, token);
```

`cdn=False` on `plugin()` skips jsDelivr tags.

The default client version loads with its hash, so the browser refuses any other content.
For another version give both: `livekit_client_version="2.x.y"` and
`livekit_client_integrity="sha256-..."`, which jsDelivr shows for each file. Without the hash
the script still loads, and nothing checks what it holds.

## Mesh (1:1 / tiny groups)

```python
p = ch.media.plugin("lobby", sub=user_id, mode="mesh")
# same bag as ch.webrtc.plugin + data-channel-media-mode=mesh
```

Need **TURN** for real NATs (`ch.webrtc.ice` / env secrets).

## Boundary

| Layer | Owner |
|-------|--------|
| Authz / caps / morph | uxchannel |
| Token + placement bag | `ch.media` |
| Media bytes | LiveKit SFU or browser mesh |
| UI chrome | host (ux_dom, etc.) |

## Application

`ch.media.plugin` · `session` · `mesh` · `sfu` · `mode` · `ice` · `diagnose`

See [STANDARDS.md](../production/STANDARDS.md) · [WEBRTC_DX.md](../webrtc/WEBRTC_DX.md).

## Security (`POST /ux-channel/sfu/token`)

Token mint is **gated** like mesh RTC:

* an Origin that is sent must be an allowed one
* room ticket when ``webrtc_require_ticket`` (or ``sfu_require_ticket``)
* rate limit (shared RTC limiter)
* the token joins as the ticket's ``sub``; without one, as ``guest.`` and a random part. ``identity``
  and ``name`` in the request are ignored: read ``identity`` in the answer
* the token may publish, media and data, only when the ticket was signed with ``publish=True``;
  ``canPublish`` in the answer says so. ``can_publish`` and ``can_subscribe`` in the request can only
  turn a right off
* the room is the ticket's room

Prefer **server-side** ``ch.media.plugin(..., mode="sfu")`` after your own auth;
HTTP mint is for thin clients that already hold a room ticket. ``plugin`` runs in your code, so it
grants what you pass (``can_publish=True`` by default); without ``sub`` it makes a guest.
