<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Workplace ops & security notes

Short checklist for running policy-shaped rooms safely.

## Membership

| Do | Don't |
|----|--------|
| Mint tickets **on the server** (`sign_workplace_ticket`) | Let the browser choose `scopes` |
| Bind `room` + `sub` + attenuated scopes | Treat “on WebRTC” as trust |
| Set `max_age` / check `claim.alive()` | Use immortal tickets |
| Sign the claim in each request, or renew it when it expired | Sign it once at start |
| Re-mint on role change (`wp.mint_ticket` / `rebind`) | Widen scopes on rebind |

## Caps & UI

| Do | Don't |
|----|--------|
| `require_cap=True` in production | Open actions without caps |
| Prefer `wp.control` when a Workplace is bound | Mint controls wider than claim |
| Same actions for button / agent / scan | Backdoor agent I/O API |

## Quantity

| Do | Don't |
|----|--------|
| `Quantity.from_store` after durable load | Put amounts in session/client |
| Put ids in ticket `trust` | Put magnitudes in ticket trust |

## I/O

| Do | Don't |
|----|--------|
| Adapters outside core | Drivers in `uxchannel` |
| `wp.run_io` / `run_checked` + audit | Raw adapter calls without gate |
| STREAM via media plane | High-rate loops on Intent path |

## Tickets vs WebRTC

| Ticket | Role |
|--------|------|
| **Workplace ticket** | Policy membership (`scopes`) |
| **RTC ticket** | Media door (room/sub); scopes from **server policy** via `claim_from_rtc_ticket` |

## Config knobs

* `secret` — required for tickets  
* `webrtc_ticket_max_age` (300 s): also the age of workplace tickets; `max_age=` for one ticket  
* `require_cap=True`  
* `audit=True` / `attach_audit`  

## Incident basics

1. Revoke / stop minting tickets for `sub`  
2. Export `wp.export_io_audit()` + intent log  
3. Narrow room scopes; re-issue tickets  

See [WORKPLACE.md](WORKPLACE.md) · [IO_CHANNEL.md](IO_CHANNEL.md) · [SECURITY_AUDIT.md](../security/SECURITY_AUDIT.md).

## Mesh issuance

Prefer `issue_mesh_membership` so RTC and workplace tickets share room/sub.
Never accept scopes from the client. Re-issue on role change via `/api/membership` pattern.

## Logout / ban

```python
revoke_mesh_membership(mem, channel=ch)
# or wp.revoke_membership() when built from ticket_token / membership
```

Revoked tickets fail verify (workplace + RTC).

`ch.revoke_ticket(ticket)` takes any push, WS, RTC or workplace ticket. The ticket
stays refused for at least 30 days and for any configured ticket age. An MCP session
ends with its workplace ticket, and `POST /mcp/session/revoke` revokes that ticket.
That route also takes any ticket this Channel signed; another string is answered with
`"revoked": false` and not stored.

Where the list is kept decides who sees a revoke:

- **Redis URL**: every worker and every Channel on that Redis.
- **No Redis, but a shared state store** (`FileStateStore`, as under `serve dev`):
  every process on that store, also after a restart. `uxcompose serve
  restart-channel` empties that store: the revokes survive it only with a ux-compose
  that keeps the `ticket/revoked/` keys (its `clear_shared_state`, ux-compose#174).
  With an older one, that command forgets every revoke. Stopping `serve dev` always
  deletes the store.
- **Neither**: only this Channel in this process. **A restart forgets every revoke,
  so a banned user's ticket works again until it expires, and other workers never
  see it.** A production boot logs a warning.

If the shared store is down, checking a ticket raises, so nobody gets in with one,
and `revoke_ticket` raises, so retry it.

Sockets open in the worker that revokes close at once. In another worker, the
next message in either direction is refused and the socket closes; an idle one
closes within 20 s (`/ws`, `/rtc/ws`) or 15 s (`/push`). An open
`/mcp/resources/subscribe` closes at its next event or within 15 s in any worker.
