# ux_channel_rs — classic IR 0.1 floor

**Status:** types + wire + CXB + cap verify + classic `Peer` gate + `uxc_check`.

Channel product Cap machine is **cek-runtime Host** (Python wrap,
[ADR 0011](../SPEC/architecture/ADR/0011-delete-parallel-arch-kernel-cut4.md)).
This crate is **not** a second Host/Peer kernel. `Peer` is verify-only.
`CapService::mint` is **conformance / demo / tests only** (cut #5C).

| Role | Type | File |
|------|------|------|
| Classic demo gate | `Peer` | `src/peer.rs` → `uxc_peer` |
| Cap crypto | `CapService` | `src/cap.rs` (verify on the gate; **mint = conformance/demo only**) |
| IR types / JSON / CXB | — | `types.rs` · `wire_json.rs` · `cxb.rs` · `op_tags.rs` |

Operators: read repo-root [`OPERATIONAL.md`](../OPERATIONAL.md) before running `uxc_peer`.
Humans: [`TERMINOLOGY.md`](../TERMINOLOGY.md) → [`HOW_IT_WORKS.md`](../HOW_IT_WORKS.md) → [`REFERENCE.md`](../REFERENCE.md) / [`FAQ.md`](../FAQ.md).
Law: [`SPEC/architecture/`](../SPEC/architecture/).

## What works

| Module / binary | Role | Class |
|-----------------|------|--------|
| `types` | `Intent`, `ResultDoc`, `Op`, `ErrorObject`, `Trace`, `Hop` | permanent |
| `wire_json` | encode/decode + canonical JSON + validation | permanent |
| `cap` | itsdangerous-compatible verify + **demo/conformance mint** (oracle secret + args_hash) | permanent API; mint = not product Cap |
| `cxb` | CXB1/CXBZ encode/decode (decode matches frozen oracle blobs) | permanent tags; encode freeform still evolving |
| `op_tags` | Dense op key tags 1–63 (append-only) | permanent |
| `actions` | `Cart.add`, `Counter.inc`, `Counter.get` | **moving** demo |
| `peer` | Intent → cap **verify** → dispatch → Result (always Result-shaped) | permanent gate |
| `bin/uxc_check` | Vectors + cap + CXB + peer edges + optional `--http` | moving surface, permanent duty |
| `bin/uxc_peer` | HTTP peer: `POST /ux-channel/action` + demo UI | **moving** |

## Layout

```text
rust/
├── Cargo.toml
├── README.md
├── src/
│   ├── lib.rs           # crate root re-exports
│   ├── types.rs         # Intent, ResultDoc, Op (IR)
│   ├── wire_json.rs     # JSON encode/decode + canonical_json
│   ├── cap.rs           # CapService verify; mint = conformance/demo only
│   ├── cxb.rs           # CXB codec
│   ├── op_tags.rs       # dense op tags (append-only)
│   ├── peer.rs          # classic Intent → cap verify → demo actions
│   ├── nonce.rs         # once/jti store
│   ├── actions.rs       # demo actions (moving)
│   └── bin/
│       ├── uxc_check.rs # conformance runner
│       └── uxc_peer.rs  # HTTP demo peer (verify-only)
└── tests/
    └── integration_peer.rs
```

**Permanent vs moving:** types/wire/cap/cxb/peer-gate are permanent; `actions` + `uxc_peer` UI are demo/moving.

## Tests

| Kind | Command | What |
|------|---------|------|
| Unit + property | `cargo test --lib` | cap (classic mint = test-only), wire, peer, CXB + proptest |
| Integration | `cargo test --tests` | Classic gate |
| Conformance | `cargo run --bin uxc_check -- ../conformance` | golden vectors |

Property invariants (proptest):

* `hash_args` deterministic, 32 hex chars
* mint → verify roundtrip for arbitrary action/args
* tampered args → `ArgsMismatch`
* wrong action → `ActionMismatch`
* intent JSON encode/decode roundtrip

## Build & check

```bash
cd rust
cargo test --lib
cargo build --bins

cargo run --bin uxc_check -- ../conformance

# Live HTTP peer (demo secret only)
UXC_ALLOW_ORACLE_SECRET=1 UXC_PORT=8787 cargo run --bin uxc_peer &
cargo run --bin uxc_check -- ../conformance --http http://127.0.0.1:8787
```

**Production:**

```bash
export UXC_CAP_SECRET='your-private-high-entropy-secret'
# do NOT set UXC_ALLOW_ORACLE_SECRET
cargo run --bin uxc_peer
```

Expected check output: `All checks passed`.

## HTTP surface

| Method | Path | Body | Notes |
|--------|------|------|-------|
| `POST` | `/ux-channel/action` | Intent JSON | Cap verified when required / present |
| `GET`  | `/ux-channel/health` | — | Honest advertisement (see below) |
| `GET`  | `/` | — | Interactive demo page |

This peer has no `/upload`: an Intent with files ([SPEC](../SPEC/intent-result-ops.md)) gets a 404 here. Only the
Python host takes files.

Peer does **not** mint. Mint via Channel / cek-runtime Host (product) or classic `CapService` when that machine is the test subject.

Default bind: `127.0.0.1:8787` (`UXC_HOST` / `UXC_PORT`). A client has 5 seconds for its request and
the answer, and 64 connections are served at one time. A Cap that names a subject is refused, because
the peer knows no caller.

### Secret policy (fail closed)

| Situation | Behavior |
|-----------|----------|
| `UXC_CAP_SECRET` private ≥ 16 chars | Starts; `demo_mode: false` |
| Secret unset / empty / equals public oracle | **Refuses** unless `UXC_ALLOW_ORACLE_SECRET=1` |
| Allow-listed oracle | Starts with loud stderr WARNING; `demo_mode: true` |

### Health honesty

```json
{
  "formats": ["application/ux-channel+json"],
  "codecs": ["json", "cxb"],
  "demo_mode": true,
  "http": { "action": { "content_type": "application/ux-channel+json", "...": "..." } },
  "cap_required": ["Cart.add"],
  "policy": { "present_cap_must_verify": true, "once_jti_enforced": true }
}
```

- `formats` / `http` = what the HTTP endpoint actually serves today
- `codecs` = what the peer library can encode/decode (CXB is library-ready; Accept negotiation not on `/action` yet)
- `demo_mode` = running with public/allow-listed oracle secret
- HTTP status on action: `200` if `ok`, `401` if `unauthorized`, else `400` for Result errors (body still rules)

### Cap policy

1. `Cart.add` always requires a valid cap → `unauthorized` / “capability token required” if missing
2. Any Intent that includes `cap` must verify (open actions cannot carry a bogus cap and proceed)
3. Morph HTML **and** toast display text escape free-form strings; `signal.set` keeps raw semantic values
4. Integer args (`qty`, `by`) reject non-integers (no silent coercion)
5. once/jti: **enforced** (`mint_once` + `MemoryNonceStore`; health: `once_jti_enforced: true`)

Wire/parse failures return a Result `{ ok:false, error, meta }` — never a bare non-IR body.

### Error codes (this peer)

| Code | Typical cause |
|------|----------------|
| `unauthorized` | Missing / bad / mismatched / expired cap |
| `validation` | IR version, type coercion, domain field rules |
| `not_found` | Unknown action or HTTP route |
| `internal` | Encode failure or cap payload construction failure |

## Cap compatibility

Matches Python classic `CapService` / `itsdangerous.URLSafeTimedSerializer`
(conformance / demo mint; product Cap is cek-runtime Host):

- salt `ux-channel-cap`
- django-concat key derivation + HMAC-SHA1
- URL-safe base64, optional zlib payload
- timed signature + `max_age`
- `args_hash = sha256(compact sorted JSON)[:32 hex]`

Oracle vector: `conformance/vectors/cap/02-oracle-token.json`.

## CXB

- Module: `src/cxb.rs` (+ `op_tags.rs`)
- Frozen blobs: `conformance/expected/cxb/`
- `uxc_check` decodes every blob and runs structural re-encode
- Freeform map key order may differ from Python msgpack → encode sha256 not yet byte-identical

## Python forward

See [`../demos/python_forward/`](../demos/python_forward/) — **demo** classic-floor mint (not product Cap), POSTs `Cart.add`, returns `Result.ops` unchanged.
Parses Result bodies from HTTP 4xx (peer keeps Result shape on 401/400).
Product mint is Channel / cek-runtime Host — see [`../scripts/cross_mint_check.py`](../scripts/cross_mint_check.py).

## Next

- [x] once/jti consumption + tests
- [x] delete parallel HostRuntime / PeerApply (cut #4 / ADR 0011)
- [x] classic Cap mint labeled demo/conformance only (cut #5C)
- [x] previous_secrets honesty on cek=require (cut #5D)
- [ ] HTTP Accept `+cxb` response path
- [ ] Byte-identical encode vs Python oracle freeform
- [ ] WASM island / mesh (later phases)

## Python parity (same law)

| Concern | Rust | Python |
|---------|------|--------|
| Cap mint/verify (classic floor; mint = demo/conformance) | `CapService::mint` / `verify` | `CapService.mint` / `verify` |
| Product Cap machine | — | `CekHostCapService` (cek-runtime Host) |
| args_hash | sorted compact JSON | same (`sort_keys=True`) |
| CXB decode | `decode_cxb` | `wire.cxb.decode_cxb` |
| Conformance | `uxc_check` | `conformance/harness/*` + gate tests |
| Peer gate | `peer::Peer` (verify-only) | demo `uxc_peer` |
| Full host (regions/ASGI) | — | `ux_channel` Channel |

See [MENTAL_MODEL.md](../MENTAL_MODEL.md) and [NAMING.md](../NAMING.md).
