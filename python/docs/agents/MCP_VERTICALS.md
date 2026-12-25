<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# MCP verticals, effects, sessions, resources

Agents use the **same** `@ch.on` actions as UI, marked with `@agent_tool`,
filtered by `AgentPolicy`, optional **vertical packs**, and optional
**claim-bound MCP sessions**.

## Surfaces

| Route | Role |
|-------|------|
| `GET /ux-channel/mcp/tools` | Tool list (policy ∩ verticals ∩ claim) |
| `POST /ux-channel/mcp/tools/call` | Tool call → Result + **effects** envelope |
| `POST /ux-channel/mcp/rpc` | JSON-RPC (`tools/*`, `resources/*`, `initialize`) |
| `GET /ux-channel/mcp/resources` | Resource list |
| `GET /ux-channel/mcp/resources/read?uri=` | Read situation / region / claim / verticals |
| `POST /ux-channel/mcp/session` | Mint claim-bound session (requires agent_token) |
| `POST /ux-channel/mcp/session/revoke` | Revoke the session and its workplace ticket |

Auth:

* **Bootstrap:** `Authorization: Bearer <agent_token>`
* **Session:** `Authorization: Bearer <session_ticket>` (from `/mcp/session`)

Who the caller is comes from the server config, never from the request:

```python
ChannelConfig(
    …,
    agent_token="…",
    agent_principal=Principal(id="till-bot", scopes=("pos", "pay"), claims={"tenant_id": "t1"}),
    agent_rooms=("pos",),
)
```

* `agent_token` without `agent_principal` stops the boot. From the environment: `UX_CHANNEL_AGENT_TOKEN`,
  `UX_CHANNEL_AGENT_ID`, `UX_CHANNEL_AGENT_SCOPES`, `UX_CHANNEL_AGENT_ROOMS` (comma-separated). Roles and other
  claims need the Python form.
* The token holder acts as that principal, with its scopes and roles. The `X-Channel-Agent-Id` header is not read.
* `agent_rooms` are the rooms whose situation, outbox and `mcp.resource.{room}` topic it may read. None by default.
* One app has one agent identity. For agents with different rights, run separate Channels.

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
    agent_principal=Principal(id="till-bot", scopes=("pos",)),
    agent_rooms=("pos",),
    mcp_verticals=("pos",),
    mcp_resource_regions=("cart",),
)
```

Pack = tools + tags + default room/scopes + confirm/outbox/io hints.
Final allow = **marked ∩ policy ∩ pack ∩ claim scopes**.

## Confirmation ladder

1. Call high-stakes tool without `confirmation`  
2. Receive `confirm_token` in effects  
3. Re-call with same args + `confirmation: <token>`  
4. Token is args-bound, session-bound, one-time  

Shared secret string still accepted for tests/dev.

## Sessions

```bash
# mint
curl -s -H "Authorization: Bearer $TOKEN" -d '{"room":"pos","scopes":["pos"],"verticals":["pos"]}' \
  http://127.0.0.1:8080/ux-channel/mcp/session

# tools with session ticket
curl -s -H "Authorization: Bearer $TICKET" http://127.0.0.1:8080/ux-channel/mcp/tools
```

A session has the identity of the token and may ask for less. Asking for more is `403`; a value that cannot be
read, or a field that is not in this table, is `400`.

| Field | Left out | Allowed |
|-------|----------|---------|
| `sub` | `agent_principal.id` | only that id |
| `scopes` | all of `agent_principal.scopes` | some of them, by name; `[]` is none |
| `room` | no room | one of `agent_rooms` |
| `verticals` | all of `mcp_verticals` | some of them; any when the config names none |
| `ttl_s` | `mcp_session_ttl_s` | a positive number; a longer one is cut to `mcp_session_ttl_s` |

* `"*"` does not cover other names here, because a scope also counts as a role: a principal with `("*",)` could
  otherwise ask for `admin`. List the names you want sessions to ask for.
* Roles and other `claims` always follow the current config: a role you add reaches every open session at once, also
  one opened with `scopes: []`. A scope, room or vertical you add does not.
* Every call checks the session against the current config, so a scope, room or vertical taken out of the config is
  gone from open sessions too. A session of another `agent_principal.id` is refused.
* `AgentPolicy(max_calls_per_session=, max_calls_per_minute=)` counts per MCP session, over all its requests; with
  Redis, over all workers. Calls with the bare `agent_token` share one count, which starts again `mcp_session_ttl_s`
  after its first call. The token holder can open more sessions, each with its own budget, so give an agent that must
  stay within one a session ticket, not the token.
* A call counts when it is about to run, or when it brings a `confirmation`. One that is `forbidden`, or that is only
  told to confirm, does not.
* The answer has no workplace ticket. Sign one on the server with `sign_workplace_ticket` where a peer needs it.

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
