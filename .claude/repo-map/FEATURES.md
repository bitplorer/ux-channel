# ux-channel — FEATURES

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/**, python/tests/** -->
## Feature -> files -> tests
| Feature | Source | Tests | In CI gate? |
|---|---|---|---|
| Intent/Result IR + ops builders | python/src/ux_channel/protocol/types.py:62-154; python/src/ux_channel/protocol/ops.py:30-282 | python/tests/core/test_result_encode.py, test_public_api.py | yes (core) |
| Error code -> HTTP status | python/src/ux_channel/protocol/error_map.py:19-102 | python/tests/core/test_error_map.py; python/tests/asgi/test_batch_error_code_mapping.py | core yes; asgi no |
| Action registry dispatch (sync/async, hooks, timeouts) | python/src/ux_channel/host/registry.py:465-503, :1395-1503, :1579-1696 | python/tests/core/test_registry.py, test_bugfix_dispatch_async_principal.py; python/tests/integration/test_channel_dispatch.py | core yes |
| Caps (mint/verify/once/subject) via cek Host | python/src/ux_channel/cek/host_adapter.py:71-179; python/src/ux_channel/cek/runtime_host.py:170-213; python/src/ux_channel/host/registry.py:1189-1232 | python/tests/gate/test_cap_properties.py, test_cek_runtime_host.py, test_cek_adapt.py; python/tests/security/test_cap_subject_principal.py | gate yes; security partly (verify-sec subset only) |
| VerifiedContext / current_verified | python/src/ux_channel/host/context.py:82-119 | python/tests/security/test_verified_context.py | no (security, not in verify-sec list) |
| Principal / auth_resolver fail-closed | python/src/ux_channel/host/registry.py:505-520 | python/tests/security/test_auth_resolver_fail_closed.py, test_principal_never_from_args.py | no |
| Per-visitor session state (ssr_state / state()) | python/src/ux_channel/host/ssr_state.py:183-841; python/src/ux_channel/host/state_api.py:38-193 | python/tests/state/test_session_per_subject.py, test_ssr_state.py, test_state_depth.py, test_state_flat.py | no (tests/state not in verify.sh) |
| Session expiry / sweep | python/src/ux_channel/host/stores.py:16-19, :170-180, :424-436; python/src/ux_channel/host/ssr_state.py:529-534 | python/tests/state/test_store_expiry.py | no |
| NoSessionSubject -> 401 | python/src/ux_channel/host/ssr_state.py:54-74, :200-204 | python/tests/state/test_session_per_subject.py:42, :186; python/tests/state/test_store_expiry.py:135 | no |
| StateStore Memory (CAS, no-ABA seq) | python/src/ux_channel/host/stores.py:135-318 | python/tests/state/test_draft_rmw.py, test_cas_no_aba.py | no |
| FileStateStore (sqlite, multi-process) | python/src/ux_channel/host/stores.py:331-589 | python/tests/state/test_file_store.py (incl. :99 across processes), test_cas_no_aba.py:48-134 | no |
| RedisStateStore | python/src/ux_channel/redis_extra/__init__.py:499-709 | python/tests/redis_store/test_redis_backends.py:182, :192 (fakeredis) | no |
| Store selection at boot | python/src/ux_channel/host/channel.py:384-403 | python/tests/state/test_file_store.py:184-212; python/tests/redis_store/test_redis_backends.py:235 | no |
| Redis nonce / idempotency / rate / push | python/src/ux_channel/redis_extra/__init__.py:25-497; python/src/ux_channel/host/factory.py:19-38 | python/tests/redis_store/test_redis_backends.py:32-257 | no |
| Production fail-closed memory stores | python/src/ux_channel/host/factory.py:105-117; python/src/ux_channel/host/config.py:279-284 | python/tests/security/test_production_memory_stores.py | verify-sec only |
| HTTP routes (action, batch, health, push, ws, mcp, rtc) | python/src/ux_channel/asgi/fastapi.py:150-1731 | python/tests/asgi/*; python/tests/webrtc/test_websocket_security.py | no (asgi dir) |
| CSRF X-Channel header, origin | python/src/ux_channel/security/host_csrf.py:43-54; python/src/ux_channel/asgi/pipeline.py:95-194 | python/tests/client/test_csrf_channel_header_chaos.py, test_host_csrf_agnostic.py | no |
| Push bus (SSE/WS live) + no_visitor paint | python/src/ux_channel/transport/push.py:71-304; python/src/ux_channel/host/live.py:79-129 | python/tests/gate/test_push_policy_per_channel.py, test_push_routes_per_channel.py; python/tests/state/test_session_per_subject.py:136-174 | gate yes |
| Wire codecs (JSON, CXB) | python/src/ux_channel/wire/core.py; python/src/ux_channel/wire/cxb.py | python/tests/core/test_wire_*.py; conformance harness (verify.sh:29-33) | yes |
| Regions / morph | python/src/ux_channel/host/regions.py; python/src/ux_channel/render/* | python/tests/regions/* | no |
| WebRTC / SFU / TURN | python/src/ux_channel/realtime/* | python/tests/webrtc/* | no |
| MCP / agents | python/src/ux_channel/mcp/*; python/src/ux_channel/agent_runtime/* | python/tests/agents/* | no |
| CLI / doctor / devtools | python/src/ux_channel/devtools/* | python/tests/devtools/* | no |
| Config from env | python/src/ux_channel/host/config.py:420-549 | python/tests/state/test_store_expiry.py:124 (SESSION_TTL_S only) | no |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/asgi/fastapi.py, python/src/ux_channel/asgi/pipeline.py, python/src/ux_channel/host/registry.py, python/src/ux_channel/protocol/error_map.py -->
## Workflow: HTTP request -> intent -> action -> result ops
1. `POST {path}/action` handler (python/src/ux_channel/asgi/fastapi.py:150).
2. `preflight_action`: origin / X-Channel header / client version / IP rate limit (python/src/ux_channel/asgi/fastapi.py:161-176; python/src/ux_channel/asgi/pipeline.py:95, :166).
3. Body: form-urlencoded/multipart -> `{_ux_action,_ux_cap,...}`; else size check + `decode_http_body` (python/src/ux_channel/asgi/fastapi.py:183-217).
4. `Intent.from_dict(body)` (python/src/ux_channel/asgi/fastapi.py:220).
5. `registry.bind_request(request)` -> ContextVar `_request_var` (python/src/ux_channel/asgi/fastapi.py:236; python/src/ux_channel/host/registry.py:458-463).
6. `await registry.async_dispatch(intent)` (python/src/ux_channel/asgi/fastapi.py:237; python/src/ux_channel/host/registry.py:487-501).
7. Principal: `_principal_override` or `auth_resolver(_request_var)`; resolver raising -> fail closed `unauthorized` (python/src/ux_channel/host/registry.py:505-520, :657).
8. Cap verify through `registry._caps` (cek Host); `expected_sub = principal.id` under cek=require (python/src/ux_channel/host/registry.py:720, :1189-1203).
9. Before hooks + admit (rate limit, policy, idempotency claim, once burn) (python/src/ux_channel/host/registry.py:1408-1411, :1205-1232).
10. Build `ActionContext` with `verified`; `_verified.set(ctx.verified)` (python/src/ux_channel/host/registry.py:1423-1424; async path :1579).
11. Bind args, call handler; `ActionError` -> encoded failure (python/src/ux_channel/host/registry.py:1427-1436).
12. `_encode(value)` -> Result; `_finalize`; release idem claim; reset ContextVars (python/src/ux_channel/host/registry.py:1484-1503).
13. Response: SSE if `text/event-stream`; HTML if Accept text/html (422 on any failure); else JSON with `http_status_for` (python/src/ux_channel/asgi/fastapi.py:242-289; python/src/ux_channel/protocol/error_map.py:78-102).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/asgi/fastapi.py -->
## Workflow: WebSocket intent
- `{type:"intent", ...}` -> `Intent.from_dict` -> `registry.async_dispatch` with NO `bind_request` (python/src/ux_channel/asgi/fastapi.py:835-854) -> auth_resolver sees no request (see RISKS).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/ssr_state.py, python/src/ux_channel/host/context.py, python/src/ux_channel/host/outcomes.py, python/src/ux_channel/host/stores.py -->
## Workflow: session read / write
- Key build `SsrState._key` (python/src/ux_channel/host/ssr_state.py:487-511):
  - normalize: strip; `stable_part` when no ":"; reject "/" (:493-499).
  - shared -> `ui.<key>` (prefix default "ui.", :479-481, :509-511).
  - session -> subject = `current_verified().subject` (verified Cap `subject`/`sub`) (python/src/ux_channel/host/context.py:65-68, :112-119); read-only fallback `_reader` ContextVar from `reading_as` (:501-505); key `ui.@<subject>/<key>` (:508); no subject -> None.
- Read `SessionVar.get` -> `_track` region dependency -> `peek` -> None key => default, else `ch.draft.get` -> `ch.state.get` (python/src/ux_channel/host/ssr_state.py:206-215; python/src/ux_channel/host/outcomes.py:159-160).
- Write `SessionVar.set` -> `_write_key` (raises `NoSessionSubject` if no verified subject; `reading_as` does NOT count) -> `draft.change` / `draft.set` -> if not shared `_expire(full)` -> `_mark_dirty` (python/src/ux_channel/host/ssr_state.py:200-248).
- `_expire` -> `ch.state.expire(full, config.session_ttl_s)` when ttl>0 and store has `expire` (python/src/ux_channel/host/ssr_state.py:529-534); default ttl 7 days (python/src/ux_channel/host/config.py:137).
- Commit: action wrapper resets `_dirty_keys`, `_finish_action` -> `regions_for_dirty` -> `dependents` from `_subs` -> `ch.done(refresh=uids)` -> morph ops (python/src/ux_channel/host/ssr_state.py:761-801, :712-745).
- `reset()` -> `draft.clear` -> `state.delete` (python/src/ux_channel/host/ssr_state.py:275-278; python/src/ux_channel/host/outcomes.py:165-166).
- Page GET read: host wraps render in `reading_as(subject)` (python/src/ux_channel/host/ssr_state.py:82-96); ux-compose does this in `VisitorMiddleware` (ux-compose/src/ux_compose/visitor.py:149-151; ux-compose/src/ux_compose/wire/boot.py:94-96).
- Broadcast paint: `no_visitor()` clears `_verified` + `_reader` so pushes never carry the actor's values (python/src/ux_channel/host/ssr_state.py:99-113; python/src/ux_channel/host/live.py:105-108; python/src/ux_channel/host/region_component.py:63-66).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/ssr_state.py, python/src/ux_channel/host/registry.py, python/src/ux_channel/protocol/error_map.py, python/src/ux_channel/asgi/fastapi.py -->
## Workflow: NoSessionSubject -> 401 (commit 97e5e7b, #84)
1. Write with no verified subject -> `raise NoSessionSubject(key)` (python/src/ux_channel/host/ssr_state.py:200-204).
2. It subclasses `ActionError("unauthorized", CLIENT_MESSAGE)`; key + hint only in `str(exc)` for logs (python/src/ux_channel/host/ssr_state.py:54-74).
3. Registry catches `ActionError` -> `_call_encode_result` failure Result (python/src/ux_channel/host/registry.py:1434-1436, async :1629-1630).
4. `http_status_for` maps `unauthorized` -> 401 (python/src/ux_channel/protocol/error_map.py:21, :102); HTML-accept path returns 422 instead (python/src/ux_channel/asgi/fastapi.py:265-268).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/channel.py, python/src/ux_channel/host/factory.py, python/src/ux_channel/host/stores.py, python/src/ux_channel/redis_extra/__init__.py -->
## Workflow: state store selection (Channel.boot)
1. `state=` argument wins (python/src/ux_channel/host/channel.py:289-290, :383).
2. Else `redis_url` = boot arg or `config.redis_url` (env `REDIS_URL` / `UX_CHANNEL_REDIS_URL` only via `from_env`) (python/src/ux_channel/host/channel.py:369-370; python/src/ux_channel/host/config.py:534).
3. redis_url -> `RedisStateStore(redis_url)`; on exception logs and KEEPS MemoryStateStore (python/src/ux_channel/host/channel.py:384-392).
4. Else env `UXCOMPOSE_STATE_STORE` set AND env `REDIS_URL` unset -> `FileStateStore(path)` (python/src/ux_channel/host/channel.py:393-403).
5. Else `MemoryStateStore()` from `__init__` (python/src/ux_channel/host/channel.py:291-295).
- Separately, `create_channel` picks nonce/idempotency/rate/push Redis stores from arg/config/env `REDIS_URL` (python/src/ux_channel/host/factory.py:81-91).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/stores.py, python/src/ux_channel/host/ssr_state.py, python/src/ux_channel/redis_extra/__init__.py -->
## Workflow: expiry sweep (who / when)
- No background task. Sweep piggybacks on `expire()` calls, i.e. on per-visitor session writes (python/src/ux_channel/host/ssr_state.py:243-246).
- Memory: every `max(256, len(_exp)//2)` expire calls, drop all expired; reads also lazily drop (python/src/ux_channel/host/stores.py:37, :152-158, :170-180).
- File: every 256 expire calls *per process/connection*, `DELETE ... WHERE exp <= now` (wall clock); reads filter `exp > now` (python/src/ux_channel/host/stores.py:424-436, :441).
- Redis: native `EXPIRE` (int seconds, min 1); `SET` clears TTL (python/src/ux_channel/redis_extra/__init__.py:526-540).
- Shared writes never get an expiry (python/src/ux_channel/host/ssr_state.py:243).

<!-- mapped: 97e5e7b | paths: ux-compose/src/ux_compose/visitor.py, ux-compose/src/ux_compose/wire/boot.py, ux-compose/src/ux_compose/cli/serve_dev.py -->
## Workflow: visitor minting (lives in ux-compose, not ux-channel)
- ux-channel has no cookie / visitor code; identity = verified Cap subject (grep "cookie|visitor" in python/src returns only docs/comments; python/src/ux_channel/host/ssr_state.py:4-9).
1. Key: `visitor_key(channel) = HMAC-SHA256(channel.config.secret, b"ux-compose/visitor/v1")` (ux-compose/src/ux_compose/wire/boot.py:59-65).
2. `VisitorMiddleware` resolves subject = logged-in `scope["user"].identity` (not `anon:` prefixed) else verified cookie (ux-compose/src/ux_compose/visitor.py:88-100, :127).
3. Cookie name `__Host-uxc_visitor` on https / `X-Forwarded-Proto: https`, else `uxc_visitor` (ux-compose/src/ux_compose/visitor.py:29-30, :65-75).
4. Mint only on GET/HEAD http with no valid subject: `anon:` + `token_urlsafe(18)`, value `<visitor>.<hmac>`; `Path=/; HttpOnly; SameSite=Lax` (+Secure) (ux-compose/src/ux_compose/visitor.py:46-49, :129-136).
5. Verify: rpartition ".", `anon:` prefix, ASCII, `compare_digest` (ux-compose/src/ux_compose/visitor.py:52-58).
6. Bind `reading_as(subject)` for the request and `registry.auth_resolver = Principal(id=subject)` (ux-compose/src/ux_compose/wire/boot.py:77-96).
7. Page Caps minted with `sub=<subject>`; channel action then keys session by that Cap subject (ux-compose/src/ux_compose/visitor.py:10-14).
- Secret source: `UX_CHANNEL_SECRET`; serve-dev mints one `token_urlsafe(32)` per session for both workers when unset (ux-compose/src/ux_compose/cli/serve_dev.py:114-126). If Channel boots with no secret it uses `ChannelConfig.development()` -> `"dev-" + token_urlsafe(24)` per process (python/src/ux_channel/host/channel.py:361-362; python/src/ux_channel/host/config.py:392).
