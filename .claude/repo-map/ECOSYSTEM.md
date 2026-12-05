# ux-* ecosystem map

<!-- mapped: 97e5e7b | paths: python/pyproject.toml, ../ux-compose/pyproject.toml@3c4befa, ../ux-behavior@20907fb, ../ux-motion@738c9ba, ../ux-valio@a2f6fab, gh:bitplorer/* -->

Origin/main heads at mapping time: ux-channel `97e5e7b`, ux-behavior `20907fb`, ux-motion `738c9ba`,
ux-valio `a2f6fab`, ux-compose `3c4befa`, ux-dom `23dcbe1` (remote, not cloned).
Per-repo maps: `.claude/repo-map/` on branch `docs/repo-map` of ux-channel, ux-behavior, ux-motion, ux-valio.

## Dependency graph

<!-- mapped: 97e5e7b | paths: */pyproject.toml, ux-compose/src/** -->

```
                        ux-compose  (composition root, CLI uxcompose)
             hard pins: pyproject.toml:24-27
        +-----------+-----------+-------------+
        v           v           v             v
   ux-behavior   ux-motion   ux-channel    ux-dom @23dcbe1
   @f12321f      @bbe7d73    @97e5e7b      (render layer, no ux-* deps)
   (2 behind)    (15 behind) (= main)          ^   ^
        |  optional extra      |  lazy imports  |   |
        +--ux-channel>=0.1 --->+---------------->+   |
        |  (unpinned)              ux_dom peer       |
        |                                            |
        +.. wire-format only: transition.* ops ..> ux-motion
                                   ux-motion --[ux-dom] extra @23dcbe1 ----+

   ux-valio  (validators + native wheel)  -- no ux-* deps, no ux-* dependents
```

| Edge | Kind | Pin | Evidence |
|---|---|---|---|
| ux-compose -> ux-dom | hard | `23dcbe1` (= ux-dom main) | ux-compose/pyproject.toml:24 |
| ux-compose -> ux-channel | hard, `#subdirectory=python` | `97e5e7b` (= main, 0 behind) | ux-compose/pyproject.toml:25 |
| ux-compose -> ux-behavior | hard | `f12321f` (2 behind; predates #24 per-visitor RefState fix) | ux-compose/pyproject.toml:26 |
| ux-compose -> ux-motion | hard | `bbe7d73` (15 behind) | ux-compose/pyproject.toml:27 |
| ux-behavior -> ux-channel | optional extra `channel` | `>=0.1`, unpinned | ux-behavior/pyproject.toml:26 |
| ux-motion -> ux-dom | optional extra `ux-dom` | `23dcbe1` | ux-motion/pyproject.toml:33 (runtime deps empty, :29) |
| ux-motion -> ux-channel | none (keyword only) | - | ux-motion/pyproject.toml:17 is in `keywords` |
| ux-channel -> ux-dom | undeclared peer, lazy import | - | python/pyproject.toml:48; python/src/ux_channel/render/html_safe.py:61,80; render/response.py:23 |
| ux-valio -> any ux-* | none | - | ux-valio map API.md |

Note: `"ux-dom"`, `"ux-channel"` at python/pyproject.toml:16-17 are `keywords`, not dependencies.

## Concern ownership

<!-- mapped: 97e5e7b | paths: */README.md, */AGENTS.md -->

| Repo | Owns | Does not own |
|---|---|---|
| ux-dom | HTML tree, Document shell, page discovery, HTMX/Alpine/XElement runtimes (ux-dom README) | Intent, Caps, Result ops, state machines, motion IR |
| ux-channel | Intent -> Action -> Result(ops), Cap mint/verify (cek), session state stores, push/SSE/WS, HTTP routes (`python/src/ux_channel/asgi/fastapi.py:150-237`) | visitor cookie (lives in ux-compose), components |
| ux-behavior | components, `@action`, MorphState/RefState planes, op stamping; `wire/` bridges to Channel (`src/ux_behavior/wire/attach.py:194-374`) | transport, auth |
| ux-motion | motion IR, `transition.*` ops, JS player (`ux_motion/scripts/ux-motion-player.js`) | routes, channel ops registration |
| ux-valio | field descriptors + validators, named identity facades, Rust fast path | anything wire or UI |
| ux-compose | composition root, boot, visitor identity `uxc_visitor` (`ux-compose/src/ux_compose/visitor.py:29-30`), serve-dev multi-worker, deploy CLI | library internals |

## Cross-repo contracts (symbols imported across repos, at origin/main)

<!-- mapped: 97e5e7b | paths: ux-behavior/src/**, ux-compose/src/** -->

| Consumer | Provider | Symbols | Sites |
|---|---|---|---|
| ux-behavior | ux-channel | `ActionError`, `ChannelConfig`, `CapService`, `Channel` | src/ux_behavior/wire/attach.py:35,105,152,223 |
| ux-behavior | ux-channel | `host.context.current_verified`, `state`, `host.ssr_state` | src/ux_behavior/wire/channel_planes.py:16,78,79 |
| ux-behavior | ux-channel | `protocol.ops.dispatch` | src/ux_behavior/wire/events.py:25 |
| ux-behavior | ux-motion | wire format only: op names `transition.*` and plan html targets | src/ux_behavior/wire/compose.py:97-98 |
| ux-compose | ux-channel | `Principal`, `host.ssr_state.reading_as` | src/ux_compose/wire/boot.py:77-78 |
| ux-compose | ux-channel | `Channel`, `ChannelConfig` | src/ux_compose/wire/boot.py:127 |
| ux-compose | ux-channel | `Principal`, `protocol.types.Intent` | src/ux_compose/wire/caps.py:175,275,314 |
| ux-compose | ux-channel | `cek.host_adapter.apply_host_adapter` | src/ux_compose/wire/cek.py:86 |
| ux-compose | ux-channel | `channel.config.secret` (visitor HMAC key derivation) | src/ux_compose/wire/boot.py:59-65 |
| ux-compose | ux-behavior | `Behavior` | src/ux_compose/app.py:85, component.py:22 |
| ux-compose | ux-behavior | `bind`, `notify`, `update`, `ops.Op` | src/ux_compose/helpers.py:15-16 |
| ux-compose | ux-behavior | `wire.attach_secret_problem`, `wire.debug_requests_dev` | src/ux_compose/doctor.py:408,579; scaffold.py:123 |
| ux-compose | ux-behavior | private: `behavior._wire` set directly (skips plane install), `_ux_behavior_action`, `_ux_behavior_caps` | src/ux_compose/wire/boot.py:40-45,141-144 (see ux-behavior RISKS.md) |
| ux-compose | ux-motion | `scene`, `fade`, `rise`, `slide`, `tokens` | src/ux_compose/__init__.py:40; author.py:14; components/overlay.py:104 |
| ux-compose | ux-motion | `Motion`, `MotionChannel` | src/ux_compose/wire/boot.py:203 |
| ux-channel | ux-dom | `dom.src.utils.escape`, `response.serialize.{is_html_renderable,to_html_bytes}` | python/src/ux_channel/render/html_safe.py:61,80; render/response.py:23 |
| nobody | ux-valio | - | grep of ux-channel, ux-behavior, ux-motion, ux-compose src: no hits |

Isolation law in practice: ux-compose imports ux_channel only under `src/ux_compose/wire/` (comments `# Isolation: only here`); ux-behavior imports ux_channel only under `src/ux_behavior/wire/`.

## Contract hazards

<!-- mapped: 97e5e7b | paths: as cited -->

- Pin skew: ux-compose runs ux-behavior `f12321f`, which lacks #24 (RefState per visitor via the session plane); the fix on ux-behavior main is not in the composed app (ux-compose/pyproject.toml:26).
- ux-behavior's ux-channel extra is unpinned (`>=0.1`, ux-behavior/pyproject.toml:26) while it imports internal modules (`host.context`, `host.ssr_state`), not only top-level exports.
- Secret coupling: the visitor cookie key is derived from `channel.config.secret` (ux-compose/src/ux_compose/wire/boot.py:59-65); with no secret, ux-channel generates a per-process random one (python/src/ux_channel/host/config.py:392), so ui and channel workers disagree unless one `UX_CHANNEL_SECRET` is injected (ux-compose/src/ux_compose/cli/serve_dev.py:124-125).
- Secret length: ux-compose deploy accepts 16 chars, ux-channel production requires 32 (ux-compose/src/ux_compose/cli/deploy.py:82 vs python/src/ux_channel/host/config.py:249).
- ux-motion `transition.*` op names are matched by string in ux-behavior (src/ux_behavior/wire/compose.py:97-98) with no shared constant or test across repos.

## All ux-* repos in the org

<!-- mapped: 97e5e7b | paths: gh api repos/bitplorer/<name> (README.md, pyproject.toml, AGENTS.md) -->

| Repo | Tier | Status | Role | Deps on core 5 |
|---|---|---|---|---|
| ux-compose | core | active | composition root + `uxcompose` CLI | hard pins on dom, channel, behavior, motion (pyproject.toml:24-27) |
| ux-channel | core | active | Intent/Cap/Result transport, state stores | ux-dom as lazy peer only |
| ux-behavior | core | active | components, actions, state planes | ux-channel optional `>=0.1` |
| ux-motion | core | active | motion IR + JS player | ux-dom optional @23dcbe1 |
| ux-dom | core | active (head = pinned `23dcbe1`) | render layer: tree -> HTML, Document, uxdom CLI | none |
| ux-valio | satellite | active | validators; no ux-* deps and no ux-* dependents | none |
| ux-space | satellite | active (pushed 2026-12-03) | server-authored space graphs, Cap-gated `apply`, Three.js/canvas peers | ux-channel pinned `c3fe7c5` (pyproject.toml:34), 10 commits behind ux-channel main |
| ux-fnbase | satellite | dormant (last push 2026-08-24) | function database: pure queries/mutations, read-set invalidation, live subscriptions | none declared |
| ux-demo | satellite | stub (README only, last push 2026-10-18) | demo shop on ux-compose + ux-dom; replaces archived "harbor" | none yet |
| ux-rtc | planned (channel shrink) | empty repo, created 2026-12-02 | Cap-gated WebRTC signaling, TURN/SFU tokens | none yet |
| ux-agents | planned (channel shrink) | empty repo, created 2026-12-02 | Cap-gated MCP tools over ux-compose actions | none yet |
| ux-bridges | planned (channel shrink) | empty repo, created 2026-12-02 | preset bridges to external JS libraries | none yet |
| ux-components | planned (channel shrink) | empty repo, created 2026-12-02 | server-rendered UI components | none yet |
| ux-surface | legacy | archived; README says "Retired", superseded by ux-compose / `uxcompose` | shells, partials, commands, `reply(*effects)` over dom + channel | optional `ux-dom>=0.1`, `ux-channel>=0.1` (pyproject.toml:31-33) |
