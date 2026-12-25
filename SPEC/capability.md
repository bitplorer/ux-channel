# Capability Tokens — Cap 0.1 (normative draft)

**Purpose:** Portable, attenuable authority that travels with an Intent.  
**Law:** Mesh membership ≠ trust. Caps authorize; transports only deliver.

---

## 1. What a capability is

A capability (cap) is a server-minted, cryptographically signed token that binds:

- a specific **action** name
- a hash of the **sealed / trusted args**
- optional **subject** (principal)
- optional **scopes**
- optional **once** semantics (jti + nonce store)
- **issued-at** and implied expiry

The client sends the token back on the Intent. The receiving peer verifies it *before* running the action handler.

---

## 2. Logical payload (before signing)

```text
{
  "action": "Cart.add",
  "args_hash": "<sha256-hex-32 of canonical sealed args>",
  "extra": { ... },          // optional opaque claims, at most 4096 bytes of JSON
  "iat": 1710000000,         // unix seconds
  "not_after": 1710000600,   // optional, unix seconds; ends the Cap before iat + max_age
  "sub": "user:42",          // optional principal
  "scopes": ["cart:write"],  // optional
  "jti": "<uuid>",           // required when once=true
  "once": true               // optional single-use
}
```

**Canonical args hash**
- Serialize the sealed args with a stable JSON subset (sorted keys, no insignificant whitespace, default=str for non-JSON types).
- SHA-256, take first 32 hex characters (frozen by oracle vector).

Unknown fields in the payload are preserved by verifiers that understand the same major version but must not be required for basic verification.

---

## 3. Verification rules (must hold)

A peer must reject the Intent if any of the following fail:

1. Signature invalid or unknown key (or previous-key window exhausted).
2. Token expired (`iat + max_age`, or an earlier `not_after` claim, which attenuated Caps carry; a later one
   changes nothing, and one that is not a finite number refuses the Cap).
3. `action` in token ≠ `action` in Intent.
4. `args_hash` ≠ hash of the sealed args actually presented.
5. The Cap carries a subject and it does not match the caller's authenticated principal. This holds for
   every subject-bound Cap, on the cek-runtime Host and on classic `CapService` (`cek=off`) alike: no
   resolved principal refuses, and an empty or whitespace-only subject matches no principal. The Cap subject never supplies a missing principal. Classic
   `bind_cap_to_principal` additionally refuses a Cap with no subject when a principal is present.
6. Required scopes are not a subset of the token’s scopes (unless `"*"` is present).
7. `once=true` and the `jti` has already been consumed.

On failure the Result is `ok=false` with an appropriate `error.code` (typically `unauthorized`).

### Verified context for handlers

After the rules above pass, the Host hands the handler what it verified: the action, the Cap
subject (`subject` on the cek-runtime Host, `sub` on classic `CapService`; absent when the Cap names
none) and the verified claims, read-only. A Host builds it only from its verifier's output, never from
Intent args, so a `principal`, `subject`, `sub` or `user_id` key the client sends never appears in it.
An Intent with no Cap has no verified context. Python: `ActionContext.verified` (`VerifiedContext`).

### Caller identity

The caller's principal comes only from the Host's authentication (Python: `auth_resolver` or
`dispatch(principal=)`). Intent args are client data: a `principal`, `subject`, `sub`, `user`,
`user_id` or `scope` key never becomes the principal or its id, with or without a Cap, on any
transport. With no authenticated principal the handler sees none (`ctx.principal is None`).
Values derived from the principal (Python: `RegionContext.scope`, with its id, roles and `*_id`
claims such as `tenant_id`) are never set or overridden by Intent args. A Host hands args to the
handler only as untrusted client data (Python: handler parameters and `RegionContext.args`).

### Action policy

A Host may attach a policy to an action: a single-use Cap, roles, permission scopes. The Host checks it where
the action runs, after rules 1-7 and against the authenticated principal, whatever minted the Cap and whenever.
Permission scopes are never Cap `scopes` (rule 6, resource selectors), and no Cap claim stands in for one.
Python: `ActionPolicy` through `ch.policies.set`, `@ch.on(once=, roles=, audit=)` or `registry.register(policy=)`.

### Implementation status (Rust Cap 0.1 in this package)

| Rule | Status |
|------|--------|
| 1–6 | **Implemented** (`CapService` + oracle vector) |
| 7 once/jti | **Implemented** — Python `CapService.verify` consumes `cap:{jti}` (default `consume_once=True`); Rust `mint_once` + `MemoryNonceStore` on `Peer`. Store-down refuses. See `SPEC/architecture/ADR/0006-once-jti-fail-closed.md`. |

---

## 4. Attenuation

Caps may be attenuated (narrowed) by a peer before forwarding:

- Reduce scopes
- Bind a more specific action
- Shorten remaining lifetime
- Add hop limits (`max_hops`) for the causal spine
- Require trace

A child inherits every claim of its parent that is not narrowed: args hash, subject, expiry, scopes and
`extra`. A child of a Cap with no scopes gets none, and a child's `extra` adds only `parent_fp`: `extra` is
opaque, so a new key could grant as well as restrict. A child of a `once` Cap shares its `jti`.

An attenuated cap must still verify under the same root keys (or a designated attenuation key hierarchy). The exact attenuation encoding is an extension point; the core requirement is that the final verifier can still check action + args_hash + expiry + principal.

---

## 5. Once / nonce semantics

When `once=true`:

- A unique `jti` is required at mint time.
- The verifying peer records the `jti` (with TTL ≥ remaining token life) in a nonce store.
- Re-use of the same `jti` fails closed.

This is the mechanism for single-use controls (e.g. “confirm destructive action”).

---

## 6. Minting surface (Python reference)

```python
cap = capability_service.mint(
    action="Cart.add",
    args={"sku": "abc", "qty": 1},   # sealed portion
    sub="user:42",
    scopes=["cart:write"],
    once=False,
)
# client later posts Intent { action, args, cap }
```

Handlers never trust client-supplied full state; they re-read truth from the store and only use the sealed args that the cap covers.

**Secrets:** Never use the conformance oracle secret in production. See `OPERATIONAL.md`.

---

## 7. Language-agnostic test vectors (required for Phase 1 exit)

Vectors must cover:

- Valid mint → verify round-trip
- Expired token
- Action mismatch
- Args hash mismatch
- Principal mismatch
- Missing required scopes
- Once-token replay *(SPEC required; Rust enforcement pending)*
- Previous-key window (key rotation)

A second implementation (even a small Rust test binary) must accept the same vectors.

---

## 8. Non-goals for Cap 0.1

- Full certificate chains / PKI
- Capability passports that survive across completely untrusted administrative domains without a shared root
- Embedding large argument values inside the token (hash only)

---

## 9. Relation to IR

- Intent carries the opaque `cap` string.
- Result never needs to echo the full cap; `trace.hops[].cap_fingerprint` (optional) is enough for audit.
- See [intent-result-ops.md](intent-result-ops.md) and the causal design note.

---

**Exit criteria**
- Canonical byte sequences for the payload + signature scheme are frozen in golden files.
- Python and at least one other implementation agree on the vectors.
- Attenuation and `max_hops` are documented even if the first runtime only supports basic mint/verify.
- once/jti green on at least one peer before claiming production single-use controls.
