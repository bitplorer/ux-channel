<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Enterprise notes — uxchannel 0.1

- Always derive **tenant / user** from server session / `Principal`, never from client-only args without membership checks.
- Prefer `trust_*` for sealed resource ids on controls.
- Multi-worker: shared Redis for once-caps, idempotency, rate limits, draft if shared.
- Audit: `@ch.on(..., audit=True)` records each call whose handler returned in `ch.audit_log` (assign your own
  object with `emit` to send it elsewhere); `ch.audit(...)` records your own events there.
  - A record holds the action, the principal's id, its `tenant_id` and its roles.
  - Audit is not a transaction. The record is written after the handler has run, so an `emit` that raises
    does not undo or fail the action: the caller gets its Result, and the lost record is logged as
    `audit_failed` (error, with traceback) and shown in `ch.security_events(kind="audit_failed")`. If the
    record must exist whenever the action happened, write it in the handler's own database transaction.
  - `emit` runs last: after the handler, and after its Result is stored for a retry. `action_timeout_s` does not
    cover it, and the caller waits for it, so hand slow work to a queue. It must be a plain function; an
    `async def emit` raises `TypeError` when you assign the log.
- Permissions: `ch.policies.set("Order.refund", ActionPolicy(scopes=("orders:write",)))`, from
  `ux_channel.devtools.enterprise`. The registry checks the policy at dispatch, for every Cap and transport:
  - `scopes`: the authenticated `Principal` holds all of them (or `"*"`). They are not Cap `scopes`, which
    select resources, and scopes signed into a Cap (a room's `claim_scopes`) do not count.
  - `roles`: the principal has any one of them.
  - `once`: the Cap is single-use. Every Cap minted for the action is, once the policy is set.
  - It adds to what `@ch.on(once=, roles=, audit=)` declared; a caller must meet both.
  - Register the action first: a policy on an unknown action raises `ValueError`.
  - `ch.policies.set(name, ActionPolicy())` takes off what `set` put there, not what `@ch.on` declared.
    `unregister` alone keeps it for the next handler of that name.
  - A refusal comes before the before-hooks, so the rate limiter does not count it. Each one is a
    `policy_deny` security event.
  - An MCP caller is `ChannelConfig.agent_principal`, so its `scopes` and `roles` count here like anyone's.
    A session may hold fewer, never more. See [MCP_VERTICALS.md](../agents/MCP_VERTICALS.md).

To let a room ticket count, map its claims to permissions where you resolve the principal:

```python
from ux_channel import Principal
from ux_channel.workplace import WorkplaceTicketError, verify_workplace_ticket_payload

# Room claims name actions. Say which permission each one stands for.
GRANTS = {"refund": "orders:write"}

def who(request):
    try:
        ticket = request.cookies.get("room_ticket", "")
        claims = verify_workplace_ticket_payload(
            ch.config, ticket, room="pos", revocations=ch.registry.revocations
        )
    except WorkplaceTicketError:
        return None
    if not claims["sub"]:
        return None
    return Principal.of(claims["sub"], scopes=[GRANTS[s] for s in claims["scopes"] if s in GRANTS])

ch.registry.auth_resolver = who
```

- See [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md) · [PRODUCTION.md](PRODUCTION.md).
