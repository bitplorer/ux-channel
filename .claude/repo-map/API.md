# ux-channel — API

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/__init__.py, python/src/ux_channel/host/channel.py, python/src/ux_channel/host/ssr_state.py -->
## Public API (top-level `ux_channel.__all__`)
| Group | Names | Cite |
|---|---|---|
| Version | `__version__`, `__version_info__` | python/src/ux_channel/__init__.py:80-81 |
| Host | `Channel`, `ChannelConfig`, `create_channel`, `Region`, `RegionBook`, `ActionRegistry` | python/src/ux_channel/__init__.py:59-66, :82-87 |
| IR | `Intent`, `Result`, `ErrorObject`, `Op` | python/src/ux_channel/__init__.py:88-91 |
| Caps / errors | `CapService`, `CapError`, `ActionError`, `ActionNotFound`, `ChannelError` | python/src/ux_channel/__init__.py:92-96 |
| Op builders | `morph, toast, navigate, push_url, swap, remove, set_attr, set_text, signal_set, clear_errors, focus, scroll, reload, noop`, `Go`, `Navigate` | python/src/ux_channel/__init__.py:97-112 |
| Context | `ActionContext`, `Principal`, `VerifiedContext` | python/src/ux_channel/__init__.py:67, :113-115 |
| Lazy (`__getattr__`) | `state`, `attach_state`, `agents`, `attach_agents`, `Agents`, `attach_audit`, `AuditBundle` | python/src/ux_channel/__init__.py:133-153 |
| Render | `ControlAttrs`, `action_attrs`, `esc`, `SafeHtml`, `mark_safe`, `user_content` | python/src/ux_channel/__init__.py:70-77 |
| Status | `http_status_for`, `ERROR_HTTP_STATUS` | python/src/ux_channel/__init__.py:56 |
- Channel facade verbs `CHANNEL_PUBLIC_API`: boot, on, region, control, runtime, draft, done, fail, mint, media, bridge, config, path (python/src/ux_channel/host/channel.py:187-201).
- `ux_channel.host.ssr_state.__all__`: reading_as, ssr_state, attach_ssr_state, SsrState, SessionVar, StateHandle, Namespace, NoSessionSubject (python/src/ux_channel/host/ssr_state.py:42-51). `no_visitor` is public-by-use but not in `__all__` (python/src/ux_channel/host/ssr_state.py:99).
- `ux_channel.host.context`: `current_verified()`, `cap_subject()`, `IDENTITY_KEYS` (python/src/ux_channel/host/context.py:62-68, :112).
- StateStore protocol: get/set/delete/change/merge/edit/update/patch/incr (+ optional `expire`) (python/src/ux_channel/host/stores.py:44-77, :16-19).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/config.py -->
## ChannelConfig fields that matter for state / identity
| Field | Default | Note | Cite |
|---|---|---|---|
| secret | required | prod: len>=32, not weak; dev: len>=8 | python/src/ux_channel/host/config.py:65, :249-254, :317-318 |
| development() secret | `"dev-" + token_urlsafe(24)` when empty | per-process random | python/src/ux_channel/host/config.py:389-392 |
| session_ttl_s | 604800 (7d) | 0 = forever (prod warns); <0 refused | python/src/ux_channel/host/config.py:137, :311-324 |
| redis_url | None | `with_redis()` forces allow_memory_stores=False | python/src/ux_channel/host/config.py:198, :554-569 |
| allow_memory_stores | False (dev() True) | prod warns once-caps/idempotency process-local | python/src/ux_channel/host/config.py:197, :279-284, :403 |
| require_cap | True | | python/src/ux_channel/host/config.py:66 |
| max_cap_age | 3600 (prod 900) | | python/src/ux_channel/host/config.py:67, :385 |
| bind_cap_to_principal / require_principal | False / False | | python/src/ux_channel/host/config.py:122-123 |
| cek | "require" | auto/adapt/off via parse_cek | python/src/ux_channel/host/config.py:209, :230-232 |
| previous_secrets | () | refused under cek=require | python/src/ux_channel/host/config.py:144, :325-330 |
| rate_limit_per_minute / burst | 120 / 30 | in-memory limiter | python/src/ux_channel/host/config.py:91-93 |
| require_channel_header | True (dev False) | CSRF | python/src/ux_channel/host/config.py:141, :402 |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/**/*.py (os.environ) -->
## Environment variables
| Var | Read at | Effect |
|---|---|---|
| `UX_CHANNEL_ENV` | python/src/ux_channel/host/config.py:435 | production (default) / development |
| `UX_CHANNEL_SECRET` | python/src/ux_channel/host/config.py:436-440 | required in prod; empty+dev -> `development()` random secret, ignores ALL other env |
| `UX_CHANNEL_SESSION_TTL_S` | python/src/ux_channel/host/config.py:483 | session idle TTL |
| `UX_CHANNEL_ALLOW_MEMORY_STORES` | python/src/ux_channel/host/config.py:532 | |
| `REDIS_URL` then `UX_CHANNEL_REDIS_URL` | python/src/ux_channel/host/config.py:534 | config.redis_url (from_env only) |
| `REDIS_URL` | python/src/ux_channel/host/factory.py:83 | auto Redis nonce/idem/rate/push (`auto_redis=True`) |
| `REDIS_URL` | python/src/ux_channel/host/channel.py:400 | presence disables FileStateStore |
| `UXCOMPOSE_STATE_STORE` | python/src/ux_channel/host/channel.py:399 | sqlite path for FileStateStore |
| `UX_CHANNEL_CEK` | python/src/ux_channel/host/factory.py:183 | cek mode when no config |
| `UX_CHANNEL_PREVIOUS_SECRETS` | python/src/ux_channel/host/factory.py:196; python/src/ux_channel/host/config.py:493 | |
| `UX_CHANNEL_{REQUIRE_CAP, MAX_CAP_AGE, MAX_HTML_BYTES, MAX_OPS, MAX_RESULT_BYTES, MAX_REQUEST_BYTES, ACTION_TIMEOUT_S, EXPOSE_ERRORS, PATH, ALLOWED_ORIGINS, RATE_LIMIT_PER_MINUTE, RATE_LIMIT_BURST, HEALTH_LIST_ACTIONS}` | python/src/ux_channel/host/config.py:450-469 | |
| `UX_CHANNEL_{TRACE, TRACE_HTTP, TRACE_PAYLOADS, TRACE_TOKEN, TRACE_SAMPLE, FLOW, OBSERVE}` | python/src/ux_channel/host/config.py:471-476, :535-539 | `TRACE` doubles as `flow` alias (see RISKS) |
| `UX_CHANNEL_{AGENT_TOKEN, MOUNT_AGENT_MCP, MCP_VERTICALS, MCP_SESSION_TTL_S, MCP_RESOURCE_REGIONS, AGENT_CONFIRM}` | python/src/ux_channel/host/config.py:477-487 | |
| `UX_CHANNEL_{REQUIRE_CHANNEL_HEADER, MIN_CLIENT_VERSION}` | python/src/ux_channel/host/config.py:488-496 | |
| `UX_CHANNEL_{PUSH_TOKEN, PUSH_REQUIRE_AUTH, PUSH_PUBLIC_PREFIXES, PUSH_ALLOW_PUBLIC, PUSH_TICKET_MAX_AGE, PUSH_TOPIC_MAX_LEN, PUSH_OPEN}` | python/src/ux_channel/host/config.py:497-513 | |
| `UX_CHANNEL_{WS_ENABLED, WS_ALLOW_ACTIONS, WS_REQUIRE_ORIGIN, WS_MAX_SUBSCRIPTIONS, WS_MAX_MESSAGE_BYTES, WS_CONNECT_PER_MINUTE, WS_MESSAGES_PER_MINUTE}` | python/src/ux_channel/host/config.py:514-525 | |
| `UX_CHANNEL_{NAVIGATE_ALLOWED_HOSTS, TENANT_TOPIC_PREFIX, EFFECTS, PROOFS, PROOF_SECRET, CEK, MORPH_HTML_POLICY}` | python/src/ux_channel/host/config.py:526-542 | |
| `CEK_BIN` | python/src/ux_channel/cek/runtime_host.py:109 | rust_wrap reachability |
| `UX_CHANNEL_WIRE`, `UX_CHANNEL_WIRE_ENGINE`, `UX_CHANNEL_WIRE_WORKERS` | python/src/ux_channel/wire/core.py:578-594 | codec defaults |
| `UX_CHANNEL_CXB_IMPL` | python/src/ux_channel/wire/cxb.py:618 | |
| `UX_CHANNEL_TURN_{URLS,USER,PASS,SECRET,TTL}` | python/src/ux_channel/realtime/webrtc_turn.py:40-129; python/src/ux_channel/realtime/webrtc.py:862-864 | |
| `LIVEKIT_URL` / `LIVEKIT_API_*`, `UX_CHANNEL_SFU_*` | python/src/ux_channel/scaffold/create.py:468-470 | scaffold only |
| `UX_CHANNEL_DX_PLUGINS` | python/src/ux_channel/devtools/dashboard.py:653 | |
| `REDIS_URL` (cli) | python/src/ux_channel/devtools/cli.py:72 | |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/protocol/types.py, python/src/ux_channel/protocol/error_map.py, python/src/ux_channel/asgi/*, python/src/ux_channel/security/host_csrf.py -->
## Wire protocol
- Intent: `v, action, args{}, cap?, target?, request_id?, form?, accept_stream, idempotency_key?, meta?` (python/src/ux_channel/protocol/types.py:62-80).
- Result: `v, ok, ops[], error{code,message,fields?,retryable?}?, meta{}` (python/src/ux_channel/protocol/types.py:25-36, :120-154).
- Ops: morph, swap, remove, set_attr, set_text, clear_errors, navigate, reload, push_url, focus, scroll, toast, dispatch, signal_set, noop (python/src/ux_channel/protocol/ops.py:30-282).
- Media type `CHANNEL_JSON = MEDIA_TYPES["json"]` (`application/ux-channel+json` per python/src/ux_channel/devtools/codegen.py:64); response headers `x-channel-wire*` (python/src/ux_channel/asgi/core.py:17, :207-213).
- Request headers: `X-Channel` CSRF (python/src/ux_channel/security/host_csrf.py:43), `X-Channel-Client-Version` (python/src/ux_channel/asgi/pipeline.py:166), `x-channel-rtc-ticket`, `x-channel-agent-id`, `x-channel-agent-token`, `x-channel-mcp-ticket`, `x-channel-session` (python/src/ux_channel/asgi/fastapi.py:1031, :1258; python/src/ux_channel/mcp/asgi_routes.py:109-110; python/src/ux_channel/enhance/attach.py:40).
- Error codes -> status: unauthorized 401, forbidden 403, confirmation_required 403, bad_request 400, validation 422, not_found 404, payload_too_large 413, upgrade_required 426, conflict 409, rate_limited 429, timeout 504, internal/encode_error/render_error 500, not_implemented 501, unavailable 503, unknown 422 (python/src/ux_channel/protocol/error_map.py:19-43).
- WS messages: `ping`->`pong`, `subscribe`/`unsubscribe` {topic}, `intent` {Intent fields} (python/src/ux_channel/asgi/fastapi.py:829-854).

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/asgi/fastapi.py, python/src/ux_channel/asgi/starlette.py, python/src/ux_channel/asgi/enhance_routes.py -->
## HTTP / WebSocket routes (FastAPI, prefix `config.path` default `/ux-channel`)
| Method | Path | Cite |
|---|---|---|
| POST | /action | python/src/ux_channel/asgi/fastapi.py:150 |
| POST | /batch | python/src/ux_channel/asgi/fastapi.py:291 |
| GET | /metrics, /catalog, /docs/howto, /version, /health, /ready | python/src/ux_channel/asgi/fastapi.py:418-457, :887 |
| GET | /push/{topic} (SSE) | python/src/ux_channel/asgi/fastapi.py:464 |
| WS | /ws | python/src/ux_channel/asgi/fastapi.py:556 |
| GET | /dx | python/src/ux_channel/asgi/fastapi.py:899 |
| GET/DELETE/POST | /trace, /trace/conversations, /trace/client | python/src/ux_channel/asgi/fastapi.py:930-960 |
| GET/POST | /mcp/tools, /mcp/tools/call, /mcp/rpc, /mcp/resources, /mcp/resources/read, /mcp/session, /mcp/session/revoke, /mcp/resources/subscribe | python/src/ux_channel/asgi/fastapi.py:1054-1188 |
| GET/POST/WS | /rtc/ice, /rtc, /rtc/ws, /rtc/metrics | python/src/ux_channel/asgi/fastapi.py:1263-1374, :1599 |
| POST | /whip/{room}, /whep/{room}, /sfu/token | python/src/ux_channel/asgi/fastapi.py:1608-1703 |
| POST | /hello (enhance) | python/src/ux_channel/asgi/enhance_routes.py:43 |
| static | {path}/static | python/src/ux_channel/asgi/fastapi.py:128, :1731 |
| Starlette subset | /action, /health, /ready, /version, static | python/src/ux_channel/asgi/starlette.py:182-188 |

<!-- mapped: 97e5e7b | paths: python/src/ux_channel/host/*.py, python/src/ux_channel/cek/*.py -->
## Internal cross-module calls (state / identity path)
| Caller | Callee | Cite |
|---|---|---|
| Channel.boot | factory.create_channel | python/src/ux_channel/host/channel.py:371-381 |
| Channel.boot | redis_extra.RedisStateStore / stores.FileStateStore | python/src/ux_channel/host/channel.py:386-403 |
| Channel.__init__ | stores.MemoryStateStore, regions/enterprise/outcomes/live attach | python/src/ux_channel/host/channel.py:292-310 |
| create_channel | redis_extra Redis{Nonce,Idempotency,RateLimiter,PushBus} | python/src/ux_channel/host/factory.py:19-38 |
| create_channel | cek.host_adapter.apply_host_adapter | python/src/ux_channel/host/factory.py:184-205 |
| apply_host_adapter -> CekHostCapService | cek.runtime_host.bind_runtime_host -> cek_host.Host(once=MemoryOnceBackend()) | python/src/ux_channel/cek/host_adapter.py:91-95; python/src/ux_channel/cek/runtime_host.py:186-192 |
| registry dispatch | context._verified (ContextVar) | python/src/ux_channel/host/registry.py:27, :1424, :1579 |
| ssr_state._key | context.current_verified | python/src/ux_channel/host/ssr_state.py:38, :501 |
| SessionVar | ch.draft (outcomes.DraftBag) -> ch.state | python/src/ux_channel/host/ssr_state.py:211, :237-241; python/src/ux_channel/host/outcomes.py:156-204 |
| state_api.ChannelState.done | state_planes.ClientPlane.take + SsrState.done | python/src/ux_channel/host/state_api.py:111-122 |
| live.publish / region_component push | ssr_state.no_visitor | python/src/ux_channel/host/live.py:105-108; python/src/ux_channel/host/region_component.py:63-66 |

<!-- mapped: 97e5e7b | paths: python/pyproject.toml -->
## Dependencies + pins
| Dep | Pin | Kind | Cite |
|---|---|---|---|
| python | >=3.14,<4 | runtime | python/pyproject.toml:45 |
| itsdangerous | >=2.1 | runtime | :46 |
| cek-host / cek-surface | >=0.2.0 | runtime (Cap machine) | :59-60 |
| html5lib | >=1.1,<2 | runtime | :64 |
| fastapi / starlette | >=0.100 / >=0.27 | extra | :49-50 |
| redis | >=5.0 (dev/test <8) | extra | :51, :103, :114 |
| opentelemetry-api | >=1.20,<1.46 (FastAPI 0.165.1 break) | extra | :53-55 |
| opentelemetry-sdk, orjson, pydantic | >=1.20, >=3.9, >=2.0 | extra | :52, :56-57 |
| fakeredis | >=2.39,<2.40 | dev/test | :102, :113 |
| pytest / pytest-asyncio / hypothesis / httpx | >=8 / >=0.24 / >=6.100 / >=0.24 | test | :109-112 |
| ruff / mypy / black | >=0.6 / >=1.10 / >=24 | dev | :99-101 |

<!-- mapped: 97e5e7b | paths: ux-behavior/src, ux-motion/ux_motion, ux-valio/ux_valio, ux-compose/src (origin/main) -->
## External usage (siblings at origin/main)
| Repo (sha) | File:line | ux_channel symbol |
|---|---|---|
| ux-behavior (20907fb) | ux-behavior/src/ux_behavior/wire/attach.py:35 | `ActionError` |
| | ux-behavior/src/ux_behavior/wire/attach.py:105 | `ChannelConfig` |
| | ux-behavior/src/ux_behavior/wire/attach.py:152 | `CapService` |
| | ux-behavior/src/ux_behavior/wire/attach.py:223 | `Channel` |
| | ux-behavior/src/ux_behavior/wire/channel_planes.py:16 | `host.context.current_verified` |
| | ux-behavior/src/ux_behavior/wire/channel_planes.py:78 | `state` (as channel_state_fn) |
| | ux-behavior/src/ux_behavior/wire/channel_planes.py:79 | `host.ssr_state` module |
| | ux-behavior/src/ux_behavior/wire/events.py:25 | `protocol.ops.dispatch` |
| ux-compose (3c4befa) | ux-compose/src/ux_compose/wire/boot.py:77-78 | `Principal`, `host.ssr_state.reading_as` |
| | ux-compose/src/ux_compose/wire/boot.py:127 | `Channel`, `ChannelConfig` |
| | ux-compose/src/ux_compose/wire/caps.py:175 | `Principal` |
| | ux-compose/src/ux_compose/wire/caps.py:275, :314 | `protocol.types.Intent` |
| | ux-compose/src/ux_compose/wire/cek.py:86 | `cek.host_adapter.apply_host_adapter` |
| | ux-compose/src/ux_compose/wire/boot.py:64 | reads `channel.config.secret` (attribute, not import) |
| | ux-compose/src/ux_compose/wire/boot.py:86 | sets `channel.registry.auth_resolver` |
| ux-motion (738c9ba) | ux-motion/ux_motion/_channel.py:11 | none (docstring: "does not import ux_channel"; uses event names) |
| ux-valio (a2f6fab) | — | no matches |
- Non-frozen deep imports used by siblings: `ux_channel.host.context`, `ux_channel.host.ssr_state`, `ux_channel.protocol.ops`, `ux_channel.protocol.types`, `ux_channel.cek.host_adapter` — any rename breaks ux-behavior / ux-compose.
