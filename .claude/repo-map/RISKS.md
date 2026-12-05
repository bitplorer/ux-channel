# ux-channel â€” RISKS

Verdicts: CONFIRMED = follows directly from the cited code; PLAUSIBLE = depends on external library behaviour or runtime wiring not verified here. Nothing was executed (no tests run).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/cek/*, python/src/ux_channel/host/*, python/src/ux_channel/redis_extra/__init__.py, python/src/ux_channel/transport/push.py, ux-compose/src/ux_compose/wire/boot.py -->
## Ranked risks (cross-process state first)
| # | Sev | Risk | Evidence | Verdict |
|---|---|---|---|---|
| 1 | high | once/jti caps are consumed in a per-process `MemoryOnceBackend` under default `cek=require`; the Redis nonce store is never passed, so a once-Cap replays once per worker | python/src/ux_channel/cek/runtime_host.py:186-192; python/src/ux_channel/cek/host_adapter.py:177-178; python/src/ux_channel/host/registry.py:1199, :1226-1227; python/src/ux_channel/host/factory.py:35 (Redis nonce built but unused) | CONFIRMED |
| 2 | high | No secret -> `ChannelConfig.development()` mints `dev-<random>` per process; Caps minted in the ui worker fail in the channel worker, and the visitor-cookie key (HMAC of the secret) differs per process, so each worker rejects the other's cookie | python/src/ux_channel/host/channel.py:361-362; python/src/ux_channel/host/config.py:389-392, :437-438; ux-compose/src/ux_compose/wire/boot.py:64-65. Only mitigation: serve-dev injects one secret (ux-compose/src/ux_compose/cli/serve_dev.py:124-125) | CONFIRMED |
| 3 | high | `REDIS_URL` in env but `config.redis_url` unset (any config not built by `from_env`, e.g. `development()`/`production()`): nonce/idempotency/push go to Redis (factory reads env) but `ch.state` stays `MemoryStateStore` (boot reads only arg/config; env `REDIS_URL` also disables File). Same silent Memory fallback if `RedisStateStore()` raises (log only, also in production) | python/src/ux_channel/host/factory.py:83; python/src/ux_channel/host/channel.py:369-370, :384-403; test pins the File skip: python/tests/state/test_file_store.py:212 | CONFIRMED |
| 4 | high | `RedisStateStore.update`/`edit` CAS: `WATCH` is issued on the shared client, `MULTI/EXEC` on a fresh `pipeline(True)` connection, so the watch likely does not guard the write (lost updates across workers); after 16 WatchErrors it falls back to plain get+set; `edit` CAS compares raw content (ABA possible, unlike Memory/File version seq) | python/src/ux_channel/redis_extra/__init__.py:592-610, :656-694, :570-581, :600 | PLAUSIBLE (redis-py client-level `watch` semantics; only fakeredis single-thread tests: python/tests/redis_store/test_redis_backends.py:182) |
| 5 | high | Region dependency graph `SsrState._subs` is per process and filled only when a region renders in that process; a channel worker that never painted returns no morph ops for dirty session keys unless `refresh=`/`feeds` were declared at import (root `session` never auto-feeds) | python/src/ux_channel/host/ssr_state.py:482, :516-521, :548-553, :712-717, :407-413; behaviour relied on by python/tests/state/test_state_production_brutal.py:196 | CONFIRMED |
| 6 | med | `stable_part` fallback key `id_{abs(hash(s)) % 10**12}` uses salted `str` hash: differs per process and per restart, so ui and channel worker address different store keys for keys/namespace parts made only of disallowed chars (e.g. non-ASCII ids); sanitizing also collides (`"a b"` == `"a_b"`) | python/src/ux_channel/host/ssr_state.py:158-165; used by namespace parts :376 and keys :497 | CONFIRMED |
| 7 | med | Push bus defaults to `MemoryPushBackend` per process; a publish in one worker never reaches SSE/WS subscribers on another unless Redis is wired; `live` topic `seq` counter is per process (duplicate / regressing seq across workers) | python/src/ux_channel/transport/push.py:104, :160-220; python/src/ux_channel/host/live.py:73-77, :127 | CONFIRMED (Redis path: python/src/ux_channel/host/factory.py:32-33) |
| 8 | med | `ClientPlane._pending` is one list per Channel, not per request: concurrent actions in one process can flush another visitor's queued `signal_set` ops into their Result; ops queued in one worker are lost in another | python/src/ux_channel/host/state_planes.py:140, :196-207, :297-302; python/src/ux_channel/host/state_api.py:111-113 | CONFIRMED |
| 9 | med | WS intents dispatch without `bind_request`; `auth_resolver` reads `_request_var` (unset/stale) -> no principal -> `expected_sub=None`, so the Cap subject is not checked against the caller over WS. Raw-ASGI path binds a headers-only object with no `.scope`, which ux-compose's resolver turns into no principal | python/src/ux_channel/asgi/fastapi.py:850-854 (vs :236); python/src/ux_channel/host/registry.py:505-512, :1197-1198; python/src/ux_channel/asgi/core.py:138; ux-compose/src/ux_compose/wire/boot.py:82-84 | PLAUSIBLE |
| 10 | med | `from_env`: `UX_CHANNEL_TRACE=1` enables tracing and is also read as the `flow` alias, giving `flow="1"`, which `validate()` rejects -> boot ValueError | python/src/ux_channel/host/config.py:471, :538-539, :228-229 | CONFIRMED |
| 11 | med | CI runs only tests/gate + tests/core (+4 security files); tests/state, tests/redis_store, tests/asgi, tests/regions, most tests/security never run in CI, so per-visitor state, NoSessionSubject 401 (#84), expiry, File/Redis stores are not CI-gated | verify.sh:39; Makefile:48; .github/workflows/ci.yml:36-39, :57-60; python/pyproject.toml:125 | CONFIRMED |
| 12 | med | Per-process rate limiters stay in-memory even with Redis: IP limiter in `mount_channel` and the registry limiter from config; effective limit = N x configured per worker | python/src/ux_channel/asgi/fastapi.py:141-145; python/src/ux_channel/host/registry.py:302-307; python/src/ux_channel/asgi/starlette.py:70 | CONFIRMED |
| 13 | low | Expiry sweep only runs inside `expire()` (session writes): idle store never sweeps; File sweep counter is per process; Memory sweep is O(n) under the store lock; write-then-expire is two calls (crash leaves no TTL) | python/src/ux_channel/host/stores.py:170-180, :431-436; python/src/ux_channel/host/ssr_state.py:244-246 | CONFIRMED |
| 14 | low | MCP session store silently falls back to Memory on Redis error; process-wide singleton ignores later `redis_url` | python/src/ux_channel/mcp/sessions.py:269-293 | CONFIRMED |
| 15 | low | HTML-accept action path returns 422 for every failure, masking 401 `unauthorized` (incl. NoSessionSubject) | python/src/ux_channel/asgi/fastapi.py:265-268 | CONFIRMED |
| 16 | low | FileStateStore: one sqlite connection per process serialized by an RLock (`check_same_thread=False`) â€” all threads queue; WAL on network/SMB shares is unsafe; 8 s busy timeout surfaces as `sqlite3.OperationalError` | python/src/ux_channel/host/stores.py:348-356, :395-410 | CONFIRMED (code) / PLAUSIBLE (FS behaviour) |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/**/*.py (module-level and per-Channel state) -->
## Per-process in-memory state (ui worker vs channel worker as separate processes)
Assumes serve-dev split: ui worker = page GET + `reading_as`; channel worker = actions/WS/SSE (ux-compose/src/ux_compose/cli/serve_dev.py:114-126).
| State | Where | Scope | Correct when split? |
|---|---|---|---|
| `MemoryStateStore` (`ch.state` default) | python/src/ux_channel/host/stores.py:135-150; python/src/ux_channel/host/channel.py:295 | per Channel | NO â€” ui paints defaults; OK only with File/Redis |
| `FileStateStore` | python/src/ux_channel/host/stores.py:331-393 | shared sqlite file | YES (BEGIN IMMEDIATE, shared `kv_seq`, wall-clock `exp`) |
| `RedisStateStore` | python/src/ux_channel/redis_extra/__init__.py:499-540 | shared | YES for get/set/expire; RMW see risk 4 |
| cek Host once backend | python/src/ux_channel/cek/runtime_host.py:186-192 | per process | YES if one channel worker; NO with >1 action workers (risk 1) |
| `MemoryNonceStore` / `MemoryIdempotencyStore` defaults | python/src/ux_channel/host/factory.py:100-103; python/src/ux_channel/devtools/enterprise.py:150-153 | per registry | YES with one action worker; NO with several |
| Dev random secret | python/src/ux_channel/host/config.py:392 | per process | NO (risk 2) |
| `SsrState._subs` dependency graph | python/src/ux_channel/host/ssr_state.py:482 | per Channel | NO for paint-learned deps (risk 5); YES for declared `refresh=`/`feeds` |
| `SsrState._vars` cell registry | python/src/ux_channel/host/ssr_state.py:483 | per Channel | YES (declarations repeat at import) |
| `_reader`, `_verified`, `_dirty_keys`, `_current_region`, `_defer_done`, `_request_var`, `_principal_override` | python/src/ux_channel/host/ssr_state.py:77, :119-127; python/src/ux_channel/host/context.py:107; python/src/ux_channel/host/registry.py:463, :506 | ContextVar (per task) | YES (request-scoped; copied into worker threads at registry.py:1161, :1601) |
| `ClientPlane._pending` | python/src/ux_channel/host/state_planes.py:140 | per Channel, shared across requests | NO (risk 8) |
| Push bus `_bus` / `_owners`, `MemoryPushBackend` | python/src/ux_channel/transport/push.py:104, :160-161 | process singleton | NO without Redis (risk 7) |
| `LivePlane._seq`, `_bindings` | python/src/ux_channel/host/live.py:32-34, :73-77 | per Channel | `_seq` NO; `_bindings` YES if bound at import |
| Rate limiters (IP, registry, RTC) | python/src/ux_channel/asgi/fastapi.py:145; python/src/ux_channel/host/registry.py:303; python/src/ux_channel/realtime/webrtc.py:491-515 | per process | degraded (limit x N) |
| WS limiter `_limiter` | python/src/ux_channel/transport/ws_limits.py:33-39, :101 | per process unless redis_url | YES with Redis; else degraded |
| RTC store `_STORE` (MemoryRtcStore) | python/src/ux_channel/realtime/webrtc.py:599-665 | process singleton unless REDIS_URL | NO for peers on different workers |
| MCP sessions `_store` | python/src/ux_channel/mcp/sessions.py:266-293 | process singleton | NO without Redis |
| Ticket revocation `_list` | python/src/ux_channel/devtools/ticket_revoke.py:75, :147-155 | process singleton | NO without Redis (python/src/ux_channel/host/factory.py:213-221) |
| Trace / DxLog / audit / forensics / intent log / security events / metrics | python/src/ux_channel/devtools/trace.py:347; python/src/ux_channel/devtools/log.py:203; python/src/ux_channel/devtools/enterprise.py:155; python/src/ux_channel/devtools/forensics.py:128; python/src/ux_channel/devtools/intent_log.py:146; python/src/ux_channel/security/security_events.py:114 | per process | partial views only (observability) |
| Pure caches (codec cache, wire plugins, ux-dom CompileCache, scaffold lru_cache, bridge registries, verticals) | python/src/ux_channel/wire/core.py:346, :587; python/src/ux_channel_ux_dom/perf.py:108; python/src/ux_channel/scaffold/create.py:440; python/src/ux_channel/bridge/bridge_contract.py:251; python/src/ux_channel/mcp/verticals.py:68 | per process | YES (derived / static) |

<!-- mapped: 97e5e7b | paths: AGENTS.md, SPEC/architecture/ADR/*, python/src/ux_channel/**, ux-compose/src/ux_compose/cli/* -->
## Doc / code drift
| Doc says | Code does | Cite |
|---|---|---|
| once/jti enforced by `CapService.verify` + nonce stores | under cek=require, Host per-process `MemoryOnceBackend`; Channel `nonce_store` not consumed | AGENTS.md:108 vs python/src/ux_channel/host/registry.py:1226-1227 |
| ADR 0006: reject once Caps if nonce store unavailable | no durable once store consulted in default mode | SPEC/architecture/ADR/0006-once-jti-fail-closed.md:4 vs python/src/ux_channel/cek/runtime_host.py:192 |
| HTTP status "400 other Result errors" | unknown codes -> 422; validation 422; HTML path always 422 | AGENTS.md:109 vs python/src/ux_channel/protocol/error_map.py:43; python/src/ux_channel/asgi/fastapi.py:267 |
| `/ux-channel/action` is JSON only | form-urlencoded / multipart accepted; SSE and HTML responses exist | AGENTS.md:103 vs python/src/ux_channel/asgi/fastapi.py:183-201, :242-268 |
| stores: expired keys "deleted by a sweep" | sweep only on `expire()` calls | python/src/ux_channel/host/stores.py:16-19 vs :170-180 |
| config comment: "replace with Redis backend for multi-worker" rate limit | memory limiter always added; Redis limiter is additive | python/src/ux_channel/host/config.py:91 vs python/src/ux_channel/host/registry.py:302-307; python/src/ux_channel/host/factory.py:171-174 |
| ADRs referenced as "ADR 0002/0005/0010" | live in SPEC/architecture/ADR; docs/adr holds only 001 (two ADR trees) | python/src/ux_channel/host/config.py:201, :206; docs/adr/001-design-choices.md |
| ux-compose: secret ">=16 chars" | ux-channel production requires >=32 | ux-compose/src/ux_compose/cli/deploy.py:82, :159 vs python/src/ux_channel/host/config.py:249-254 |
| Channel docstring: production should pass redis-backed store | boot falls back to Memory silently (logged) | python/src/ux_channel/host/channel.py:294, :389-392 |

<!-- mapped: 97e5e7b | paths: python/tests/**, verify.sh, .github/workflows/ci.yml -->
## Untested / weakly tested
- Not in CI at all: python/tests/state/*, python/tests/redis_store/*, python/tests/asgi/*, python/tests/regions/*, python/tests/webrtc/*, python/tests/agents/*, most python/tests/security/* (verify.sh:39; Makefile:48).
- No test for: WS-intent principal binding (python/src/ux_channel/asgi/fastapi.py:850-854); `stable_part` hash fallback across processes (python/src/ux_channel/host/ssr_state.py:163); `from_env` TRACE/flow alias (python/src/ux_channel/host/config.py:538); Redis CAS under real concurrency (fakeredis only, python/pyproject.toml:113); once-cap replay across two registries sharing Redis; cross-process `_subs` refresh; `ClientPlane` concurrency.
- Windows: CI is ubuntu-only (.github/workflows/ci.yml:12, :46, :64, :103); `verify.sh`/`startup-peer.sh` need POSIX sh; Makefile calls `python3` (Makefile:24-60).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/**/*.py, AGENTS.md -->
## Dead code / leftovers / TODO
- Only marker: `shortcut:` write-then-expire (python/src/ux_channel/host/ssr_state.py:244). No TODO/FIXME in python/src.
- Leftovers named by law: `components/` kit, `render/response.py` clone, lab `uxchannel create-app` (AGENTS.md:79-81).
- `RedisStateStore` implements a partial StateStore: no `keys`, `clear`, `edit_retry`, `_snapshot`; unused `import json` in methods; `default_ttl_s` never set by boot (python/src/ux_channel/redis_extra/__init__.py:509-709; python/src/ux_channel/host/channel.py:388).
- `NullStateStore` lacks `expire` (session TTL silently skipped) (python/src/ux_channel/host/stores.py:592-628; python/src/ux_channel/host/ssr_state.py:532-534).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/config.py, python/src/ux_channel/asgi/fastapi.py, python/src/ux_channel/host/ssr_state.py -->
## Security smells
- `development()` defaults: expose internal errors, trace HTTP with payload capture, no X-Channel header, push without auth, RTC without ticket/origin (python/src/ux_channel/host/config.py:393-408); `from_env` with `UX_CHANNEL_ENV=development` and no secret silently uses all of these (python/src/ux_channel/host/config.py:437-438).
- `trace_capture_payloads` defaults True; prod only warns (python/src/ux_channel/host/config.py:119, :264-268).
- MCP session mint takes `sub` from body/header (agent_token gated) (python/src/ux_channel/asgi/fastapi.py:1116-1156); `/rtc/ice` takes `sub` from query (ticket gated) (python/src/ux_channel/asgi/fastapi.py:1270).
- Session subject is inserted into the store key unsanitized (`ui.@<subject>/<key>`); safe only because keys forbid "/" (python/src/ux_channel/host/ssr_state.py:498-508).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/stores.py, python/src/ux_channel/scaffold/create.py -->
## OS-portability hazards
- No fcntl / signal / fork usage in python/src (grep). `Path.chmod(| 0o111)` is a no-op on Windows (python/src/ux_channel/scaffold/create.py:117).
- sqlite WAL + `busy_timeout=8000`: needs local disk; `-wal`/`-shm` files can stay locked on Windows if a process dies; `close()` checkpoints TRUNCATE (python/src/ux_channel/host/stores.py:355-356, :575-589).
- File expiry uses `time.time()` (wall clock) vs Memory `time.monotonic()`; clock jumps expire or extend File sessions (python/src/ux_channel/host/stores.py:174, :426).
