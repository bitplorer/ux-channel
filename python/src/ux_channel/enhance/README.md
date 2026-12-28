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

`POST /hello` (`mount_enhance_routes`) answers with a `session_id`. The client sends it as
`X-Channel-Session` from then on; a request without it gets the classic surfaces. The id is a
secret: whoever knows it can change the surfaces of that session. So an app that picks its own
ids must not use a user name, and the client takes the id only from the answer to its own hello,
never from a URL.

The route needs no login. The host keeps the 2,000 sessions used last and refuses a hello over
4 KB (413), but one client that sends 2,000 hellos still pushes out all others, so put your
rate limit in front of it. A client that was pushed out is not told: it gets the classic surfaces until it
says hello again, and then uses the `session_id` of the new answer.

## Client load order

```html
<script src="/ux-channel/static/ux-peer-kernel.js"></script>
<script src="/ux-channel/static/ux-peer-perception.js"></script>
<script src="/ux-channel/static/ux-peer-continuations.js"></script>
<script src="/ux-channel/static/ux-peer-dom-drivers.js"></script>
```

Perception is a **separate module**. Do not fold it into the kernel.

Static assets are served from `{path}/static/` by `mount_channel`.
