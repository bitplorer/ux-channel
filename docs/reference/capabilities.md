# Capabilities

> **Diátaxis:** reference · **Canonical:** `docs/reference/capabilities.md` · **Layer:** ux-channel  
> Map: [INDEX.md](../INDEX.md).

Extracted from root `START_HERE.md` (Phase 2 mixed-mode split). The 5-minute path stays at [../../START_HERE.md](../../START_HERE.md).

## 4. Capabilities (the part people under-assume)

### Why caps exist

If the client could call `Refund.run` with `{ "amount": 1 }` after you rendered a button for `{ "amount": 50 }`, the UI is theater.  
A **cap** seals: *this principal may run this action with these args until expiry*.

### What is signed (simplified)

```text
mint(action, args) → token
  includes: action name
            args_hash = sha256(compact_json_sorted(args))[:32 hex]   # Rust-parity
            exp / once / sub / scopes as configured
verify(token, action, args) → ok or CapError
  recomputes args_hash from the Intent’s args; mismatch ⇒ fail
```

**Implication you must not miss:** if the handler reads `product_id` from args, that value must be in the **signed** args (often via `ch.control(..., trust_product_id=...)`). Putting the price only in a hidden HTML field **without** putting it in signed args is a bug.

### What the handler can trust

`ctx.verified` (`VerifiedContext`) is what the Cap Host verified for this Intent: `action`,
`subject` (the subject the Cap is bound to, or `None`) and `claims` (read-only). It is built only
from verify output, never from Intent args, and is `None` when the Intent carried no Cap.
`ctx.principal` is the authenticated principal (`auth_resolver` or `dispatch(principal=)`) or
`None`; `ctx.subject` and `ctx.user_id` are its id. In an `@ch.on` action, `ctx.scope` holds only
what that principal vouches for: its id (`user_id` / `subject` / `sub`), `roles` and `*_id` claims
such as `tenant_id`. None of them ever come from Intent args, and args never override them. The
action's Intent args are in `ctx.args` (deeply read-only: nested dicts and lists too), which is untrusted client data. Authorize
Cap-bound work on `ctx.verified`.

A parameter annotated `Principal` (or `Principal | None`) receives the authenticated principal, and one
annotated `ActionContext` the context, under any name. The client cannot set them. For a guest the `Principal` parameter keeps its default;
without a default the call is refused. A decorator on the action needs `functools.wraps`; without it these
parameters are hidden from the server, and it passes on what the client sent. A model or dataclass that the
client fills cannot have a field of these types; registering such an action raises `TypeError`.

A parameter whose name starts with `_` is your own (`_store=store`): the client cannot set it, it keeps its default, and
agents do not see it. Without a default the action cannot be registered.

The other parameters get the type they ask for, whatever way the action is registered or called: a form's `"5"` is `5`
for `int`, `"false"` is `False` for `bool`, and an `Enum` or `Literal` takes its values. An empty field is `None` for
`int | None` or a default of `None`, and one checked box is a list of one. A value that does not fit is a 422 `validation` that names the field, and the action does not run. Types
other than `int`, `float`, `bool`, `str`, `Enum`, `Literal`, `list`, `dict` and unions of them arrive as sent.

```python
@ch.on("Doc.edit")
def edit(ctx, doc: str):
    if ctx.verified is None or ctx.verified.subject is None:
        raise ActionError("forbidden", "subject-bound Cap required")
    owner = ctx.verified.subject
    ...
```

Spec: [SPEC/capability.md](../../SPEC/capability.md#verified-context-for-handlers).

### API names (Python ↔ Rust)

| Concept | Python | Rust |
|---------|--------|------|
| Mint | `CapService.mint` / `registry.mint` / control helpers | `CapService::mint` |
| Verify | `CapService.verify` | `CapService::verify` |
| Hash args | `CapService.hash_args` | `hash_args` |
| Error | `CapError` | cap errors |

There is **no** public `CapService.sign` for this path — that word was retired to avoid confusion with ticket signing (`sign_push` / WebRTC tickets are different).

### Development vs production

| Mode | Typical choice |
|------|----------------|
| Local demo | `ChannelConfig.development(secret=…, allow_memory_stores=True)` |
| Production | Strong secret, durable nonce/idempotency stores (e.g. Redis), `require_cap=True` |

**Secret:** long random string; treat like a signing key. If it leaks, mint caps offline.

---
