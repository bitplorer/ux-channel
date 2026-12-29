<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Inspector & trace — uxchannel 0.1

Development can enable action/bridge tracing:

- Config: `trace_enabled`, `trace_http`, `trace_token`, `trace_capture_payloads`
- Client: `ux-inspector.js` (included in dev `ch.runtime().scripts` when configured)
- HTTP: `GET /ux-channel/trace` (denied in production without token)

**Production:** leave trace off or require a strong `trace_token`. Never enable payload capture on public internet.

A caller fills a frame before its request is checked, so a frame is not proof of who sent it. The inspector shows it as text, and the server cuts long texts.
