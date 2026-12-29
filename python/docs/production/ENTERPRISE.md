<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Enterprise notes — uxchannel 0.1

- Always derive **tenant / user** from server session / `Principal`, never from client-only args without membership checks.
- Give a guest no principal, or an id of its own with the mark: `Principal(id=..., guest=True)`. Without the mark each new
  id counts as a signed-in caller, in the rate limit and in the idempotency store. Guests who share one id are one caller to the registry:
  a Result stored under an `idempotency_key` goes to any of them who sends the same request with that key.
- Prefer `trust_*` for sealed resource ids on controls.
- Multi-worker: shared Redis for once-caps, idempotency, rate limits, draft if shared.
- Audit: `@ch.on(..., audit=True)` records each call whose handler started in `ch.audit_log` (assign your own
  object with `emit` to send it elsewhere); `ch.audit(...)` records your own events there.
  - A record holds the action, the user (the principal's `user_id` claim, else its id), the principal's `tenant_id`, its roles and a `status`: `ok`; `failed` for an
    action that raised, ran into `action_timeout_s` or returned `Result.failure`; `cancelled` for one that a shutdown
    or a timeout of the app stopped. Part of the work may be done in the last two. A sync action runs on after
    `action_timeout_s`, so its status is how it ended, not the `timeout` that the caller got.
  - A call that is refused before the handler, such as one with a wrong Cap or a missing role, is not in this log;
    `attach_audit(ch)` has every call.
  - Audit is not a transaction. The record is written after the handler has run, so an `emit` that raises
    does not undo or fail the action: the caller gets its Result, and the lost record is logged as
    `audit_failed` (error, with traceback) and shown in `ch.security_events(kind="audit_failed")`. If the
    record must exist whenever the action happened, write it in the handler's own database transaction.
    `ch.audit(...)` reports a lost record the same way and raises the error to its caller.
  - `emit` runs last: after the handler, and after its Result is stored for a retry. `action_timeout_s` does not
    cover it, and the caller waits for it. Give a remote sink its own timeout: one that never returns holds a
    thread of the pool that runs sync handlers, and enough of them stall every sync action.
  - `emit` is called from several threads and with no running event loop. It must be a plain function; if it
    returns an awaitable, the record is lost and logged as `audit_failed`. To hand work on, use a thread-safe
    queue such as `queue.Queue`, not `asyncio.Queue`.
  - A record that still waits for a thread when the process shuts down is lost.
- Permissions: `ch.policies.set("Order.refund", ActionPolicy(scopes=("orders:write",)))`, with
  `from ux_channel import ActionPolicy`. The registry checks the policy at dispatch, for every Cap and transport:
  - `scopes`: the authenticated `Principal` holds all of them (or `"*"`). They are not Cap `scopes`, which
    select resources, and scopes signed into a Cap (a room's `claim_scopes`) do not count.
  - `roles`: the principal has any one of them.
  - `once`: the Cap is single-use. Every Cap minted for the action is, once the policy is set.
  - It adds to what `@ch.on(once=, roles=, audit=)` declared; a caller must meet both.
  - Register the action first: a policy on an unknown action raises `ValueError`.
  - `ch.policies.set(name, ActionPolicy())` takes off what `set` put there, not what `@ch.on` declared.
    `unregister` alone keeps it for the next handler of that name.
  - A refusal comes before the limit per visitor, which does not count it. Each one is a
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
