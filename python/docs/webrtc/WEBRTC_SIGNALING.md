<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# WebRTC signaling protocols (and ux-channel)

## Standards (what must be exchanged)

WebRTC is **signaling-agnostic**. Browsers require:

| Kind | Payload | Purpose |
|------|---------|---------|
| **offer** | SDP (`RTCSessionDescriptionInit`) | Capabilities / media lines |
| **answer** | SDP | Accept subset |
| **ice** | `RTCIceCandidateInit` | Trickle ICE candidate |
| **ice-done** | `null` | End-of-candidates (optional but useful) |

Specs: SDP, JSEP, ICE ([RFC 8445](https://datatracker.ietf.org/doc/html/rfc8445)), Trickle ICE ([RFC 8838](https://datatracker.ietf.org/doc/rfc8838/)).

There is **no single required transport** (not WS-only, not SIP-only).

## Transports in the wild

| Transport | Use |
|-----------|-----|
| WebSocket | Low-latency trickle (most apps) |
| HTTP poll / long-poll | Simple, firewall-friendly |
| SSE + POST | Push inbox |
| SIP / XMPP Jingle | Telco / federation |
| WHIP / WHEP | Publish/play to **media servers** (SFU/CDN), not mesh chat |

## uxchannel protocol

```text
GET  /ux-channel/rtc?room&peer&name&since[&ticket]   → roster + signals
POST /ux-channel/rtc  {op:signal|leave, kind, payload, ticket?}
WS   /ux-channel/rtc/ws?room&peer&name[&ticket]      → push signals + roster
```

The poll and the socket's `hello` answer with `peer`. A client of your own must use that id
from then on: with required tickets it differs from the one it asked for
([why](WEBRTC_SECURITY.md#who-a-ticket-speaks-for)).

**Kinds:** `offer` | `answer` | `ice` | `ice-done`

**Client preference:** WebSocket first; HTTP poll fallback.

**Delivery:** the inbox of a peer holds its signals in the order of their ids. An open socket gets each one
once and in order; a signal that was not pushed arrives with the next one, or with the client's poll every
5 seconds. A socket that opens again gets the whole inbox, so a client of your own must skip ids up to the
highest it has handled. `ux-webrtc.js` does.

Ids follow the clock of the server, so keep the clocks of your servers in sync: after Redis lost data, a clock
that is behind gives ids that open pages skip. With Redis an inbox keeps the newest 200 signals and drops
older ones without telling anyone; an open socket empties it long before that.

**Auth (optional):**

```python
cfg = ChannelConfig.production(secret, webrtc_require_ticket=True, webrtc_require_origin=True)
ticket = ch.webrtc.sign_ticket("lobby", sub=user_id)
# one ticket per page or tab: the rate budget belongs to the ticket
# pass ?ticket=, X-Channel-Rtc-Ticket or Authorization: Bearer / data-channel-webrtc-ticket
```

**TURN / ICE:**

```bash
export UX_CHANNEL_TURN_URLS=turn:turn.example.com:3478
export UX_CHANNEL_TURN_USER=u
export UX_CHANNEL_TURN_PASS=p
```

Or `ChannelConfig(webrtc_ice_servers=(...))` / client `iceServers` option.

## Not WHIP

uxchannel mesh signaling is **not** WHIP/WHEP. For broadcast ingest into an SFU, add a separate WHIP endpoint later.

## Related docs

* [WEBRTC.md](WEBRTC.md) — client A/V API  
* [WEBSOCKET.md](../asgi/WEBSOCKET.md) — **ops** WS (`/ux-channel/ws`), different plane

See also [NEXT_STEPS.md](../production/NEXT_STEPS.md).

## Security hardening (0.1)

| Control | Config / behavior |
|---------|-------------------|
| Ticket | `webrtc_require_ticket` (on in `production()`) |
| Origin | `webrtc_require_origin` (on in `production()`) |
| Rate | `webrtc_rate_per_minute` / `webrtc_rate_burst` → HTTP **429**; messages on `/rtc/ws`: `ws_messages_per_minute` |
| Room, peer id | 1 to 64 letters, digits, `.` `_` `-`, others are refused, also combining marks (accents, vowel signs): use an id, not a display name. With required tickets the server adds the owner's part to the peer id ([security](WEBRTC_SECURITY.md#who-a-ticket-speaks-for)); optional `webrtc_min_peer_len` |
| Payload | max 32 KiB per signal |
| Room size | `webrtc_max_peers` |
| ICE in HTML | **STUN only** via `public_ice_servers()` — never embed TURN passwords |
| Store | fingerprint rebuild when max_peers/redis/TTL change |

```python
cfg = ChannelConfig.production(secret, webrtc_min_peer_len=4)
ticket = ch.webrtc.sign_ticket(room, sub=user_id)
```

Standards matrix: [STANDARDS.md](../production/STANDARDS.md) (JSEP/ICE/HTTP SoC).
