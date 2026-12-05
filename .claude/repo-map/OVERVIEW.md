# ux-channel — OVERVIEW

<!-- mapped: 97e5e7b | paths: AGENTS.md, python/pyproject.toml, python/src/ux_channel/__init__.py -->
## Purpose
- Server-driven-UI protocol + Python host: `Intent {action,args,cap}` -> handler -> `Result {ok, ops[], error}` (AGENTS.md:28-33; python/pyproject.toml:4).
- Owns Intent/Result/Cap/wire/peers/Cap Host + StateStore protocol (Memory / File sqlite / Redis); must NOT own HTML/CSS (AGENTS.md:18, AGENTS.md:65).
- Package version 0.1.2 (python/pyproject.toml:3); PyPI `ux-channel`, import `ux_channel`, CLI `uxchannel` (python/src/ux_channel/__init__.py:1-3).

<!-- mapped: 97e5e7b | paths: python/pyproject.toml, rust/src/*, conformance/*, SPEC/* -->
## Stack
| Part | What | Cite |
|---|---|---|
| Python host lib | Python >=3.14 only | python/pyproject.toml:45 |
| Required deps | itsdangerous, cek-host>=0.2.0, cek-surface>=0.2.0, html5lib<2 | python/pyproject.toml:46-64 |
| Optional extras | asgi/fastapi, starlette, redis, speed/serde (orjson), pydantic, otel, full | python/pyproject.toml:66-96 |
| Cap machine | cek-runtime Host (default `cek="require"`) | python/src/ux_channel/host/config.py:206-209; python/src/ux_channel/cek/runtime_host.py:186-192 |
| Rust peer | IR types, cap crypto, CXB, `uxc_peer`, `uxc_check` | AGENTS.md:115-123; verify.sh:43-46 |
| Law | SPEC/ (capability.md, intent-result-ops.md, INVARIANTS.md, ADRs in SPEC/architecture/ADR) | AGENTS.md:122-125 |
| Conformance | conformance/vectors + harness + expected CXB | verify.sh:29-33 |
| Browser client | static/ux-channel.js (+min), peer kernel JS, bridge JS | python/pyproject.toml:36 (packaged static) |

<!-- mapped: 97e5e7b | paths: python/pyproject.toml, python/src/ux_channel/__main__.py, python/src/ux_channel/devtools/cli.py, python/src/ux_channel/asgi/fastapi.py, python/src/ux_channel/host/channel.py -->
## Entry points
| Entry | Target | Cite |
|---|---|---|
| CLI `uxchannel` | `ux_channel.devtools.cli:main` | python/pyproject.toml:116-117; python/src/ux_channel/devtools/cli.py:685 |
| `python -m ux_channel` | same main | python/src/ux_channel/__main__.py |
| CLI subcommands | info, check, new, scaffold-check, doctor, explain, dx, templates, recipe, help-topic | python/src/ux_channel/devtools/cli.py:714-838 |
| App bootstrap | `Channel.boot(app, config=..., redis_url=..., state=...)` | python/src/ux_channel/host/channel.py:339-461 |
| Lower-level | `create_channel(...)` -> (ActionRegistry, PluginHub) | python/src/ux_channel/host/factory.py:43-61 |
| HTTP mount | `mount_channel(app, registry, path="/ux-channel")` (FastAPI) | python/src/ux_channel/asgi/fastapi.py:102 |
| Starlette mount | `channel_routes` / `mount_channel` | python/src/ux_channel/asgi/starlette.py:54, :212 |
| Raw ASGI | `handle_action_asgi` | python/src/ux_channel/asgi/core.py:50 |
| Rust peer HTTP | `rust/src/bin/uxc_peer.rs` | AGENTS.md:123 |

<!-- mapped: 97e5e7b | paths: Makefile, verify.sh, .github/workflows/ci.yml, python/pyproject.toml -->
## Build / test / lint
| Command | Does | Cite |
|---|---|---|
| `make verify` / `./verify.sh` | health + layout + longevity + JSON/CXB vectors + pytest gate+core + cargo test + uxc_check | Makefile:41-42; verify.sh:21-46 |
| `make verify-http` / `./verify.sh --http` | + live peer, python forward, cross-mint | Makefile:44-45; verify.sh:48-59 |
| `make verify-sec` | pentest + hardening + morph policy + prod memory stores | Makefile:47-48 |
| `make test-python-gate` | pytest tests/gate tests/core | Makefile:53-54 |
| `make test-python-host` | pytest tests/regions tests/state tests/core | Makefile:56-57 |
| `make test-python` | full python/tests | Makefile:59-60 |
| `make test-rust` | cargo test --lib --tests | Makefile:50-51 |
| `make regen` / `sync-map` / `layout` | regenerate catalog + PACKAGE_MAP / check freshness | Makefile:26-33 |
| `make cxb-regen` | rebuild conformance/expected/cxb | Makefile:38-39 |
| pytest default testpaths | tests/gate, tests/core only | python/pyproject.toml:125 |
| Lint config (not in CI) | ruff (E,F,I,UP,B; py314; 88 cols), mypy py3.14, black | python/pyproject.toml:132-143, :99-101 |
| CI jobs (ubuntu only) | verify (verify.sh + --http), verify-sec, keep-value chromium, chrome payloads | .github/workflows/ci.yml:10-129 |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/*/__init__.py, python/src/ux_channel_ux_dom/__init__.py -->
## Modules (python/src)
| Package | Layer | One line | Cite |
|---|---|---|---|
| protocol | L1 | IR types (Intent/Result/ErrorObject), ops builders, Cap, error->HTTP map | python/src/ux_channel/protocol/types.py:62, :120; python/src/ux_channel/protocol/error_map.py:19 |
| host | L2 | Channel facade, ActionRegistry dispatch, regions, outcomes, stores, ssr_state, config, factory | python/src/ux_channel/host/channel.py:217; python/src/ux_channel/host/registry.py:465 |
| render | L2 | HTML safety, morph IR/policy, control attrs, demo kit | python/src/ux_channel/render/__init__.py:40 |
| security | L2/L3 | CSRF header, limits, attenuation, rate limiters, policy, security events | python/src/ux_channel/security/ratelimit.py:33; python/src/ux_channel/security/host_csrf.py:43 |
| api | L2 | curated re-exports for product code | python/src/ux_channel/api/__init__.py:60 |
| asgi | L3 | FastAPI / Starlette / raw ASGI mounting | python/src/ux_channel/asgi/fastapi.py:102 |
| wire | L3 | encode/decode Intent/Result (JSON, CXB), negotiation, codec plugins | python/src/ux_channel/wire/core.py:346, :587 |
| transport | L3 | push bus (SSE/WS), batch, streams, outbox, ws limits, intent sync | python/src/ux_channel/transport/push.py:99 |
| foundations | L3 | quantity, provenance, io_channel primitives | python/src/ux_channel/foundations/quantity.py |
| cek | adapter | Channel over cek-runtime Host: mint/verify/once, effects, project | python/src/ux_channel/cek/host_adapter.py:71 |
| enhance | L4 | additive envelopes: handshake, continuations, recorder, delta | AGENTS.md:76 |
| ops | — | Wave-A structured Op algebra (not protocol.ops) | AGENTS.md:76 |
| realtime | L4 | WebRTC signaling, SFU (LiveKit), WHIP/WHEP, TURN | python/src/ux_channel/realtime/webrtc.py:173 |
| bridge / bridges | L4 | widget contracts/runtime / preset data for npm widgets | python/src/ux_channel/bridge/plugins.py:224 |
| mcp | L4 | MCP tools/resources/sessions over the registry | python/src/ux_channel/mcp/sessions.py:91 |
| agent_runtime | L4 | non-human tool callers (runner, peer, policy, audit) | python/src/ux_channel/agent_runtime/runner.py:329 |
| workplace | L4 | policy-shaped room (mesh, tickets) | python/src/ux_channel/workplace/room.py |
| io_adapters | L4 | lab DUT, lights, scanner helpers | python/src/ux_channel/io_adapters/lab_dut.py |
| redis_extra | L4 | Redis nonce/idempotency/rate/push/state/rtc/intent-log backends | python/src/ux_channel/redis_extra/__init__.py:25-1156 |
| components | leftover | ChannelComponent kit (teaching leftover; not product) | AGENTS.md:81 |
| devtools | L5 | CLI, doctor, audit, trace, inspect, dashboard, otel, agents facade | python/src/ux_channel/devtools/cli.py:685 |
| scaffold | L5 | lab FastAPI create-app + `region` CLI (leftover door) | AGENTS.md:75, :80 |
| catalog | L5 | generated navigator catalog.json (never hand-edit) | AGENTS.md:47 |
| static | L5 | shipped JS client assets | python/pyproject.toml:36 |
| ux_channel_ux_dom | glue | optional ux-dom interop (control, csrf, morph, perf, tree) | python/src/ux_channel_ux_dom/__init__.py:1-22 |

<!-- mapped: 97e5e7b | paths: AGENTS.md, docs/adr/*, SPEC/architecture/ADR/* -->
## Laws
| Law | Cite |
|---|---|
| Layer hard cut: ux-dom owns HTML; channel owns Intent/Result/Cap/wire/StateStore; behavior/motion/compose own their slices | AGENTS.md:15-21 |
| One IR, JSON floor, Caps authorize, transports only deliver | AGENTS.md:28-33 |
| No parallel RPC style; no sixth product; regions return caller HTML | AGENTS.md:23-24, :55 |
| CXB/trace/surface-hello not required for interop | AGENTS.md:56 |
| Cap tags / CXB tags append-only | AGENTS.md:57 |
| Public Python surface frozen (PUBLIC_API_FREEZE.md); `__init__` export lists are hand design | AGENTS.md:48, :58 |
| Never hand-edit catalog.json / PACKAGE_MAP modules | AGENTS.md:47 |
| No forbidden packages (zones, day1, paint, shims); no Channel `transition.*` | AGENTS.md:64-65 |
| Cap required; present cap must verify even for open actions | AGENTS.md:101-102 |
| HTTP status: 200 / 401 / 400 / 500 (body rules) — see drift in RISKS | AGENTS.md:109 |
| ADR 001: Intent->Result; caps over args; sorted compact JSON args_hash; root = app surface only | docs/adr/001-design-choices.md:18-29 |
| ADR 0001 Cap is the only truth edge (trace/proof never authorize) | SPEC/architecture/ADR/0001-cap-only-truth.md:6-7 |
| ADR 0002 classic ops are permanent floor | SPEC/architecture/ADR/0002-classic-floor.md:3-4 |
| ADR 0003 peer kernel has no DOM | SPEC/architecture/ADR/0003-peer-kernel-no-dom.md:3-4 |
| ADR 0005 safe features auto-negotiated (effects/proofs/flow auto) | SPEC/architecture/ADR/0005-default-opt-in.md:3-4 |
| ADR 0006 once/jti fail closed; reject once Caps if nonce store unavailable | SPEC/architecture/ADR/0006-once-jti-fail-closed.md:3-4 |
| ADR 0007 trace is correlation only | SPEC/architecture/ADR/0007-flow-correlation-only.md:3-5 |
| ADR 0008-0011 Cap machine = cek-runtime Host only (default `cek=require`) | SPEC/architecture/ADR/0011-delete-parallel-arch-kernel-cut4.md:22-23 |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/asgi/fastapi.py, python/src/ux_channel/host/registry.py, python/src/ux_channel/host/channel.py, python/src/ux_channel/host/ssr_state.py, python/src/ux_channel/host/stores.py, python/src/ux_channel/cek/* -->
## ARCHITECTURE
```
 browser (static/ux-channel.js)        agent / MCP / Rust peer
        |  POST {path}/action (JSON|form)  WS {path}/ws  SSE {path}/push/{topic}
        v
 +---------------- L3 asgi ------------------------------------------+
 | fastapi.mount_channel: preflight (origin, X-Channel, size, IP RL) |
 | Intent.from_dict -> registry.bind_request(req) -> async_dispatch  |
 +-------------------------------|-----------------------------------+
                                 v
 +---------------- L2 host: ActionRegistry --------------------------+
 | _resolve_principal (auth_resolver | principal=)                   |
 | _prepare: cap verify via registry._caps = CekHostCapService ------+--> cek_host.Host
 |   (expected_sub = principal.id; once -> Host MemoryOnceBackend)   |    (per-process once)
 | before hooks (rate limit, policy, idempotency claim)              |
 | ctx = ActionContext(verified=VerifiedContext)                     |
 | _verified ContextVar set -> handler(...) -> _encode -> _finalize  |
 +------|----------------------------|-------------------------------+
        v                            v
  Channel facade (ch.*)        Result{ok,ops,error,meta} -> http_status_for -> JSON
  ch.draft (DraftBag) --------> ch.state : StateStore
  state(ch)/ssr_state(ch)            |  Memory (default, per process)
   session key ui.@<sub>/<key>       |  FileStateStore sqlite (UXCOMPOSE_STATE_STORE)
   shared  key ui.<key>              |  RedisStateStore (redis_url / config.redis_url)
  ch.live.publish -> PushBus (Memory | Redis pub/sub) -> SSE/WS subscribers
  regions (RegionBook) -> caller-supplied HTML -> morph ops
```
- Facade public verbs: boot, on, region, control, runtime, draft, done, fail, mint, media, bridge, config, path (python/src/ux_channel/host/channel.py:187-201).
- L4 planes (webrtc/media/bridge) attach lazily on first attribute access (python/src/ux_channel/host/channel.py:318-335).
- Boot also attaches regions, enterprise (nonce/idempotency memory defaults), outcomes, document, live, agents, audit, inspect, enhance (python/src/ux_channel/host/channel.py:297-310, :404-460; python/src/ux_channel/devtools/enterprise.py:144-153).
- In the ux-compose stack the Channel is used from two processes in serve-dev: a ui worker (page GETs, `reading_as`) and a channel worker (actions); they share one secret and one sqlite file (ux-compose/src/ux_compose/cli/serve_dev.py:114-126; ux-compose/src/ux_compose/cli/serve_state.py:21).
