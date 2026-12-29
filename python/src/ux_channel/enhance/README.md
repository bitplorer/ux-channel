# enhance/ — optional Waves A–G plane

Additive envelopes and host runtime wiring. **Not** on root `ux_channel` exports.

## Host

```python
from ux_channel import Channel
ch = Channel.boot(app, secret="…")  # attaches ch.enhance automatically

# PeerHello (also available as POST /ux-channel/hello)
ch.enhance.accept_hello(session_id, {"surfaces": ["dom.morph", "dom.toast"], "features": ["continuations"]})

# Real continuation Cap
cont = ch.enhance.mint_continuation(event="http.response", action="Search.done", args={"q": "x"})
result_dict = ch.enhance.with_continuations(result.to_dict(), [cont])
```

Enable recorder: `attach_enhance(ch, record=True)`,
for development only: it keeps every hello, intent and result in memory. Caps and other secrets are
replaced by `***`. With `trace_capture_payloads=False` it keeps only names, such as those of the action and the ops.

`POST /hello` (`mount_enhance_routes`) needs `X-Channel: 1`, as `/action` does, and answers with a `session_id`. The client sends it as
`X-Channel-Session` from then on; a request without it gets the classic surfaces. The id is a
secret: whoever knows it can change the surfaces of that session. So an app that picks its own
ids must not use a user name, and the client takes the id only from the answer to its own hello,
never from a URL.

The route needs no login. The host refuses:

- a hello over 4 KB (413)
- more than 30 hellos a minute from one address (429), unless `address_limit_per_minute` is 0. Behind
  a proxy, the address is counted as `mount_channel` of the same app was told with `trusted_proxy`
- a new session while 2,000 others are in use, or 200 from the same address (503 with `Retry-After`).
  A hello never pushes out a session that was used in the last 10 minutes. The limit per address is
  off with `address_limit_per_minute=0` too

Until its hello is accepted, a client gets the classic surfaces. When the table is full, a session unused for
longer makes room for a new one. That client is not told: it gets the classic surfaces until it says
hello again, and then uses the `session_id` of the new answer.

Sessions are kept in the process, also with Redis. With several workers, a request that reaches
another worker than its hello gets the classic surfaces.

## Client load order

```html
<script src="/ux-channel/static/ux-channel.js"></script>
<script src="/ux-channel/static/ux-peer-kernel.js"></script>
<script src="/ux-channel/static/ux-peer-perception.js"></script>
<script src="/ux-channel/static/ux-peer-continuations.js"></script>
<script src="/ux-channel/static/ux-peer-dom-drivers.js"></script>
```

`ux-peer-dom-drivers.js` puts HTML into the page only after the check of `ux-channel.js`. Without that file it refuses HTML and warns in the console.

Perception is a **separate module**. Do not fold it into the kernel.

Static assets are served from `{path}/static/` by `mount_channel`.
