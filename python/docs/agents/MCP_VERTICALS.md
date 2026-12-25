<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# MCP verticals, effects, sessions, resources

Agents use the **same** `@ch.on` actions as UI, marked with `@agent_tool`,
filtered by `AgentPolicy`, optional **vertical packs**, and optional
**claim-bound MCP sessions**.

## Surfaces

| Route | Role |
|-------|------|
| `GET /ux-channel/mcp/tools` | Tool list (marked ∩ policy ∩ verticals) |
| `POST /ux-channel/mcp/tools/call` | Tool call → Result + **effects** envelope |
| `POST /ux-channel/mcp/rpc` | JSON-RPC (`tools/*`, `resources/*`, `initialize`) |
| `GET /ux-channel/mcp/resources` | Resource list |
| `GET /ux-channel/mcp/resources/read?uri=` | Read situation / region / claim / verticals |
| `POST /ux-channel/mcp/session` | Mint claim-bound session (requires agent_token) |
| `POST /ux-channel/mcp/session/revoke` | Revoke the session and its workplace ticket |

Auth:

* **Bootstrap:** `Authorization: Bearer <agent_token>`
* **Session:** `Authorization: Bearer <session_ticket>` (from `/mcp/session`)

## Effects envelope

Every tool result includes `_meta.effects`:

```json
{
  "ok": true,
  "regions": ["cart"],
  "toasts": [{"level": "info", "message": "…"}],
  "ops": [{"op": "morph", "target": "…", "uid": "cart"}],
  "needs_confirmation": false,
  "dry_run": false
}
```

`confirmation_required` sets `needs_confirmation` + optional `confirm_token`
without treating the call as transport `isError`.

## Vertical packs

```python
from ux_channel.mcp import register_vertical, VerticalPack, register_builtin_verticals

register_builtin_verticals()  # pos + lab samples

ChannelConfig.development(
    …,
    mount_agent_mcp=True,
    agent_token="…",
    mcp_verticals=("pos",),
    mcp_resource_regions=("cart",),
)
```

Pack = tools + tags + default room/scopes + confirm/outbox/io hints.
Final allow = **marked ∩ policy ∩ pack ∩ claim scopes**. `GET /mcp/tools` applies the first three (`allow`,
`deny`, the mark, the pack), and a tool it leaves out is `forbidden` when called. Two policy settings are checked
only when a tool is called, so a listed tool can still be `forbidden`: `read_only=True` refuses tools without
`@agent_tool(read_only=True)`, and `required_scopes` refuses every tool when the claim lacks one of them.

`@agent_tool` works above or below `@ch.on`, `@Region.action`, `@pydantic_action`, `functools.partial` and any
decorator that uses `functools.wraps`. Below a decorator without `functools.wraps` the mark is lost, and MCP refuses
the action. With several marks on one function or its wrappers the outermost or last one counts, but `dangerous=True`
stays once any of them has it.

An `AgentRunner` you call yourself also runs unmarked actions that its policy allows, without confirmation. Name the
high-stakes ones in its policy, `AgentPolicy.production(allow=[...], confirm=["pay"])`: that asks for confirmation
even when the mark is lost. Pass `only_marked=True` to `call_tool` to refuse unmarked actions.

## Confirmation ladder

1. Call high-stakes tool without `confirmation`  
2. Receive `confirm_token` in effects  
3. Re-call with same args + `confirmation: <token>`  
4. Token is bound to the args, the session and the agent, works once, and expires

The token is spent when the call is confirmed, not when the action succeeds. If a policy or the rate limit then
refuses, the handler fails, or the call was only a `dry_run`, confirm again with a new token.

A used token is remembered in `registry.nonce_store` until it has expired. If that store fails, the call is
refused. `Channel.boot` sets it: Redis with a Redis URL, else a shared state store (`FileStateStore`), else this
process's memory. With several workers and only memory, each worker accepts the token once, so configure one of
the shared stores. An `ActionRegistry` you build without a Channel needs `nonce_store=MemoryNonceStore()` or a
shared one; without it no confirmation is accepted.

Over HTTP this needs a session ticket from `/mcp/session`. With the bare `agent_token` every request is a session of
its own, so a token from one request never fits the next and the call stays at `confirmation_required`.
The confirmation secret itself is not accepted as a `confirmation`.

## Sessions

```bash
# mint
curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"room":"pos","scopes":["pos"],"verticals":["pos"]}' \
  http://127.0.0.1:8080/ux-channel/mcp/session

# tools with session ticket
curl -s -H "Authorization: Bearer $TICKET" http://127.0.0.1:8080/ux-channel/mcp/tools
```

## Resources (read-only — not Quantity)

| URI | Body |
|-----|------|
| `uid://verticals` | Pack list |
| `uid://claim` | Room / scopes / sub |
| `uid://situation/{room}` | Situation snapshot |
| `uid://region/{uid}` | Region HTML (allowlisted) |
| `uid://outbox/{room}` | Outbox summary |

**Quantity** remains effect authority via `Quantity.from_store` in handlers.
Resources are observation only.

## Demo

```bash
UX_CHANNEL_AGENT_TOKEN=dev-token \
PYTHONPATH=src uvicorn examples.mcp_verticals.app:app --host 0.0.0.0 --port 8080
```

| Vertical | Tools | Room |
|----------|-------|------|
| **POS** | `pos_add_line`, `pos_pay`, `pos_queue_add`, `pos_drain` | `pos` |
| **Lab** | `lab_read`, `lab_flash` | `lab` |

## Related

[AGENTS.md](AGENTS.md) · [WORKPLACE.md](../workplace/WORKPLACE.md) · [IO_CHANNEL.md](../workplace/IO_CHANNEL.md) · [OUTBOX.md](../workplace/OUTBOX.md)

## P6 — Outbox / I/O annotations

Tool list entries include `annotations.ux_channel`:

```json
{
  "vertical": "pos",
  "kind": "outbox.queue",
  "confirm": false,
  "outbox": true,
  "scopes": ["pos", "pay", "…"],
  "requires_quantity": false
}
```

Kinds: `read` · `command` · `outbox.queue` · `io.read` · `io.command`.
`io.command` sets `requires_quantity: true` (hint; handler + IoGate still enforce).

## P7 — Redis MCP sessions

When `ChannelConfig.redis_url` is set, MCP sessions use `RedisMcpSessionStore`
(multi-worker mint/get/revoke). Otherwise memory store. Each Channel has its own,
`ch.registry.mcp_sessions`; a ticket works only at the Channel that minted it. On a shared Redis the
Channel is named by its `secret`, `agent_token` and mount path: workers with the same three share sessions,
and changing one of them ends the sessions. One registry mounted twice is one Channel with one store, also when
the two mounts have different tokens.

```python
ChannelConfig.development(...).with_redis("redis://…")
# or redis_url= on config
```

## P8 — Resource subscribe (SSE)

```text
JSON-RPC  resources/subscribe  → { topics, sse[], push[] }
GET /ux-channel/mcp/resources/subscribe?topic=mcp.resource.{room}
```

After each tool call, effects with regions publish:

```json
{ "event": "resource.updated", "uris": ["uid://region/cart", …], "reason": "tool_effects" }
```

Topic allowlist for sessions: room topic + session topic only.
