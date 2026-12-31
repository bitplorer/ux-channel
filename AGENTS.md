# AGENTS.md — ux-channel

Orientation for humans and agents continuing this package.

**First-time:** [START_HERE.md](START_HERE.md). **Map:** [docs/INDEX.md](docs/INDEX.md).

Then: [MENTAL_MODEL.md](MENTAL_MODEL.md) · [python/STABILITY.md](python/STABILITY.md) · **[AUTOMATION.md](AUTOMATION.md)**.

**Humans reading the tree:** [`TERMINOLOGY.md`](TERMINOLOGY.md) → [`HOW_IT_WORKS.md`](HOW_IT_WORKS.md) → [`REFERENCE.md`](REFERENCE.md) → [`FAQ.md`](FAQ.md). Do not assume IR/cap/CXB vocabulary is known.

## Layer ownership (hard cut)

The UX stack is a **layered system of specialists**, not a monolith.

| Layer | Owns | Must **not** own |
|-------|------|------------------|
| **ux-dom** | HTML/CSS/JS trees, `Document`, serialize, pure discovery, `uxdom` | Intent, Cap, Result ops, MorphState, motion IR, product CLI |
| **ux-channel** (this repo) | Intent / Result / Cap / wire / peers / Cap Host (cek-runtime; ≠ HTTP Product host). StateStore protocol + Memory / File (serve-dev sqlite via `UX_CHANNEL_STATE_FILE`) / Redis | HTML trees, CSS |
| **ux-behavior** | Product behavior, Morph/Ref, `@action`, validation | Raw HTML construction, wire codecs |
| **ux-motion** | Presence / transition plans as data (IR v1) | Product behavior, DOM construction |
| **ux-compose** | Author composition + product CLI (`uxcompose`) | Re-implementing any specialist |

Do not invent a parallel RPC style. Do not invent a sixth product. Do not
reimplement Document here. Regions return HTML the **caller** supplied.

## North star

```text
Any peer  ── Intent { action, args, cap } ──▶  Any peer
Any peer  ◀── Result { ok, ops[], error } ──  Any peer
```

One IR. JSON floor. Caps authorize. Transports only deliver. Peers > FFI.

## Automation first (default — ceremonial never hand-edited)

**Default to generators.** Hand-code only when extending features, changing law,
or designing public API / trust. Everything boring stays regenerated.

| Need | Command |
|------|---------|
| Refresh catalog + derived map fields | `make regen` |
| Inventory packages from disk | `make sync-map` |
| Full green | `make verify` |
| CXB expected blobs | `make cxb-regen` |
| Code map (owners, public names, imports, routes) | `python scripts/codemap.py --write-changed` |

Read [the code map](docs/internals/CODEMAP.md) before you change code, and commit it regenerated
with the change. On a merge conflict in it, take either side and run the command again.

Never hand-edit `catalog/catalog.json` or `PACKAGE_MAP.json` → `modules` / `module_count`.
Package `__init__.py` export lists **are** hand design (public API).
Short **Design / Architecture / Implementation** overviews live on package `__init__.py`
(and one-liners in `package_docs`); deep encyclopedia stays in `python/docs/`.
Policy details: [AUTOMATION.md](AUTOMATION.md).

## Non-negotiables

1. Do not invent a parallel RPC style.
2. Do not require CXB, trace, or surface-hello for basic interop.
3. Cap tags / CXB field tags are append-only (see `SPEC/BREAKING_CHANGE_POLICY.md`).
4. Keep the public Python surface frozen (`PUBLIC_API_FREEZE.md`) when integrating the full package.
5. Prefer durable contract work over feature sprawl.
6. Read `STRUCTURE.md` before changing code (permanent vs moving).
6b. Read `ARCHITECTURE.md` for monorepo package boundaries (`python/`, `rust/`, law).
7. Read `OPERATIONAL.md` before suggesting `cargo run --bin uxc_peer`.
8. Do not leave recovery docs pointing at dead sandbox paths — GitHub `main` is truth.
9. Do not reintroduce forbidden packages (`zones`, `day1`, `paint`, shims).
10. Do not own HTML/CSS in this repo. Do not teach Channel `transition.*` (motion stays droppable).
11. Changelog lines go into a file of their own in `changelog.d/`, not into `CHANGELOG.md` ([CONTRIBUTING.md](CONTRIBUTING.md#changelog)).

## Leftover teaching (Cuts 1–2)

Name these as leftovers. Do not teach them live. Do not fashion `cli/`.

| Leftover | Live |
|----------|------|
| Poetry script `ux_channel.cli:main` (module never existed) | `uxchannel` → `ux_channel.devtools.cli:main` |
| Fashion a `cli/` or `services/` package | One argv dispatcher in `devtools/cli.py` |
| `host/region_cli.py` as L2 | `scaffold/region_cli.py` (`uxchannel region`); runtime stays `host.regions` |
| Silence: `ops/` / `enhance/` unmapped | Mapped. `ops/` = Wave A composition, **not** `protocol.ops` wire dicts. `enhance/` = additive envelopes (L4) |
| `host/_ch_g0.py` placeholder transport stub | **Absent.** Not a product. Do not map a ghost. |
| Channel HTML clone (`lower_html` without owner) | ux-dom serialize (`__render__` / `to_html_bytes`) when present; stdlib `html.escape` if absent. Channel does not own HTML. |
| Channel response HTML helpers (`render/response.py` leftover clone) | `ux_dom.response` when present; leftover clone if absent. Channel does not own response HTML helpers that belong to ux-dom. KEEP: `mount_channel`. |
| `uxchannel create-app` fat FastAPI lab scaffold (dual product door vs compose Clock A) | Product create-app is `uxcompose create-app`. Cap HTTP door is `mount_channel` (KEEP). Leftover: not the product Cap door. Do not gut `asgi/fastapi.py`. |
| A component (button, form, dialog) in this repo | `ux-components`, a library of its own. Here: `ch.control`, regions, ops ([README](README.md#ownership)). |

## Verify before claiming green

Do **not** ask humans to re-run ceremonial steps by hand — use automation:

```bash
make verify          # preferred (health + law + Python + Rust)
make verify-http     # + live peer + demo forward
# equivalents:
./verify.sh
./verify.sh --http
```

CI runs the same on every push (`.github/workflows/ci.yml`).

## Intentional policies (not bugs)

| Policy | Behavior |
|--------|----------|
| Cap required | `Cart.add` always needs a valid cap |
| Present-cap-must-verify | Any Intent with `cap` set is verified, even for open actions (health: `present_cap_must_verify`) |
| HTTP formats | `/ux-channel/action` is JSON only; health lists library `codecs` separately |
| Arg types | Integer fields (`qty`, `by`) reject non-integers (no silent coercion) |
| Morph / toast display | Free-form strings HTML-escaped |
| signal.set | Raw semantic values (not escaped) — intentional |
| Oracle secret | Public; `uxc_peer` refuses it unless `UXC_ALLOW_ORACLE_SECRET=1` |
| once/jti | Enforced: Python `CapService.verify` + Rust `mint_once` / `MemoryNonceStore` (`once_jti_enforced: true`) |
| HTTP status | 200 / 401 unauthorized / 400 other Result errors / 500 encode failure — body still rules |

## Where to change things

| Need | Path |
|------|------|
| IR types | `rust/src/types.rs` |
| Cap crypto | `rust/src/cap.rs` |
| CXB | `rust/src/cxb.rs` |
| Dispatch (classic demo) | `rust/src/actions.rs` + `peer.rs` |
| Host / Cap machine | `python/src/ux_channel/cek/` (`CekHostCapService`) |
| Peer kernel (no DOM) | cek-runtime (SSoT) · JS `static/ux-peer-kernel.js` |
| EffectGraph (L7) | `python/src/ux_channel/cek/effects.py` + `after_cek_cut2` |
| Architecture law | `SPEC/architecture/` |
| HTTP surface | `rust/src/bin/uxc_peer.rs` |
| Conformance | `conformance/` |
| Invariants / structure | `SPEC/INVARIANTS.md`, `STRUCTURE.md` |
| Glossary (is / does / not) | `TERMINOLOGY.md` |
| Human story / diagrams | `HOW_IT_WORKS.md` |
| HTTP API / recipes | `REFERENCE.md` |
| FAQ | `FAQ.md` |
| Operators | `OPERATIONAL.md` |
| Automation policy | `AUTOMATION.md` |
| Roadmap (archive) | `docs/archive/ux-channel-roadmap.md` |
| Full Python host library | `python/src/ux_channel/` (see `python/README.md`) |
| Python concept map (regions, …) | `python/ONTOLOGY.md` |
| Python host permanence | `python/STRUCTURE.md` |
| Python application imports | `ux_channel.api` |
| Thin Python→Rust forward | `demos/python_forward/` |
| Design / arch overviews | package `__init__.py` + `PACKAGE_MAP` `package_docs` + `ARCHITECTURE.md` |
| Docs routing | `docs/INDEX.md` · `DOCS.md` |
