<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# WebRTC security (ux-channel)

Practical checklist + answers to **DTLS certificate pinning**, **simulcast**, and
**API shape**.

## Best practices (mapped to this library)

| Practice | uxchannel |
|----------|-------------|
| Authenticate room join | `webrtc_require_ticket` + `ch.webrtc.sign_ticket(room, sub=…)` |
| CSRF / cross-site | an Origin that is sent must be allowed, on every room route: your own site, or `allowed_origins` |
| Rate-limit signaling | `webrtc_rate_per_minute` / `webrtc_rate_burst` → HTTP 429. One budget per ticket for all routes below, per Channel (with Redis, shared by its workers). Without required tickets, one per client address; behind a proxy, set `mount_channel(..., trusted_proxy=True)` or your server's own option (uvicorn `--proxy-headers`), or all clients share the proxy's. With `trusted_proxy=True` the proxy must **overwrite** `X-Forwarded-For`: the first address in it is believed, so a proxy that only appends lets every client pick its own |
| Cap room size / payload | `webrtc_max_peers`, 32 KiB signal cap |
| Room and peer ids | 1 to 64 letters, digits, `.` `_` `-`. Any other id is refused, not cleaned: `sign_ticket("team:42")` raises `ValueError`. Cleaning would let `org1:23` and `org12:3` share a room. Combining marks are refused too: accents written as a separate character, and the vowel signs of Hindi, Thai, Tamil or Bengali. Use an id, not a display name |
| No secrets in HTML | `ice.servers()` only in data-*; TURN only via `ice.live` / `ice.url` |
| HTTPS | required for `getUserMedia` / secure WebSocket |
| Multi-worker store | Redis RTC when `redis_url` set |
| Treat DC peers as hostile | validate JSON; size-limit; no secrets on data channel |
| IP privacy (optional) | client `iceTransportPolicy: "relay"` + your TURN |

```python
cfg = ChannelConfig.production(os.environ["UX_CHANNEL_SECRET"])
ch = Channel.boot(app, config=cfg)
ticket = ch.webrtc.sign_ticket("lobby", sub=user_id)
# body: ch.body_attrs(webrtc="lobby", webrtc_ticket=ticket)
```

`ch.webrtc.diagnose()` returns a **security posture** summary (no secrets).

### What each route checks

| Route | Origin | Ticket for the room, not revoked | Rate limit |
|-------|--------|----------------------------------|------------|
| `GET` / `POST /rtc` | yes | yes | yes |
| `WS /rtc/ws` | yes | yes | yes; messages on the open socket count against `ws_messages_per_minute`, one budget per ticket |
| `GET /rtc/ice` | yes | yes | yes |
| `POST /whip/{room}`, `POST /whep/{room}` (`whip_enabled`) | yes | yes; `/whip` also needs `publish=True` | yes |
| `POST /sfu/token` | yes | yes; media and data only with `publish=True` | yes |
| `GET /rtc/metrics` | without a `trace_token` | no, the [`trace_token`](../asgi/OBSERVABILITY.md#operator-routes): totals only, never a room name | no |

The ticket check runs only with `webrtc_require_ticket`, which `production()` turns on. The origin
check always runs: to let in a page of another site, name that site in `allowed_origins`. It may then also call the
actions: the list is one for all routes. A request without an `Origin`
header (a client outside a browser) passes the origin check and still needs its
ticket: `?ticket=`, `X-Channel-Rtc-Ticket`, or `Authorization: Bearer <ticket>`, which
is what WHIP clients such as OBS send.

Sign one ticket per page or tab, for example each time the page loads. The rate budget
belongs to the ticket. Tabs that share one also share its budget, and without the
WebSocket two or three of them use it up: `/rtc` answers 429, and the client does not send
a refused signal again, so a call may not connect.

The four `POST` routes read at most `max_request_bytes` (413 above that), and check a
ticket that is in the query or in `X-Channel-Rtc-Ticket` before they read the body.
`/whip` and `/whep` do the same for a bearer token. On `/rtc` and `/sfu/token` a ticket in
the body comes first, so your app's own `Authorization` header does not get in its way. A `/sfu/token` token
lives at most `webrtc_ticket_max_age` seconds, whatever `ttl_s` asks for.

### Who a ticket speaks for

A ticket admits its holder to the room, and speaks for one owner there: the ticket's
`sub`. With `webrtc_require_ticket` the server adds the owner's part to every peer id:

```text
the client asks for   p_k3x9
the server uses       p_k3x9.5f0c…   (24 characters, made from the secret, the room and sub)
```

A member can therefore not read, send or leave under another member's id. `to` may name
anyone in the room. Read your own id from the `peer` field of the poll or of the socket's
`hello`; `ux-webrtc.js` does, as `room.peer`.

- Use a `sub` that is unique per person. Everyone with the same `sub` is one owner:
  they can act for each other. So can the tabs of one user, which stay separate peers.
- A renewed ticket with the same `sub` keeps the id. A ticket without a `sub` owns itself,
  so its renewal is a new peer.
- The owner's part differs per room, so it does not show that two rooms have the same user.
- The part takes 25 of the 64 characters: a client may ask for an id of up to 39.
- **Without required tickets there is no owner.** The client picks its id, and anyone can
  use anyone's.

`POST /whip` publishes only with a ticket signed for it:

```python
ticket = ch.webrtc.sign_ticket("lobby", sub=user_id, publish=True)
```

A room has one publisher at a time. Another owner gets 409 until the publisher has been
silent for the peer TTL or its ticket is revoked, and `/whep` stops serving its offer at
the same moment. Any member may play. `/rtc` refuses peer ids that start with `whip-`.

Credentials for other servers name the same owner. `/sfu/token` and `/rtc/ice` take the user from the
ticket's `sub`, never from the request. A ticket without a `sub` is a guest, `guest.` and a part only
the server can make; `sign_ticket` refuses a `sub` that starts with `guest.`. An SFU token may send media
and data only for a ticket with `publish=True`.

**Revoking a ticket does not remove anyone who has already joined the SFU.** It stops new tokens; LiveKit
checks a token's expiry only when someone first connects. To put someone out, revoke the ticket and then
call `RemoveParticipant` of LiveKit's server API. A LiveKit server of your own still accepts the
person's last token until it expires. LiveKit renews the token of everyone connected for at least ten
minutes, so the person can come back for about that long.

Members still see everything signalled to them and the room's list of peers, so give
tickets only to people who may be in the room.

---

## DTLS certificate pinning

### Reality (browsers)

**Web apps cannot pin DTLS certificates for `RTCPeerConnection`.**

- There is **no** standard JS API to pin peer (or SFU) DTLS cert fingerprints for WebRTC media.
- Media/data are already encrypted with **DTLS-SRTP / DTLS-SCTP** between endpoints.
- Trust model is: **authenticated signaling** decides *who* you call; DTLS protects *the pipe*.

### What to do instead

| Goal | Approach |
|------|----------|
| Trust the **site** | HTTPS + HSTS; pin **signaling** TLS at the network edge if required (not WebRTC DTLS) |
| Trust the **room** | HMAC tickets (`sign_ticket`), origin checks, rate limits |
| Trust **media server** | SFU over HTTPS/WSS; server TLS certs managed ops-side; the SFU's own WHIP/WHEP auth |
| Hide IPs | `iceTransportPolicy: "relay"` + short-lived TURN credentials |
| Enterprise lock-down | MDM / browser policy — outside web app code |

### Client API

```js
UxWebRTC.securityNotes();
// { dtlsPinning: false, dtlsPinningReason: "…", recommendations: […] }
```

### Non-goal

Implementing fake “DTLS pinning” in JS would be **security theater**. We document the gap and harden the planes we control (signaling + ICE policy + tickets).

---

## Simulcast optimization

### Client (mesh / SFU-bound)

```js
const room = await UxWebRTC.join({
  room: "call",
  rtcPath: "/ux-channel/rtc",
  simulcast: true,           // 3 layers q/h/f on video senders
  iceTransportPolicy: "all", // or "relay"
  media: { audio: true, video: true },
});

// Adaptive layers (when encodings exist)
await room.setSimulcastLayers({ q: true, h: true, f: false }); // drop full layer
await room.setVideoBitrate(800);  // cap kbps on encodings
await room.setEncodingActive(true);
```

Layers (default when `simulcast: true`):

| rid | scale | maxBitrate |
|-----|-------|------------|
| `q` | 4× down | 150 kbps |
| `h` | 2× down | 500 kbps |
| `f` | 1× | 1.5 Mbps |

### Server

uxchannel mesh **signaling does not select layers** — that is the browser (mesh) or an **SFU** (`ux_channel.sfu`). For large calls, publish with simulcast to LiveKit/etc.; mesh stays small-room.

---

## Public API pattern (ux-channel)

**Application (only):**

```text
ch.webrtc.enabled | path | ws_path | sign_ticket | body_attrs | diagnose
```

**Power / HTML-safe ICE:**

```text
ch.webrtc.public_ice_servers()   # embed in HTML
ch.webrtc.default_ice_servers()  # server-side (may include TURN from env)
ch.webrtc.store()                # this Channel's store; tests / hosts
```

**Layers (explicit import):**

```python
from ux_channel.realtime.sfu import LiveKitSfu
from ux_channel.realtime import whip
```

Never put free `sign_rtc_ticket` on `uxchannel` root for product apps — use `ch.webrtc`.

```python
print(Channel.describe())
# Application includes webrtc plane; layers stay submodules
```

---

## Related

* [WEBRTC_SIGNALING.md](WEBRTC_SIGNALING.md) — offer/answer/ice protocol  
* [WEBRTC.md](WEBRTC.md) — client A/V + data channel  
* [API_SURFACE.md](../start/API_SURFACE.md) — root vs layer rules

## Short-lived TURN (0.1.x)

Prefer coturn **static-auth-secret**:

```bash
export UX_CHANNEL_TURN_URLS=turn:turn.example.com:3478
export UX_CHANNEL_TURN_SECRET=your-static-auth-secret
export UX_CHANNEL_TURN_TTL=300
```

* HTML / `public_ice_servers` / `data-channel-webrtc-ice` → **STUN only**
* `GET /ux-channel/rtc/ice?room=&ticket=` → STUN + time-bound TURN (same origin and ticket checks as poll)
* Client `UxWebRTC.join({ iceUrl, ticket })` refreshes ICE before connect

## ICE rule (DX)

```text
ch.webrtc.ice.servers()  →  embed anywhere
ch.webrtc.ice.live()     →  server / GET ice.url only
ch.webrtc.plugin()       →  wires both automatically
```
