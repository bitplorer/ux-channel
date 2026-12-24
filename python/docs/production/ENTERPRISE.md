<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Enterprise notes — uxchannel 0.1

- Always derive **tenant / user** from server session / `Principal`, never from client-only args without membership checks.
- Prefer `trust_*` for sealed resource ids on controls.
- Multi-worker: shared Redis for once-caps, idempotency, rate limits, draft if shared.
- Audit: `@ch.on(..., audit=True)` records each call whose handler returned in `ch.audit_log` (assign your own
  object with `emit` to send it elsewhere); `ch.audit(...)` records your own events there.
- Permissions: `ch.policies.set("Order.refund", ActionPolicy(scopes=("orders:write",)))`, from
  `ux_channel.devtools.enterprise`. The registry checks the policy at dispatch, for every Cap and transport:
  - `scopes`: the authenticated `Principal` holds all of them (or `"*"`). They are not Cap `scopes`, which
    select resources, and scopes signed into a Cap (a room's `claim_scopes`) do not count.
  - `roles`: the principal has any one of them.
  - `once`: the Cap is single-use. Every Cap minted for the action is, once the policy is set.
  - It adds to what `@ch.on(once=, roles=, audit=)` declared; a caller must meet both.
  - Register the action first: a policy on an unknown action raises `ValueError`.
- See [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md) · [PRODUCTION.md](PRODUCTION.md).
