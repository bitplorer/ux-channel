## Unreleased

- **Security, breaking:** `/batch` counts against the rate limit per address, as `/action` does (#239). It did not count at all, so a client over its limit could go on there with 16 actions per request. Each entry counts, and each automatic retry of one. A batch that does not fit gets a 429 and runs nothing; a batch with more entries than `address_limit_burst`, or than 16, gets a 413. `Retry-After` on these 429s, also of `/action`, is now long enough at low rates; it was always 5 seconds.
- Five settings that the code read but `ChannelConfig` never had are gone (#259): `max_batch_items`, `enhance`, `enhance_record`, `sync_lock_timeout_s` and `workplace_ticket_max_age`. Setting one on the config raised a `TypeError`, so no config changes. A batch has at most 16 entries, a workplace ticket lives as long as `webrtc_ticket_max_age`, and `attach_enhance(ch, record=True)` turns the recorder on. **Breaking:** `ActionRegistry(sync_lock_timeout_s=)` is gone too; the wait is 30 seconds (`SYNC_LOCK_TIMEOUT_S`).
- **Security:** `/batch` takes JSON only (#215). It also let form types in, which need no channel header, and then read the body as JSON, so a batch labelled as a form ran without that CSRF check; the Origin check still applied. Only `/action` takes forms. `handle_action_asgi` had no Content-Type and channel header check at all; it now runs the same preflight as the other hosts. **Breaking:** every POST route but `/whip` and `/whep` needs a JSON Content-Type (with `curl -d`, add `-H "Content-Type: application/json"`); CXB sent as JSON is refused, as the docs said; `min_client_version` holds for `/batch` too.
- **Security, breaking:** the rate limit counts per visitor and action, on every route (#252). It counted per action name only, so one busy visitor made the action answer `rate_limited` for everybody; with ux-behavior, which has one action name, that was the whole app. A visitor is the principal, else the client address, an IPv6 one as its /64 network. With Redis the limit now follows the config (it was fixed at 120 + 30, also at `0`) and is the same token bucket as in memory, for the WebRTC routes too. Defaults: 300 per minute, burst 60. `address_limit_per_minute` and `address_limit_burst` (3000, 600) are the limit of one address for all actions; they were the same setting. `rate_limit_hook` is gone: the limiter is `registry.action_limiter`. `MemoryRateLimiter` and `RedisRateLimiter` have no default numbers and refuse a burst under 1. `dispatch(client=)` takes the address of a call that has no request. A dispatch given none of `principal=`, `request=` and `client=` is the app's own and has no limit, so a route of your own must pass one of them; `None` counts as given. `Principal(guest=True)` marks an id the app gave to a visitor who is not signed in: he counts by address.
- A body that a POST route cannot read gets a 400, and nothing runs (#190). `/batch`, the MCP routes and `/trace/client` answered 500 to some bodies: cut-off JSON, a list for an object, a wrong type in a field, half a surrogate pair, `NaN`, a whole number over 64 bits, very deep nesting. `/sfu/token` took a body it could not read as an empty one and issued a token with default values, and `/mcp/session/revoke` revoked the caller's own session. A batch with one bad entry ran the entries before it; now none runs. All routes read JSON through one function. A default stands in only for a field that is missing or null: `"args": 0`, `"arguments": []` or `"room": []` is an error, and `/mcp/session/revoke` revokes the caller's own session only for an empty body. **Breaking:** a string or number is not converted (`"max_retries": "2"`, a numeric `identity`); `"max_retries": 0` means none; a body may nest 32 levels deep, and `/trace/client` takes `{"frames": [...]}` only, not a bare list.
- Form posts to `/action` work with the `asgi`, `fastapi` and `starlette` extras (#211). They need `python-multipart`, which no extra installed, so every form post got a 400 "invalid request body". Without the package the log says so at startup, and a form post gets a 503. The Starlette host takes forms too; it let them in and then read them as JSON. A browser that posts a form itself gets a redirect (303) when the Result navigates, where it got an empty page, and an error message on that page is escaped. A field name that occurs more than once arrives as a list, as from `ux-channel.js`; only the last value was kept. A form has at most 1000 fields; more is a 400. **Security:** a Content-Type such as `text/plain; x=multipart/form-data` no longer counts as a form, which let JSON in without the channel header.
- A form with a file under `verify_form_in_cap=True` is refused with a message that names the setting and what to do instead (#240). It said "Object of type UploadFile is not JSON serializable", or "capability args mismatch" under `cek=off`.
- **Security, breaking:** the request of `/action` and `/batch` counts only for their own dispatch (#223). `registry.bind_request(request)` left it bound while the answer was sent. uvicorn can start the next request of the connection from there, and an app's own route that dispatched without a principal then ran as the visitor before it. `bind_request` is gone: pass `request=` to `dispatch`, `async_dispatch`, `dispatch_batch` or `dispatch_batch_async`, for each call. Inside an action, a dispatch with `request=` runs for that request, not for the caller of the action. A `reading_as` block that a host keeps open while it sends the answer still needs `reset_contextvars=True` in uvicorn (`STATE.md`).
- **Security:** `max_request_bytes` holds for every POST route, also for a body without a `Content-Length` (#197). `/action` and `/batch` read such a body to its end before they checked its size, and form posts, the MCP routes and `/trace/client` had no limit: one 200 MB request used 400 MB. All routes now read through one function that counts while the body arrives and answers 413 at the limit; a body that breaks off is not used. `/rtc/ws` refuses a message over `ws_max_message_bytes`, as `/ws` does. The Rust `uxc_peer` stops at 256,000 bytes too. **Breaking:** MCP calls and form posts over the limit (256 KB by default) get a 413; raise `max_request_bytes` if you need larger ones.
- **Security:** a compressed CXB body is unpacked only up to the request limit (#179). The decoder unpacked everything before it checked its 32 MB limit, and `/action`, `/batch` and `/whip` reach it before any login or Cap check, whatever the Content-Type says. Now unpacking stops at `max_request_bytes` for an HTTP body and at 32 MB in `decode_cxb`, and a stream that is cut off or has bytes after its end is refused. **Breaking:** a compressed request that would be too large uncompressed gets a 400. The decoders also refuse a string table entry of more than 128 characters, which no encoder here writes, and a map key that is not a string: about 100 bytes of nested map keys used over 100 MB. The Rust decoder got the same limits. A `/batch` body that is not an object gets a 400, not a 500. `/mcp/session/revoke` no longer unpacks a ticket whose signature is wrong.
- `attenuate(..., parent_token=)` works under the default `cek=require` (#92), and so does any Cap minted with `extra=`. The cek façade merged `extra` into the sealed args, so such a Cap never verified with its real args. `extra` is now signed next to them and `verify` returns it as `claims["extra"]`; it never matches a cek resource, whatever the args are, a caller's scope cannot pass for it, and it is limited to 4096 bytes. On both Cap machines a child is its parent's verified claims, narrowed: same action and args, subject, expiry and `extra`; caveats only from the scopes the parent holds, none if it holds none; a child of a once Cap shares its `jti`, so parent and children are one use. Before, on classic `CapService`, a child could drop the subject, once and `extra`, gain scopes, and outlive its parent. `attenuate(extra=)` is for root Caps only. An empty `parent_token` / `parent_cap` is refused instead of minting a root Cap. `attenuate_control` takes `sub=`, so it can narrow a subject-bound Cap.
- **Breaking:** `ch.mint` / `registry.mint` take named claims only: `sub`, `scopes`, `once`, `jti`, `not_after` and `extra={...}`. Any other keyword raises `TypeError`. Before, it became an opaque claim, so a misspelled restriction (`subject=`) was not applied. `not_after=` is new; the Python and Rust classic verifiers check it too. It can only shorten a Cap: a time past `max_cap_age` is cut to it, and a value that is not a finite number is refused. A classic Cap now ends at `iat + max_age` exactly; before, it lasted up to one second longer, past the record of its once-use. Under `cek=require`, `required_scopes` now accepts a Cap that holds `"*"`, as SPEC rule 6 and classic do.
- `Workplace.control` Caps verify under `cek=require` (#94). Room claim scopes (`pos`, `add`) went into the Cap as cek resource scopes, so the Host refused the action the Cap was minted for. They are now signed as `extra["claim_scopes"]`. `control` raises `WorkplaceError` instead of minting a Cap when the claim is expired or its scopes, or a narrower `scopes=`, do not allow the action, on both Cap machines and with `enforce=False` too, which now skips only the `allow_actions` lists. `ch.control` takes `cap_extra=` for signed Cap claims.
- An after-hook (sync or async) can no longer turn a failed Result into `ok=True` (#96). Before, a hook that returned a success for an `unauthorized` refusal sent ok to the client and stored that success under the request's `idempotency_key` without running the handler; a later authorized request with the same key replayed it, and its handler never ran either. Now the registry keeps the failure, logs `after_hook_refusal_kept` and emits that security event. This holds through the whole hook chain: once a hook refuses (as `after_cek_cut2` does), a later hook cannot flip that either. A hook may still add meta or ops to a failure, and those survive a rejected flip, or replace a success. Only a Result the handler produced is stored under the key: a before-hook short-circuit, even an ok one, is no longer stored. So after a before-hook ok answer with a `once` Cap (which burns the Cap), a retry with the same key and Cap now gets `unauthorized` instead of the replayed ok.
- **Security:** `ch.done()` refreshes only for its own dispatch (#134). The `@ch.on(refresh=[...])` list, the principal and the scope were kept on the Channel, so when two actions overlapped, one visitor's Result could carry another visitor's private region and the other got no refresh. An action dispatched from inside another one does not inherit its refresh list, and neither do its hooks. **Breaking:** a bare `ch.done()` uses the list only in the handler itself. In any other task or thread, also inside `gather`, `create_task` or `asyncio.to_thread`, it refreshes nothing: wait for the work and call `ch.done()` in the handler, or pass `refresh=`, `principal=` and `scope=`. A worker that serves several callers must start with `context=contextvars.Context()`, or it keeps the Cap of the call that started it. `st.client` ops queued in a before-hook now go into the Result of the call it runs for; a hook of an inner call no longer queues them on the outer one. `Outcomes.push_refresh` and `clear_refresh` are removed.
- **Security:** a Result stored under an `idempotency_key` goes only to the caller and the request that made it (#105). It was looked up by the raw key before the Cap, principal and policy checks, so anyone who knew a key got the Result, without a Cap and even for another action. The registry now looks it up after those checks and the before-hooks, under the caller (principal id and `*_id` claims, or the Cap when there is no principal), the action and the key. Another caller is answered as if the key had never been used. The same key with other args, form, target, roles, scopes, claims (except `iat`, `exp`, `nbf` and `jti`), Cap scopes or Cap `extra` is `conflict`. A replay now counts against the rate limit.
- **Security, breaking:** once a dispatch has ended, nothing copied from it carries identity: no Cap, principal, request or session (#155). A task or worker that an action started kept them for as long as it ran, so a shared worker read and wrote the first visitor's `st.session` while it answered another one, and dispatched as the first visitor. Such a task now reads session defaults, a session write raises `NoSessionSubject`, and a dispatch without `principal=` has no principal. Pass `principal=` for work that outlives its action. Tasks that end before their action does keep everything. In the same way, a task started inside `reading_as(subject)` stops reading as that subject when the block ends, or when the dispatch that started it does. The hooks of an action dispatched from inside another one no longer see the outer Cap.
- A retry with a spent once-Cap and its key gets its stored Result under `cek=require` too.
- **Breaking:** an `IdempotencyStore` must have `claim` and `release`; the registry no longer calls `get`. `RedisIdempotencyStore` no longer reads entries written without the hash-tagged key name. Results stored before this version are not replayed.
- Classic `CapService` gives every Cap a `jti`, so two Caps minted in the same second differ.
- **Security:** an `ActionPolicy` is checked where the action runs (#104). `scopes` were only added to Caps from `ch.mint`, as cek resource selectors, so a Cap from `ch.control`, `registry.mint` or any other door ran without them, and classic (`cek=off`) never checked them. Now the registry checks `scopes`, `roles` and `once` at dispatch, for every Cap, old or new, on every transport; the authenticated principal must hold the scopes, and none goes into a Cap. `once` and `audit` set through `ch.policies.set` also hold for an action registered without `@ch.on`. An action with `once=True` needs a single-use Cap even with `require_cap=False`.
- Examples, recipes and docs call only names and arguments the package has, checked by a gate test (#186). Six examples called `ch.fail.validation`, which does not exist, so a wrong input answered 500; eight home pages answered 500; and the first app in the docs used the removed `ch.scripts()`. `ch.fail.valid(fields)` works without `region=` and `html=`, as the docs say. The workplace docs and three examples signed the room claim once at start, so the app answered 500 when it expired, after 5 to 15 minutes: sign it in each request, or renew it.
- **Breaking:** `Channel.boot` and `create_channel` drop no argument. Next to `config=` they used to ignore most of them silently. `trusted_proxy` now reaches the mount on both hosts, `static_path` and `mount_agent_mcp` on FastAPI (Starlette does not have them and raises, also for a config with `mount_agent_mcp=True`). `mount_agent_mcp=False` wins over a config that says True. `path`, `environment`, `require_cap`, `secret` or `expose_internal_errors` that differ from the config raise `ValueError`, and so does `path` in `mount_channel(app, reg, path=..., config=cfg)`; any other option that cannot be used raises `TypeError`. Without a config, `boot` takes any `ChannelConfig` field, in production too, where `auth_resolver` now works as well. An empty `secret` raises; it used to become a generated one.
- **Security: check your code for `trusted_proxy=True`.** `Channel.boot` used to ignore it next to `config=`, and it now takes effect: the client's address is the first one in `X-Forwarded-For`. Remove it unless your proxy overwrites that header. Without such a proxy, or with one that only appends, a client can send a new address with each request and never reach the rate limit. Starlette now warns at boot, as FastAPI did.
- **Security, breaking:** `environment` is `development` or `production`. Any other name raises in `boot`, `create_channel`, `ChannelConfig` and `UX_CHANNEL_ENV`. `environment="Production"` or `"prod"` used to start a development channel, and `UX_CHANNEL_ENV=staging` a production one that let anyone subscribe to pushes and skipped the WebSocket origin check.
- **Breaking:** `ch.policies.set` raises `ValueError` for an action that is not registered and `TypeError` for anything but an `ActionPolicy`; it adds to the policy of `@ch.on` instead of replacing it, and `ch.policies.get` returns the tuple of both. `ActionPolicy` is frozen, and a plain string for `roles` or `scopes` raises `TypeError` (`roles="admin"` meant the roles `a`, `d`, `m`, `i`, `n`). `require_roles` is removed. A caller with no principal gets `unauthorized`, not `forbidden`, from an action with `roles`.
- `AgentRunner` passes its principal to dispatch. It swapped the registry's `auth_resolver` while its call ran, so other requests at that moment ran as the agent, and two overlapping calls could leave the agent's identity in place.
- An `audit=True` action works after `attach_audit(ch)`; it failed with `bad_request` after the handler had run. `AuditLog(retain=0)` keeps nothing; it kept everything.
- An audit log whose `emit` raises no longer fails an action that ran. The call returned `internal` and was not stored, so a retry with the same `idempotency_key` ran the handler again. Its Result now stands and is stored; the lost record is logged as `audit_failed` and is a security event. `emit` runs last, after the Result is stored and outside the action's lock and `action_timeout_s`, so a slow one does not turn a finished action into a `timeout` that a retry repeats. An `emit` that returns an awaitable (an `async def`, or a lambda or wrapper around one) is an `audit_failed` too; its records were lost without a trace. `ch.audit(...)` reports a lost record the same way, and still raises the error. An action that is unregistered while it runs still leaves its record. An audit record holds `tenant_id` and `roles` instead of every `*_id` claim, which included session ids.
- `registry.needs_cap(action)` says whether dispatch refuses the action without a Cap: `require_cap`, or a policy with `once`. Agents, `tools_for`, MCP and `ChannelTest` mint by it, so they can run a `once` action with `require_cap=False`.
- An action replaced while a before-hook runs is checked against its new policy before the new handler runs. One that is unregistered meanwhile gives `not_found`, not a `KeyError`.
- **Breaking:** a `TypeError` inside an action is a logged 500 `internal`, like any other exception (#229). It was a 400 `bad_request` that sent the exception's text to the client and logged nothing. Arguments are now bound against the signature before the call, and only those that do not fit are a 400. A guest who calls an action with a required `Principal` parameter gets 401 "Please sign in"; that was a 400 too.
- **Security, breaking:** an action parameter whose name starts with `_` is never filled from what the client sent (#234). It keeps its default, and agents are not offered it. Without a default the action raises `TypeError` when it is registered; rename the parameter if the client should fill it.
- **Breaking:** action parameters get the type they ask for, whatever way the action is registered or called (#248): `int`, `float`, `bool`, `str`, `Enum`, `Literal`, `list`, `dict` and unions of them. Before, `"5"` stayed text for an `int` with `ch.on`, in regions, and in every module with `from __future__ import annotations`. A value that does not fit is a 422 `validation` with the field name; it reached the action. Forms work as the browser sends them: one checked box is a list of one, and of a hidden field and a checkbox with the same name the last one counts. Agents see the same types, with the values of an `Enum`.
- `Principal(scopes="a:b")` and a `roles` claim given as one string are one name, not a substring test.
- Two or more processes opening a new `FileStateStore` file at the same moment (serve-dev's ui worker and channel worker) no longer fail with `sqlite3.OperationalError: database is locked` from `PRAGMA journal_mode=WAL`. That pragma reads the file and then upgrades to a write lock; when another process held the lock to switch the same file to WAL, SQLite refused the upgrade at once without calling the busy handler, so the 8 s `timeout=` never applied. On that error the store now waits for the other process's write lock (`BEGIN IMMEDIATE`, which honors `timeout=`) and runs the pragma again, when the file is WAL already. `SQLITE_BUSY` extended codes wait the same way. An open that fails after connecting now closes its connection, so the file is not left locked on Windows.
- Each Channel has its own ticket revocation list, `ch.registry.revocations` (#103). It was one global per process, so a Channel that booted with a Redis URL replaced it and every ticket revoked before worked again. The list is kept in Redis, else in the Channel's shared state store (`FileStateStore`), else in the process; a production boot warns about the last. Two Channels in one process without a shared store no longer share revokes. A revoked ticket stays refused for at least 30 days and any configured ticket age (before, `ch.revoke_ticket` forgot an RTC or workplace ticket after 300 s), and a second revoke never shortens the first, also when two workers revoke at once. It is now recognised by its signed content: before, adding `=` to a revoked ticket, or respelling its last character, made it work again. MCP refuses a session whose workplace ticket is revoked, `POST /mcp/session/revoke` revokes that ticket also when given a `session_id` and stores only a session's ticket or one this Channel signed (before, any string), and an MCP session lasts at most 30 days unless `mcp_session_ttl_s` is longer. `/ws` without topics refuses a revoked ticket, `/ws` no longer runs a message that arrives after a revoke, an open `/rtc/ws` closes on revoke, and a revoke from another thread ends an idle `/push` at once. **Breaking:** `get_revocation_list`, `set_revocation_list`, `bind_ticket_close`, `cancel_ticket_close` and `revoke_workplace_ticket` are removed (use `ch.revoke_ticket`); `revoke_mesh_membership` requires `channel=`; `MeshMembership.claim` takes the Channel; the ticket check functions (`verify_rtc_ticket`, `authorize_push_subscribe`, `claim_from_workplace_ticket`, `resolve_mcp_auth`, ...) take `revocations=`.
- **Security:** `POST /whip/{room}` and `POST /whep/{room}` (`whip_enabled`) run the same origin, ticket, revocation and rate checks as `/rtc` (#109). Before, they checked nothing, so anyone could publish into or read a private room. A WHIP client outside a browser sends its room ticket as `Authorization: Bearer`, which every `/rtc` route now accepts too. A room has one WHIP publisher at a time, bound to its ticket's `sub`: another ticket gets 409, `/rtc` refuses peer ids that start with `whip-`, and `/whep` returns only an offer sent through `/whip`, the newest one. `/whep` on a full room answers 409 instead of 500. On an open `/rtc/ws`, a `signal` always goes to the room and from the peer the socket was let in as; before, its `room` and `from` fields could reach a room the ticket does not cover. The RTC rate limit is one budget per ticket for `/rtc`, `/rtc/ws` connects, `/rtc/ice` (which had none), `/whip`, `/whep` and `/sfu/token`; before, it counted per peer id, identity and room, which the client picks. Without required tickets it counts per client address. That address is now the connection's own (before, always "unknown" on `/rtc`), and `X-Forwarded-For` / `X-Real-IP` are read only with `trusted_proxy=True`. **Breaking:** `client_ip_from_scope` takes the ASGI scope, not headers, and `allow_rtc_traffic` takes `ticket=` instead of `peer=` / `room=`. **Breaking:** a room or peer id may hold only letters, digits, `.`, `_` and `-` (1 to 64). Any other is refused by `sign_ticket` (`ValueError`) and by every route, also one with combining marks (accents, vowel signs), so use an id and not a display name; before, it was cleaned, so a ticket for `org1:23` also opened `org12:3`, and with the Redis store a ticket for `team` could read `team:42`. The WHIP slot is claimed atomically across workers, and revoking the publisher's ticket frees it and stops `/whep`. The four `POST` routes read at most `max_request_bytes`, and check a ticket in the query or its own header first. Every ticket is different: two guests who opened the page in the same second used to hold the same one. A ticket signed before this change is refused, so an open page must reload. Sign one per page or tab. A `/sfu/token` token lives at most `webrtc_ticket_max_age`. A ticket that is not valid text is refused instead of a 500, on push, WebSocket, RTC and workplace tickets. The port in `X-Forwarded-For` is ignored, so an IPv6 client no longer gets a new budget per connection. `preflight_action` no longer takes `trusted_proxy`: pass it the `client_ip`. The public `GET /rtc/metrics` no longer lists room names (the `room_peers:<room>` gauges are gone, `room_peers_max` stays).
- Text typed into a live field (`data-channel-on="input"`) is no longer lost or late (#254). A click or submit within the wait ran before the text it followed, leaving the page lost the text, and of two fields without an `id` in one region only the last one was sent, even with different names. The text now goes out on Enter, on leaving the field, on submit, before another action and on leaving the page, once each time, and an action waits for the answers of the live fields in its component. Two buttons without an `id` but with different args no longer block each other while one runs. `input` waits 300 ms instead of 180 ms, which saves about 30 to 70 % of the calls (simulated) of a person typing at 30 to 60 words a minute; write `delay:180` for the old wait. `change` stays at 180 ms.
- A field that saves on `blur` counts as a live field (#258): an action in its component waits for its answer, and the call survives leaving the page. Leaving the field by clicking a button started both at once, so the action could run without the text. Two `blur` fields without an `id` that share an action no longer block each other for 280 ms, which dropped the text of the second one. Text left while the call of its field still runs is no longer dropped either: the newest one goes out after the answer, or at once when the page is left.
- `MemoryRateLimiter` forgets idle keys. It kept every key it ever saw and refused new ones at `max_keys` (50,000 by default, 20,000 for `/rtc`), so a long-running server ended up answering 429 to every new client until a restart. Each new key now drops up to two of the longest-idle keys whose budget has fully refilled, which are the same as new ones. A new key is refused only when `max_keys` keys were all in use within one refill time.
- **Breaking:** each Channel has its own WebRTC store, `ch.registry.rtc_store` (#230). There was one per process, and it was replaced whenever a Channel with other room settings got a request: with the memory store the other Channel's rooms and waiting signals were gone, and with Redis each replacement left a listener thread behind. Two Channels with memory stores no longer share rooms; with one Redis they still do. `get_rtc_store` takes the registry instead of the config, `handle_rtc_poll` and `handle_rtc_post` take `store=`, and `reset_rtc_store` is gone. The listener thread of a `RedisRtcStore` ends when the store is no longer used or after its new `close()`.
- Each Channel has its own limiter for the room routes, `ch.registry.rtc_limiter`, and with Redis its workers share it. It was one global per process, so two Channels with different `webrtc_rate_per_minute` kept resetting each other's counts. Messages on an open `/rtc/ws` count against `ws_messages_per_minute`, per ticket. `/ws` limits by the client's address behind `trusted_proxy=True`; it counted the proxy. `WsRateLimiter` without Redis forgets idle addresses; it kept every one until a restart.
- `ux_channel.wire` imports each optional codec module (`orjson`, `ujson`, `msgpack`, `cbor2`) once per process. Before, every `encode` / `decode` / `get_codec` asked which engines exist, and Python does not cache a failed import, so each call searched `sys.path` again for every engine that is not installed: about 75 ms per decode on Windows, more under load. An engine installed after the first lookup is now picked up only after a restart. `tests/core/test_wire_fuzz.py` and `scripts/fuzz_wire.py --pytest-budget` run a fixed 4000 inputs (seed 42) with no time budget (`fuzz_for(seconds=None, max_iters=...)`); the test failed whenever its 2 s budget fit 100 iterations or fewer.
- `await registry.async_dispatch(...)` runs async after-hooks (`@ch.after async def ...`) (#91). Before, it raised `AsyncDispatchRequired` ("use async_dispatch") on every action once one was registered. An async hook's Result goes through the same limits, idempotency store and outbound op filter as a sync hook's. Sync `dispatch` still raises `AsyncDispatchRequired` for an async after-hook and never runs it. A cancel that lands while an async after-hook awaits no longer drops a handler's success: the hooks and the idempotency store still finish, and then the caller gets `CancelledError`, so a retry with the same key replays the success instead of running the handler again. This means a cancel or `asyncio.timeout()` after a successful action waits for the async after-hooks, and a hook that never returns blocks shutdown; give a slow async hook its own `asyncio.timeout`. An outside cancel that lands during that wait still ends the task cancelled, also inside `asyncio.timeout()` or a TaskGroup. A second cancel of `async_dispatch` while a sync handler's worker thread still runs no longer frees the idempotency slot early (before, a retry ran the handler again).
- **Security, breaking:** `POST /sfu/token` and `GET /rtc/ice` give credentials to the owner of the room ticket (#177). The SFU token took its identity from the request when the ticket had no `sub`, and let every member publish. It now joins as the ticket's `sub`, or as `guest.` and a random part, and may send media and data only for `sign_ticket(room, publish=True)`; the answer has the `identity` and `canPublish`, and `identity` and `name` in the request are ignored. TURN credentials name the same user, and `sub` and `ttl` in the request are ignored: `UX_CHANNEL_TURN_TTL` sets their life. `ch.media.plugin(mode="sfu")` without `sub` makes a guest of its own instead of the shared `user`. A `sub` that starts with `guest.` raises `ValueError`, there and in `sign_ticket`. `LiveKitSfu` always makes its token itself, also with `livekit-api` or PyJWT installed.
- **Security, breaking:** a room ticket speaks for one owner, its `sub` (#114). A member could read, send and leave under another member's peer id on `/rtc`. With `webrtc_require_ticket` the server now ends each peer id in a part made from the secret, the room and the `sub`; clients read their id from `peer` in the poll or the socket's `hello`, as `ux-webrtc.js` does. An id asked for may have up to 39 characters, and a `sub` over 128 raises instead of being cut. `POST /whip` needs `sign_ticket(room, publish=True)`.
- CI's `law + layout + python gate + rust` job runs the checks once. It called `./verify.sh` and then `./verify.sh --http`, which repeats all of them before the live-peer part, so the job took twice as long as needed and once hit its 30-minute limit. It now calls `./verify.sh --http` only.
- Generated bridge adapters with an npm import mount (#70). `resolveLib()` declared `const Lib = Lib`, which shadowed the import and threw `ReferenceError` on every mount. The `chartjs` preset now imports `chart.js/auto` (the `chart.js` entry has no default export, so the generated `import Lib from` could not load) and draws: its adapter creates the canvas Chart.js needs, maps `labels` / `datasets` / `title` into the Chart.js config, and applies `bridge.update` to the live chart. Its methods are `update`, `destroy`, `reset` and `resize`; `setType` and `setData`, which Chart.js does not have, are gone, also from `ChartBridge` (its `set_kind` sends one `bridge.update`).
- **Breaking:** `POST /hello` (`mount_enhance_routes`) works (#173); it answered 422 to every request. The host now answers with the `session_id` to send as `X-Channel-Session`: the one in the hello while that session is live, else a new random one. A request without that header gets the classic surfaces. Before, it was known by a hash of address and browser, which others can share or compute, and a long id was cut. `X-Channel-Peer-Id` and `peer_id` no longer name a session, and `client_ip` is gone from `project_result_for_request`, `project_after_dispatch`, `handle_hello` and `session_id_from_headers`. The host keeps the 2,000 sessions used last and takes JSON only, like the other POST routes, and refuses a hello over 4 KB (413).
- Presets for packages `widgets.js` registers (leaflet, codemirror, tom-select, flatpickr, sortablejs, swiper, mermaid, quill, lottie-web) no longer write an adapter JS (#71). Loaded after the channel scripts, it replaced the shipped adapter. This follows the `builtins.js` rule from #66, and it is now decided by package key in `create_bridge_package`, so a free-form `--npm lottie-web` cannot shadow it either; the `builtin=` argument of `create_bridge_package` and `render_readme` is gone. The `sparkline` key is covered too. The generated `package.json` no longer names an adapter file that is not written, its peer dependency allows only the major version the adapter works with (`"codemirror": "^5.65.16"`, not `"*"`; npm's current codemirror is 6), `widgets.js` pins flatpickr's CDN copy to 4.6.13, and options a shipped adapter would ignore (`--import-name`, `--global-name`, an `--npm` naming another library) fail with `bridge.shipped_options`. For your own adapter, use another name: `uxchannel bridge preset my-map --npm leaflet`.
- `uxchannel bridge --npm` is parsed as `name[/subpath][@version]`, so scoped packages (`@acme/widget@^1.2.0`) are imported by their full name and mount; before, the import was empty.
- The bridge generator refuses a package, method, import or global name, a whole `--npm` value, or a method name read from `contract.json`, that could inject code into the JS, Python and shell text it writes (`bridge.unsafe_name`). Package names that are not Python identifiers or are Windows device names (`3d-force-graph`, `class`, `nul`) get a `pkg_` folder and a valid class name.
- Destroying a `builtin/confetti`, `particles`, `aurora` or `countup` island empties its host; before, the last frame or number stayed on the page. Destroying a `leaflet` map within 50 ms of its mount no longer throws.
- Apps written by `uxchannel create-app` and the single-file scaffold count with `draft.incr`, so two clicks at once both count. They read the number and wrote it back in two steps. The `Region` docstring and ten examples did the same with a number or a whole dict.
- The `python suite` job in CI takes about 4 minutes instead of up to 30. The test fixture that clears the push bus also empties FastAPI's endpoint caches: they kept the app of every finished test, so each garbage collection was slower than the one before.
- CI runs every Python test folder. A new `python suite` job runs `python/tests` outside `tests/gate` and `tests/core` (which `verify` already runs); before, `tests/state`, `tests/asgi`, `tests/agents`, `tests/workplace` and the rest never ran. Fixes the failures that turned up:
  - `agents(ch).dispatch(..., peer=...)` and `dispatch_peer` with `require_cap` were refused with "subject bind mismatch": they bound the Cap to the peer id, which no principal carries (#68 rule). The Cap is now bound to `principal=` when given, as `tools_for` already did; with no principal it is unbound and single-use (`once=True`). The peer stays attribution only.
  - `from ux_channel.io_adapters import LabDutAdapter, LightsAdapter, ScannerAdapter` now works, as the docs, examples and `scripts/io_channel_soak.py` already wrote it.
  - `Channel.help("public_api")` returned "Unknown topic": the key was normalized to `public-api` but compared with `public_api`.
- `refuse_session_quantity` (the `st.session` write guard) looks inside mappings, lists, tuples, sets and frozensets, up to 8 levels. A nested dict key is one more path segment, so `[{"sku": "x", "price": 96}]` under any session key is refused as `items.price`. A container under a risky key is checked item by item with the same rule as a single value, so numeric ids or skus in it are now refused too: `("1001", "1002")` under `cart.lines` raises `QuantityError`, as `"1001"` alone already did. Store them under a key with no risky segment, or keep them in your database. A `Quantity` anywhere inside is refused. Each container is scanned at most twice, so self-references and shared references stay cheap. Before, any container passed.
- **Security:** one caller cannot use up the idempotency store for the others (#118). With a new `idempotency_key` on each call it could fill all 50,000 places, and every other keyed call got `unavailable` for up to an hour. One caller now holds at most a tenth of the store (`max_per_caller=`), and all calls without a principal together half of it. The store key is now `caller:digest`.
- **Security:** `Principal(id=..., guest=True)` marks a visitor who is not signed in but has an id, for example from a cookie (#156). Each such id had its own tenth of the idempotency store, so ten of them could fill it. Marked guests keep their own Results and share one half of the store with the callers without a principal.
- **Security, breaking:** production starts only when every worker shares the used once-Caps and idempotency keys (#133). The check looked at the settings, so a Redis URL with `auto_redis=False`, one store of two, a `MemoryNonceStore`, or `ActionRegistry.from_config` + `mount_channel` passed it, and another worker or a restart accepted a used once-Cap again. `Channel.boot`, `create_channel`, `from_config` and `mount_channel` now check the stores themselves, and the error names the missing one. `create_channel` builds whichever Redis store you do not pass. Under `cek=require` the Host records once-use in the shared `nonce_store`, also without `Channel.boot`. For a single worker, `allow_memory_stores=True` still accepts memory; production logs once what a second worker or a restart will accept again. `Channel.boot(nonce_store=...)` keeps a store that subclasses `MemoryNonceStore` instead of replacing it without a word; production counts it as memory.
- `create_channel` with a Redis URL but without the `redis` extra installed raises `RuntimeError` naming `ux-channel[redis]` in production, instead of silently keeping nonce, idempotency and push per process. In development it still falls back, now with a warning.
- A once-Cap is single-use across workers and restarts when the Channel has a shared state store. Under the default `cek=require`, the cek-runtime Host recorded once-use in a per-process memory set, so each worker (and each restart) accepted the same once-Cap again, against ADR 0006 and the once/jti policy in AGENTS.md. `Channel.boot` now gives the Host a once backend over `ch.state` when that store is `FileStateStore` or `RedisStateStore`: the jti is written as `cek/once/<jti>` (a `/` key no `st.session` / `st.shared` key can name) with the store's new atomic `set_if_absent(key, value, *, ttl_s)` (one sqlite `BEGIN IMMEDIATE` transaction / Redis `SET NX EX`). The record expires 300 s (clock skew) after the Cap's own `not_after`, so a Cap minted with a longer `not_after` stays refused for its whole life. `FileStateStore.set_if_absent` sweeps expired rows on the same schedule as `expire()`, so once records do not pile up in an app that never writes session values. A store error refuses the Cap ("once store down"). A `MemoryStateStore` keeps the memory once set. Production logs a warning when `ch.state` is another store without `set_if_absent`, since once-use then stays per process. Only `Channel.boot` wires this: `create_channel` / `ActionRegistry.from_config` used directly, and `cek=off` (classic `CapService` + `nonce_store`), are unchanged.
- `RedisRtcStore` joins and signals are atomic across workers. A poller could miss a signal for good when two arrived at once, a poll could undo a reconnect that happened during it, cleaning up could drop a peer that had just come back, and `max_peers` did not hold across workers on a Redis without `EVAL`. Joining a room no longer uses `EVAL`.
- `st.client` ops belong to the dispatch that queued them. `ClientPlane` kept one pending list per Channel, so with concurrent actions one visitor's `st.done()` / `st.client.flush()` could send another visitor's `signal.set` ops, and ops nobody took (ux-behavior's `ChannelClientBackend.set` only queues) piled up forever. The registry now binds a fresh list per dispatch (a ContextVar, shared with a sync handler's worker thread) and appends what is still queued to that dispatch's Result when it succeeds; a failed action (raised or returned `Result.failure`) drops them. **`st.client.set` outside an action dispatch drops the op** (debug log on `ux_channel.state.client`): at import or startup, in a page render, in a bare thread, or in a task the action spawned that runs after the action returned. There is no Result to carry such an op, and queueing it leaked it into another request and grew without bound. ux-behavior's `ChannelClientBackend.set` during a page GET is dropped the same way, without raising, so nothing reaches its diagnostics. Code that called `take()` / `flush()` / `st.done()` outside a dispatch to collect ops queued there now gets none. `st.client.describe()["pending"]` counts only the running dispatch's ops (0 outside one); it is no longer a plane-wide gauge.
- A Redis that takes the connection but does not answer no longer stops a worker for good (#180). Clients that ux-channel makes from a URL wait at most 2 s to connect and 2 s for an answer; the URL can set another `socket_timeout`, and a client you pass in stays as it is. An action whose rate limit cannot be counted gets a 503 `unavailable` and keeps its once-Cap; it was a raw 500. An idempotency claim whose answer was lost is released once Redis answers, instead of blocking its key for an hour. The WebRTC listener connects again after an error; its thread used to end.
- An action with an `idempotency_key` that succeeded does not run again (#184). When its Result could not be stored, the call answered 503 and gave the key back, so the browser's own repeat ran the action a second time. The caller now gets the Result, the key stays taken, and the Redis store writes the Result as soon as Redis answers. The key also stays taken when the response is too large or cannot be encoded, or when an after-hook raises or refuses it. An action that failed still frees its key.
- `FileStateStore` keeps every write when the process forks after opening it (#206), as `gunicorn --preload` does. Once the parent closed the file or ended, the workers wrote into a deleted log: writes that had succeeded were gone, and another reader could get "database disk image is malformed". The store now closes the file before a fork, and the next call opens it again.
- An old push no longer replaces a newer one on the page after Redis stalled (#192). Redis ran the timed-out `PUBLISH` after the later ones, and the page kept the oldest state until the next push. Workers now number their pushes, and a reader drops one that is not newer than the last from that worker on that topic. A push that `publish` reports as failed while it waits is not sent later. Update all workers together: an old one does not read the new message.
- Workers forked from one loaded app (`gunicorn --preload`) get intent-sync and WebRTC messages of other workers. The listener threads ran only in the parent, and the forked sync buses shared one `worker_id`, so each took the others' messages for its own.
- The push bus closes when the app shuts down (#200): waiting pushes get up to 2 seconds, also after SIGTERM, and its threads end. `mount_channel` adds this to the app's lifespan. `PushBus.close()` does the same by hand, and the next push or reader starts the threads again. The Channel's WebRTC store closes too; a Redis client that you passed in stays open. If several apps mount one registry, the last one that shuts down closes it.
- One Redis URL for every Channel backend. `Channel.boot` resolves it once (`redis_url=` > `config.redis_url` > env `REDIS_URL`, the env only with `auto_redis` on) through the new `ux_channel.host.factory.resolve_redis_url`, which `create_channel` also uses. Before, env `REDIS_URL` with no `config.redis_url` (any config not built by `from_env`, such as `development()`) sent nonce, idempotency and push to Redis but left `ch.state` a per-process `MemoryStateStore`, and the env var also turned off the `UXCOMPOSE_STATE_STORE` File store; now `ch.state` is a `RedisStateStore` on that URL. The MCP session store, which read only `config.redis_url`, uses the same URL (`create_channel` records it as `registry.redis_url`). `boot(..., auto_redis=False)` now turns off all automatic Redis wiring, the state store included, even with `config.redis_url` set; before, state went to Redis while nonce stayed in memory. Production boot refuses a Redis state store it cannot use: it raises `RuntimeError` when the store cannot be built, and it pings Redis (2 s timeout) so an unreachable server fails at boot instead of on the first request. The message names the error type only, never the URL or password. In development it still falls back, with an error log and a `RuntimeWarning`, to the `UXCOMPOSE_STATE_STORE` File store when set, else memory. The full order is in `python/docs/state/STATE.md`.
- **Breaking:** an outbox `idempotency_key` belongs to one room, peer and action (#113). `MemoryIntentOutbox` and `RedisIntentOutbox` looked an item up by the raw key, so a second peer using the same key got the first peer's item (args, room, peer id) and its own work was never queued. The same key with other `args` now raises `OutboxError`; before, the new args were dropped. `RedisIntentOutbox.enqueue` writes the item, the queue entry and the key in one transaction, so two workers enqueueing the same new key at once queue it once, and a worker that dies halfway leaves nothing behind. The `workplace_kit` example no longer builds a key from the cart size, which lost repeated adds.
- Per-visitor session values expire. A store may offer `expire(key, ttl_s)` (`MemoryStateStore`, `FileStateStore`, `RedisStateStore` do): an expired key reads as missing and a sweep deletes it, and any write clears a key's expiry (as Redis `SET` does). Each `st.session` write restarts that value's idle life, `ChannelConfig.session_ttl_s` (env `*_SESSION_TTL_S`, default 7 days, 0 = forever). Before, every visitor that wrote once left keys that were never removed, so anonymous traffic grew the store without bound. `st.shared` values never expire. `FileStateStore` adds a nullable `exp` column to an existing file on open. `NoSessionSubject` is an `ActionError` with code `unauthorized`, so a write from an action whose Cap has no subject is a 401 Result instead of a 500 `internal`; the client sees a fixed message, never the key name. A negative `session_ttl_s` is refused at boot. Per-visitor keys written before this release have no expiry until their next write; a durable store kept from that time can be cleared once.
- The FastAPI host 500'd on every request after a fresh install: opentelemetry-api 1.46.0 made `get_logger`'s arguments keyword-only and FastAPI 0.165.1 passes them positionally. The `asgi` / `fastapi` extras (and CI's `requirements-dev.txt`) now require `opentelemetry-api<1.46` until a FastAPI release works with 1.46.
- **Breaking:** `st.session` / `ssr_state(ch).session` values are per visitor. The store key carries the subject of the verified Cap of the running action (`ctx.verified.subject`, now also `ux_channel.host.context.current_verified()` while a handler and its Result encode run). Outside a subject a read returns the default and a write raises `NoSessionSubject`. Inside `reading_as(subject)` (`ux_channel.host.ssr_state`) a page GET reads that visitor's values; writes still need the Cap subject. `st.shared` / `ssr_state(ch).shared` is the explicit app-wide cell, which is what `session` was before. A region pushed to a topic (`ch.live.publish`, `@Region.action(broadcast=...)`, `broadcast_on`) is painted for no visitor, so it shows session defaults, never the acting visitor's values. Mint each visitor's Caps with `sub=` and resolve that visitor as the caller. ux-compose does this with its visitor cookie (ux-compose#151). The payment-agents example keeps one desk for humans and agents in `st.shared`.
- Each Channel has its own WebSocket rate limiter (#67). It was one global per process, set by every `create_channel` / `Channel.boot`: a second Channel replaced the first one's `ws_connect_per_minute` / `ws_messages_per_minute`, and a Channel booted against an unreachable Redis made every `/ws` in the process refuse. `/ws` now reads `registry.ws_limiter`. Channels that share a Redis count per mount path; the workers of one Channel still share a count. `get_ws_limiter`, `set_ws_limiter` and `configure_ws_limiter_from_config` are gone (`ws_limiter_from_config` builds one). `mount_channel` builds this limiter and `rtc_limiter`, both from the registry's config and with the Channel's one Redis, so every way to start a Channel has them (#199): the limits of the config, or 60 connects and 600 messages a minute without one. Before, `ActionRegistry.from_config(cfg)` with `mount_channel` ignored the limits in the config, and `create_channel` without a `config` had none. Set `registry.ws_limiter` before the mount to use your own.
- **Security:** an MCP session belongs to the Channel that minted it (#115). The store was one global per process, so every Channel in the process accepted the ticket, also one with another secret and `agent_token`, and a Channel booted with a Redis URL replaced the store of the others. It is now `ch.registry.mcp_sessions`. In Redis the key names the Channel by its secret, `agent_token` and mount path, so changing one of them ends its sessions there. An open `/mcp/resources/subscribe` stream now ends when its session expires. MCP sessions stored in Redis before this version are not found.
- **Breaking:** `get_session_store` and `set_session_store` are gone; use `ch.registry.mcp_sessions`. `resolve_mcp_auth` takes it as `sessions=`.
- **Security, breaking:** the holder of the MCP `agent_token` can no longer choose who it is (#108). `sub`, `scopes`, `room`, `verticals` and `ttl_s` of `POST /mcp/session` were taken from the request without a limit, so it could act as any user with any scope or role. They now come from `ChannelConfig.agent_principal` and `agent_rooms`; a request may ask for less, more gets 403, and a field it does not know gets 400. An `agent_token` without `agent_principal` stops the boot. Without `agent_rooms` no situation, outbox or room topic can be read.
- **Breaking:** the `X-Channel-Agent-Id` header is not read, and the answer of `POST /mcp/session` has no `workplace_ticket`. `create_mcp_adapter` takes `principal=` instead of `agent_id`, `scopes` and `sub`; `resolve_mcp_auth` takes `config=` instead of `agent_token`; `read_resource`, `list_resources` and `subscribe_info` take `rooms=`.
- **Security:** the call budgets of `AgentPolicy` hold for MCP over HTTP (#117). Every request had its own counters, so `max_calls_per_session` and `max_calls_per_minute` never refused anything there. They now count per MCP session, and together for all calls with the bare `agent_token`, in `ch.registry.mcp_sessions`, so over all workers with Redis. **The defaults, 50 calls per session and 30 per minute, now apply; raise them in your `AgentPolicy` if your agent needs more.** A call is counted before it runs: before, calls that overlapped all passed the limit, also in one process. Opening a session takes one call from the budget of the bare token, and `POST /mcp/session` answers 429 when it is used up. `AgentSession.take_call()` replaces `check_budget()` and `record_call()`.
- A WebSocket rate limiter that raises (for example `WsRateLimiter` with Redis unreachable) now refuses the `/ws` connect (before accept, so a browser sees a refused handshake) and ends an open socket on a message check with close code 1013 and the generic reason "rate limiter unavailable", instead of skipping the limit. The limiter's error text is logged, never sent. `WsRateLimiter(redis_url=...)` that cannot build its Redis client raises instead of silently using a per-process in-memory limiter, and the host factory no longer swallows that error (boot fails instead of running with no WS limit). A WS intent whose dispatch raises (for example the action rate-limit hook with Redis down) gets `dispatch_error` / "dispatch failed" instead of the exception text, which could hold a Redis URL with its password; the RTC signaling socket and the WHIP publish route do the same for a store error ("store unavailable"; the socket closes with 1011 if the first poll fails), while the store's own input errors (`ValueError`, room full) still reach the client. The HTTP IP limiter and the action rate-limit hook already let a limiter error propagate. No config flag is added.
- `MemoryStateStore` and `FileStateStore` take each version from one store-wide sequence that `delete` and `clear` never reset. Before, a key deleted (or cleared) and set again restarted at version 1, so a stale `edit` slot committed over the newer value. `FileStateStore` keeps the sequence in a one-row `kv_seq` table, raised to at least `MAX(ver)` every time the file is opened, so a sequence row that fell behind (restored file, a file last written by an older version) cannot reissue a version. A `COMMIT` that fails now rolls back, so the store keeps accepting writes. `kv(k, v, ver)` is unchanged. `RedisStateStore` compares content and is unaffected.
- **Security:** a tool marked `@agent_tool(dangerous=True)` asks for confirmation however it was registered (#116). `@ch.on`, `@Region.action` and `@pydantic_action` dropped the mark, so an agent whose policy allowed the action ran it without confirmation, and `GET /mcp/tools` did not list it. The mark and the vertical packs now also decide MCP calls: before, they only filtered the list, so an unmarked or out-of-vertical action that the policy allowed could be called. The mark is also found inside a `functools.partial`, and `dangerous=True` stays when the same function, or a wrapper around it, gets another mark without it.
- An agent can read `uid://region/<uid>` over MCP (#224); every region answered 500. The region is painted for the `agent_principal` itself, with the `ctx.scope` and `st.session` values of a tool call. One that needs a `ctx.scope` key the agent does not have is refused with a message. No answer of MCP, tool results included, holds a Cap of the Channel any more, so an agent runs an action only as a tool, under its own policy and confirmation (#228). With `mcp_resource_regions` empty no region can be read. `read_resource` has no `channel=` any more.
- `RedisStateStore` writes are atomic across workers: `change`, `update`, `merge`, `patch`, `incr` and the commit of `edit`. They called `WATCH` on the client, which watches nothing, so two workers writing one key at the same time lost one of the writes without an error. The read and the write now share one watched pipeline. After 16 lost races the call raises `StateConflict` and writes nothing; before, it overwrote the other writer. A broken connection raises redis's own error and is not retried, because the write may already be done.
- A push published from another thread reaches an idle `/push` or `/ws` reader at once. Each subscriber's event loop is recorded at `subscribe_local`, and `MemoryPushBackend.publish` and the `RedisPushBackend` listener hand the item over with `loop.call_soon_threadsafe`. Before, a put from the Redis listener thread, or from a sync action in the threadpool, did not wake the loop, so the reader waited for its keepalive timeout (15 s SSE, 20 s WS). A full Redis subscriber queue now drops its oldest item, the same as the memory backend.
- In an `@ch.on` action, `ctx.scope` (and the scope of the regions it
  refreshes) now holds only what the authenticated principal vouches for:
  its id, `roles` and `*_id` claims such as `tenant_id`. Intent args
  (`tenant_id`, `roles`, `role`, `actor`, a `scope` dict, any `*_id`) no
  longer enter or override it; they are in the new deeply read-only
  `RegionContext.args`, as untrusted client data. `ActionContext.meta` no
  longer copies args, so `ActionContext.key()` reads principal claims only.
- Three small counter races (#142). The WebSocket limiter counts a Redis key and sets its expiry in one transaction, so a connection lost between the two leaves no key behind forever. `PrometheusMetrics` and `InMemoryMetrics` no longer lose an increment when two threads count at once. `edit_retry` of `MemoryStateStore` and `FileStateStore` returns the value it stored, not a newer one from another writer.
- `mount_channel(..., mount_agent_mcp=True)` mounts the agent MCP routes; before, only `config.mount_agent_mcp` did and the argument was ignored. `include_bridge_js` is removed, and an unknown keyword (including through `FastAPIHostAdapter.mount`) raises `TypeError` instead of being dropped.
- **Security:** an MCP confirmation token works once over HTTP too (#111). Used tokens were kept on the `AgentRunner`, which is built anew for each request, so one confirmation allowed any number of calls until the token expired. They are now kept in `registry.nonce_store` until the token has expired, and a store that fails refuses the call.
- `Channel.boot` with a shared state store and no Redis (`FileStateStore`) uses it as `registry.nonce_store` as well, so confirmation tokens, and once-Caps under `cek=off`, are single-use across workers and restarts.
- **Breaking:** `verify_confirm_token(nonce_store=)` takes a `NonceStore` (`use_once`); a `set` or an object with `seen`/`mark` or `check_and_use` no longer works. An `ActionRegistry` without a `nonce_store` accepts no confirmation.
- An error on the Cap or ticket path now raises instead of allowing. `mint_continuation` raises on an unknown `cek` mode or a broken `ux_channel.cek.surface_adapter` import; it no longer falls back to native continuations under `cek=require`. When the revocation store raises, push subscribe, RTC ticket verify, and workplace ticket verify raise, and `POST /mcp/session/revoke` returns 500 instead of reporting the ticket revoked. A topic policy engine that raises, or a confirm-token nonce store that raises, propagates instead of allowing the subscribe or accepting the token.
- `ctx.principal` comes only from `auth_resolver` or `dispatch(principal=)`,
  never from Intent args (#72). A `user_id`, `sub`, `subject`, `principal` or
  `scope` arg no longer becomes the principal, `ctx.subject` / `ctx.user_id`,
  or the identity keys of `ctx.meta` / `ctx.scope`, on sync, async, batch,
  WebSocket and `@ch.on` dispatch. It no longer satisfies `@ch.on(auth=True)`
  or `require_principal`, and a handler `principal` parameter is never bound
  from args. Classic `CapService` now refuses a whitespace-only Cap subject,
  as the cek-runtime Host does.
- **Security:** an action parameter annotated `Principal`, `ActionContext` or `RegionContext`, whatever its name, is filled by the server and never from what the client sent (#171). It could hold client data in a region action, and in any action whose module uses string annotations. This holds for `Optional`, `| None`, `Annotated` and string annotations, on every transport, and tool schemas and the action catalog no longer list these parameters. For a guest a `Principal` parameter keeps its default, and without one the call is refused. An `@ch.on` action with such an annotation now works; it used to answer 400.
- **Breaking:** registering an action raises `TypeError` when a parameter annotation cannot be resolved, for example a type imported only under `TYPE_CHECKING`, or one defined inside a function in a module with string annotations. Define it at module level or import it at runtime. It also raises when `Principal`, `ActionContext` or `RegionContext` is inside a form it does not support, such as `list[Principal]`, a generic alias or a `TypeVar` bound to one; write the type itself or `Principal | None`. Parameters named `ctx` and `principal` are exempt.
- **Security, breaking:** registering an action raises `TypeError` when a client could fill a `Principal`, `ActionContext` or `RegionContext` inside a class the action takes (#202): a field of a pydantic model, dataclass, `TypedDict` (also from `typing_extensions`, and its `extra_items=`) or `NamedTuple`, at any depth, in the model of `pydantic_action`, in a parameter or in `**fields: Unpack[...]`. The client chose who it was there. Take `principal: Principal | None = None` as a parameter of its own. A private attribute of a model and a dataclass field with `init=False` are fine; `exclude=True` does not stop input. A class whose annotations cannot be resolved is refused as well.
- A region action ignores fields it has no parameter for, as `@ch.on` does; it used to answer 400. The logger `ux_channel.host.registry` names such fields at debug level, for every action.
- `ux-bridge.js` is opt-in. `ch.runtime()`, `demo_scripts(ch)` and
  `demo_page(ch, ...)` default to `bridge=False`, and the media plane's
  scripts no longer include it. That script runs any method a `bridge.call`
  op names on a bridged widget, so a page without bridges must not ship it.
  Pages with bridges pass `bridge=True` (as `examples/ux_dom_chartjs` and
  `examples/ux_dom_threejs` now do) or load `bridge_script_tags()` /
  `builtins_script_tags()` / `widgets_script_tags()`, which exist only to
  load bridge adapters and keep loading it. `uxchannel create-app --bridge`
  pages pass `bridge=True`, and the `full` template without `--bridge` no
  longer loads it.
- `data-ux-keep-value` keeps the visitor's live `.value` across a morph or
  outer swap for a `textarea`, or for an `input` of type `password`, `text`,
  `email`, `search`, `tel`, or `url`. Those six types are one class, so Show
  can switch `password` to `text` and the value stays. Textarea matches only
  textarea. A change into or out of the class (`hidden`, `checkbox`, `radio`,
  `file`, `select`, and anything else) restores nothing, and each ignored mark
  logs one console warning. The key is `JSON.stringify` of four strings:
  the closest ancestor `data-channel-id` (or `""`), the form identity, the
  field `name`, and the kind class. Form identity is `id:` plus the form id,
  `name:` plus the form name, `unnamed`, or `none`. Every form is scoped by
  its component, so a form id moving from component a to component b does
  not keep the value. An unnamed form with no component root restores
  nothing and logs one warning, the same as a field with no form and no
  component root. One warning is logged per ignored field per morph. A
  marked field with no `name` restores nothing and logs one warning,
  including inside a form or a component. A field that has a name, inside
  a named form or inside a component, does not log that warning. `id` is
  not the key. Shared keys restore nothing.
  After the fragment is in the DOM, the client writes `el.value` inside its
  own try/catch. A throw while reading or writing one marked field skips
  that field and logs one warning that names the error; the other fields
  continue. The name is `error.message` when that is a non-empty string.
  An empty message uses the constructor name, or `Error` when that name is
  empty. Otherwise the name is `String(error)`, or `unknown error` when
  that throws. The thrown value is the
  second `console.warn` argument. Two fields that throw the same message
  each log a warning; the same field logs one, including when a nested morph
  runs during this one. If Idiomorph throws, the
  error is reported the same way as any other failed morph, and kept values
  for the other fields are still restored. The partial morph is left in
  place. A throw while restoring kept values, including while listing the
  marked fields, only logs that warning. It does not replace a morph error,
  and it does not create an op error when the morph succeeded. The same
  holds when the page has no Idiomorph and the client uses `replaceWith`.
  If the saved element throws while it is being matched, or a node's key
  cannot be decided, that field is not restored and the value is not written
  into a different field. A different field's throw does not clear the
  others. The throw logs the same warning.
  It does not set the value attribute, parse the value, or
  insert a node, and it does not send the value to the server. Focus restore
  is unchanged. The server should paint `value=""` for secrets.
- Before a URL scheme check, both modes strip leading and embedded C0 controls (U+0000–U+001F), U+007F, U+FFFD (html5lib's rewrite of U+0000), and whitespace, then refuse `javascript:`, `vbscript:`, `data:` other than the src image types, and the same schemes `safe_href` already blocks. That applies to `href`, `src`, `action`, `formaction`, `xlink:href`, and SVG `values` / `to` / `from` / `by`, on JSON, SSE, push, WebSocket, and MCP. A kept URL still preserves spaces that are not part of the scheme.
- `animate`, `set`, `animateMotion`, and `animateTransform` are dropped in both modes when `attributeName` is `href`, `xlink:href`, or an `on*` handler, or when `values`, `to`, `from`, or `by` contains a dangerous URL. Semicolon-separated lists, whitespace, and case are included. The names live in `render/drop_names.json` (`animate`, `animate_name`, `animate_url`) and the client copies them.
- An op whose `to_dict()` raises is a noop and an error log, in the morph scrubber and in the outbound href filter. `format_sse` filters every nested `ops` list (`result.result`, `events`, `data`), not only the top-level result.
- The first time html5lib cannot be imported, the process logs one error, `HTML patches refused until installed`, on `ux_channel.render.morph_policy.html5lib`. Later refusals stay quiet.
- A push bus attached for a channel that has not bound one yet inherits that channel's `morph_html_policy` and `navigate_allowed_hosts`. A bus that is already bound is left as it is.
- Off mode still removes `on*`, `srcdoc`, and dangerous URLs. html5lib is a required runtime dependency. If it cannot be imported, or the check cannot run, an HTML patch is refused. A serializer error or nesting deeper than 256 tags is refused and logged. A plain swap, `set_text`, and `navigate` are unaffected. A missing import is a broken install.
- Strict `navigate`, `push_url`, and `redirect` refuse a backslash, tab, newline, or other control character, an http(s) scheme that is not followed by exactly `//`, and an empty hostname. With no request origin only a single-slash relative path is kept, unless the host is on `navigate_allowed_hosts`. The client `safeHref` uses the same character and authority rules. This replaces trusting `urlparse`, which read `https://evil.test\@app.test/` as `app.test`.- `morph_html_policy` left unset is `off`. An explicit blank, whitespace, or any string other than `off` or `strict` raises `ValueError` on `ChannelConfig` and on `UX_CHANNEL_MORPH_HTML_POLICY`. A channel's push bus inherits that policy. A `PushBus` with no channel is strict.
- A serializer error or a fragment nested deeper than 256 tags is an empty morph/swap/toast patch and an error log, not a 500. The strict element names live in `render/drop_names.json` and the client copies that list.
- `set_attr` URL attributes (`href`, `src`, `action`, `formaction`, `xlink:href`, `poster`, and the other URL attributes) go through `safe_href`. Refused on every URL attribute: `javascript:`, `vbscript:`, `file:`, `jar:`, `blob:` except on src-type attributes, `data:` other than the src image types below (including `data:text/html` and `data:image/svg+xml`), any other scheme besides `http`, `https`, `mailto`, and `tel`, and those schemes with whitespace, control-character, or HTML-entity obfuscation (`&#106;`, `&#x6A;`, `&colon;`, `&#38;#106;`, `java&#115;cript:`, and the same shapes). The builder and the Result href sanitizer do this on the server; the client `set_attr` path calls `safeHref` the way `navigate` and `push_url` already do. The server and the client apply the same rule: a dict or a list is refused and is never stringified, and protocol-relative `//` is recognized only after trimming whitespace, so `\x01//x` and `/\t/x` are refused on both. Relative, `http(s)`, `mailto`, `tel`, and empty values still apply. Non-URL attributes are unchanged. `navigate` and `push_url` still refuse protocol-relative URLs.
- Kept on URL attributes: protocol-relative `//cdn/...` URLs. Kept on src-type attributes only (`src` and names ending in `:src`): `blob:` and `data:image/png`, `data:image/jpeg`, `data:image/gif`, `data:image/webp`, `data:image/avif`. The same image and blob values on `href` or `poster` are still refused.
- `set_attr` refuses event-handler names (`on*`, including `onclick`, `onerror`, and `ONLOAD`) and `srcdoc` as a noop (`reason=unsafe_attr`) on every channel patch and push. Markup is not a JavaScript trust marker: `Markup("select({})").format(user)`, `Markup("go(%s)") % user`, and `markupsafe.escape(js)` are refused the same way a plain string is. `data-onclick` is not an event-handler name and is unchanged.
- Dict and list values are refused on the server and the client and are never stringified. `href=["javascript:alert(1)"]`, `href=["https://example.com/a"]`, `src=["data:text/html,…"]`, and `href={"a": 1}` are omitted. Other non-string values are still turned into a string the way `setAttribute` does, so a numeric href is stored as its string form (`1` → `"1"`). The push policy is stored on each channel's bus, not on the process. A channel with no policy is `off` for patches and pushes, over JSON and SSE. Strict is opt-in. A bare `PushBus()` or a stream with no channel is strict. An unknown value, including `strict `, ` strict`, `strcit`, and `on`, raises. `Strict` is not accepted. `set_push_bus()` after boot keeps that channel's policy, and booting another channel does not change it.
- `seq`, `timer.set`, `invoke`, and any other op that carries nested `ops` are href-checked and, when `morph_html_policy` is `strict`, stripped. `PushBus.publish` runs that same filter, using the policy stamped from `ChannelConfig` at boot. A strict `seq(swap(...))` no longer keeps `onerror`, and a nested `javascript:` href is omitted on the way out.
- `morph_html_policy="strict"` strips `swap` HTML with the same rules as `morph` and toast. The default `"off"` removes `on*`, `srcdoc`, and dangerous URLs from swap, morph, and toast, and still carries `<script>` and the rest of the markup. Off is not a sanitizer.
- That strict stripper parses with html5lib (scripting on, so svg/math are foreign content and `noscript` is raw text) and serializes the scrubbed tree. `style` stays raw text in HTML and is dropped in svg/math. If main's regex pass would still change that serialization, or the parser raises, the fragment is empty. `data-*` attributes and custom elements stay.
- html5lib 1.1 was last released on 2020-06-22 and is tracked as a dependency to watch. Both modes import it inside the strip function for an HTML fragment. If the import fails, the parse fails, or a second parse of the cleaned output disagrees, the fragment is refused. Plain text and non-HTML ops still pass when the import is missing. Intake: `python/docs/security/html5lib-intake.md`.
- A message that arrives on the Redis push bus is filtered with that channel's policy before a local subscriber sees it. A raw `onclick` published straight to Redis does not reach `/push` when the policy would have removed it.
- A push from an event loop no longer waits for Redis (#180). `RedisPushBackend.publish` ran the network call on the caller's thread, so a Redis that hangs stopped every request of the worker while an async handler pushed. One thread now sends the pushes of the process in order. On a loop `publish` returns the number of readers in this process; off the loop it waits for Redis, at most 10 s. A push that Redis did not take is logged as `push publish failed topic=...`; by default only a line without the topic was.
- Every push and workplace ticket is different (#157). Two with the same content, signed in the same second, were one ticket, so revoking one member's ticket also locked out the other. A ticket signed before this change is refused, so an open page must reload. **Breaking:** `sign_workplace_ticket` and `issue_mesh_membership` raise `ValueError` for a `sub` over 128 characters; it was cut, which could make one member of two people.
- `format_sse` applies the outbound policy to a bare Result dict and to a `Result` object under `result`. A stream with no channel is strict.
- Under `strict`, `navigate`, `push_url`, and `redirect` keep an absolute http(s) URL only when its host is the request `Host` or `navigate_allowed_hosts`. `//x`, `/\t/x`, `\x01//x`, and `javascript:` stay refused. A push has no request. Policy `off` still uses `safe_href`.
- Every push topic of a worker is subscribed on Redis (#144). A topic added while the listener started, or while Redis was down, stayed local, so pushes from other workers never reached it; now the listener itself joins each topic and retries. On an event loop `PushBus.subscribe` returns a future instead of waiting for Redis; `/push`, `/ws` and the MCP stream await it before they tell the client it is subscribed, so a Redis that hangs holds up that client and not the worker. With `soft_fail=True` (default) a subscribe during an outage no longer raises; with `soft_fail=False` it raises and keeps no queue. Two first subscribers of `RedisPushBackend` or `RedisIntentSyncBus` start one listener, not two, so an intent-sync handler runs once per message. `RedisIntentSyncBus.close()` during the connect leaves no subscription behind.
- The client `set_attr` path refuses the same `on*` and `srcdoc` names the server drops.
- The server removes `on*`, `srcdoc`, and dangerous URLs (`javascript:`, `vbscript:`, `data:text/html`, and a control character in a URL attribute) from morph, swap, and toast in every mode, on JSON, SSE, `/push`, `/ws`, MCP, Redis-forwarded items, and `format_sse`. This is a security fix against main `83a580a`, where off mode left that markup unchanged. Off still carries `<script>` and other markup and is not a sanitizer: apps must escape user HTML or set `morph_html_policy="strict"`. The client removes the same vectors again before insertion. If either check cannot run, the fragment is refused.

## 0.1.2 — dead-code cleanup

- Version bump 0.1.1 → 0.1.2 (patch: no runtime behaviour change; version strings in
  `pyproject.toml`, `VERSION`, `_version.py`, client JS `VERSION`, docs, and the
  conformance `package_version` provenance field).
- Removed unused imports across `python/src` (about 460, all non-`__init__` modules).
  `__init__.py` re-exports are untouched. `protocol/encode.py` keeps its
  `Go`/`Navigate` re-export, now marked `# noqa: F401`.
- Removed unreachable code: the second `raise RuntimeError` after the
  `try/finally` in `ActionRegistry.dispatch` (`host/registry.py`), the dead
  `else: ticket_err = None` after a returning `try` in `security/push_security.py`,
  and the no-op `staticmethod(paginate) if False else paginate` assignment in
  `devtools/enterprise.py`.
- `asgi/starlette.py`: dropped the unused `allowed_origins` / `enforce_same` locals.
  Origin checks were already enforced (fail closed) by `asgi.pipeline.preflight_action`;
  new `tests/security/test_starlette_origin.py` locks that for the Starlette adapter.
- f-strings without placeholders made plain strings (3 sites).
- Examples: `composites_demo` no longer has the broken `class ux-dom:` rename
  (now `DomNode`); `plugins_demo` and `ux_dom_threejs` import from
  `bridge_api` after `from __future__` (they failed to import before).
- Kept on purpose: `tb` in `host/stores.py` `__exit__`/`__aexit__` (protocol
  signature); the F821 hit in `scaffold/region_cli.py` is inside a template string.
- New locks: `tests/core/test_no_unused_imports.py`, `tests/core/test_dead_code_removed.py`.

## 0.1.1 — remove deprecations

- Version bump 0.1.0 → 0.1.1 (patch: no runtime behaviour change; docs, version strings, regenerated conformance provenance and harness) (`pyproject.toml`, `_version.py`, client JS
  `VERSION` in `static/*.js`).
- Docs no longer teach removed shims: `ch.button` / `ch.page`
  DeprecationWarning note (DX.md), root `ux_channel.region_component` /
  `ux_channel.regions` shims (TERMINOLOGY.md), "legacy shims" (ONTOLOGY.md,
  NAMING.md). The code paths were already gone.
- New lock `tests/gate/test_no_deprecations.py`.
- Conformance: `expected/cxb/index.json` `package_version` is now read from the
  oracle's `ux_channel.__version__` at regeneration (was hard-coded `0.1.0`).
  Regenerated with 0.1.1: all 14 `.cxb` blobs are byte-identical; only the
  provenance field changed. The suite id `ux-channel-cxb-expected-0.1` is the
  fixture-format version and stays. Harnesses no longer search stale
  `ux-channel-0.1.0` zip paths; the oracle is in-repo `python/src`
  (override: `UX_CHANNEL_SRC`).
- `.gitignore`: `soak-report.json` (written by the soak test).

## 2026-09-24 — cek-host 0.2.0 floor

- Required deps are `cek-host>=0.2.0` and `cek-surface>=0.2.0`.
  Versions before 0.2.0 teach `cek_host.legal`. Do not pin them.
  `0.1.0`, `0.1.2`, and `0.1.3` are yanked. An exact pin still installs them.
  The git pin of cek-python `0626a10` is gone.
- `require_cek_min` refuses a Host older than 0.2.0.
- HMAC `previous_secrets` is still classic CapService only. 0.2.0
  did not add that API.

## 2026-09-12 — Soft: Python >=3.14 floor (match compose/dom)

- Pin-lockstep: Poetry `python = ">=3.14,<4"` (compose-open, not ux-dom
  `<3.15`), classifiers 3.14, mypy `python_version = 3.14`. Ruff was
  already `target-version = "py314"`. CI runs 3.14.
- Docs / README / CONTRIBUTING leftover 3.10 floor claims raised.
  No scaffold `python_requires` 3.10 existed.
- KEEP: Cap / `Channel.boot` / `mount_channel`. `asgi/fastapi.py` not
  gutted. Soft 1–4 leftover-teach not redone. #17 thin-boot stays closed.

## 2026-09-12 — Soft 4: response HTML helpers via ux_dom.response

- Leftover: `render/response.py` (`HTMLResponse` / `html_response` /
  `render_content`). Channel does not own response HTML helpers that
  belong to ux-dom. Live owner is `ux_dom.response` when present;
  leftover clone if absent. No hard ux-dom dep. No root `__all__` names.
- KEEP: `mount_channel`, isolation/`wire/`, Cap HTTP door, ASGI Cap
  surface (`asgi/fastapi.py` not gutted). Soft 3 kit teaching is not
  in this change.
- Plan: ux-compose#76 ownership map (KEEP-HEAD) S4 contract.

## 2026-09-12 — Soft 3: demote kit teaching (honesty)

- Leftover: `ChannelComponent` / `components/` kit teaching is **not Cap product**,
  **not a sixth product**. Product UI is ux-dom + `ch.control`.
  Do not port into compose `kit/`.
- Teaching / encyclopedia leftover-teach. Kit code kept (YAGNI teaching).
  Isolation/`wire/` / `mount_channel` untouched. Soft 4 (`render/response.py`)
  not in this change.
- Plan: ux-compose#76 ownership map (KEEP-HEAD) S3 contract.

## 2026-09-12 — Soft 2: create-app honesty (lab, not product)

- Leftover: `uxchannel create-app` is a lab FastAPI scaffold, **not the product Cap door**.
  Product create-app is `uxcompose create-app` (Clock A). Cap HTTP door is
  `mount_channel` (KEEP). Do not gut `asgi/fastapi.py`.
- CLI help / DX strings / generated README leftover-teach. Verb kept.
  Isolation/`wire/` untouched. Soft 3–4 not in this change.
- Plan: ux-compose#76 ownership map (KEEP-HEAD) S2 contract.

## 2026-09-11 — Soft 1: HTML lower via ux-dom when present

- `lower_html` / `to_html` / ChannelComponent HTML paths prefer ux-dom
  serialize / escape (pin e8be99a) when importable.
- Stdlib `html.escape` if ux-dom is absent. No hard ux-dom dep.
  No root `__all__` names.
- Leftover teaching: channel does not own HTML. Live owner is ux-dom
  when present. Do not teach the channel HTML clone as the product path.
- KEEP: `mount_channel`, isolation/`wire/`, Cap HTTP door, ASGI Cap
  surface (`asgi/fastapi.py` not gutted). Soft 2–4 not in this change.
- Plan: ux-compose#76 ownership map (KEEP-HEAD).

## 2026-09-11 — Cut C: empty Content-Type fail-closed

- Python HTTP `/action` and `/batch` require a declared JSON or form
  `Content-Type`. Missing / empty is `bad_request` (was fail-open
  leftover: `http_action_content_type_ok(None)=True`).
- CXB Content-Type stays `bad_request`. JSON / form / charset params
  unchanged. Public verbs unchanged. Compose Kit/helpers untouched.
- Lock: `python/tests/gate/test_http_surface_honesty.py` + live FastAPI
  post without CT.

## 2026-09-11 — Cut A: leftover teaching + `_ch_g0` absence

- Encyclopedia names Cuts 1–2 leftovers as leftovers (compose Cut 4
  pattern). Live: `uxchannel` → `ux_channel.devtools.cli:main`;
  `ops/` + `enhance/` mapped (`ops/` ≠ `protocol.ops`); region CLI in
  `scaffold/region_cli.py`.
- Leftover (never existed / retired): `ux_channel.cli:main`, fashion
  `cli/`, `host/region_cli.py`, unmapped `ops/`/`enhance/` ghosts.
- Delete `host/_ch_g0.py` (1-line PLACEHOLDER transport stub). Not a
  product. Absence lock + leftover teaching. Do not map a ghost.

## 2026-09-11 — Cut 2: ghosts + region ownership

- Map `ops/` (Wave A composition, L3) and `enhance/` (additive
  envelopes, L4) onto `PACKAGE_MAP`. They were on disk and gated,
  but invisible to layout. Lock: every on-disk package must be mapped.
- Move `uxchannel region` body `host/region_cli.py` →
  `scaffold/region_cli.py`. Public verb names unchanged; argv
  dispatcher stays `devtools.cli`. Runtime `host.regions` stays L2.

## 2026-09-11 — Cut 1: CLI honesty (console script)

- Poetry script `uxchannel` now points at the live owner
  `ux_channel.devtools.cli:main` (was `ux_channel.cli:main`, which
  did not exist). Public CLI verbs unchanged. No `cli/` package.
- Gate lock: the script target must import-resolve to that live `main`.

## 2026-09-09 — FileStateStore (serve-dev sqlite)

- `FileStateStore` in `host.stores`: JSON sqlite WAL, same StateStore
  protocol as Memory. Values JSON (`default=str`), matching Redis —
  not pickle.
- `Channel.boot` opens it when `UXCOMPOSE_STATE_STORE` is set and
  `REDIS_URL` is not. Explicit `state=` and Redis still win.
- `change()` uses `BEGIN IMMEDIATE` so two processes cannot lose
  increments (ui + channel workers).
- Compose serve-dev prepares the path; Channel owns the class (ADR
  0006 on ux-compose).

## 2026-09-01 — Organization: core in host, L4 lazy, FastAPI is an adapter


- `Channel.__init__` attaches only L2 core (regions, flow, live, document,
  enterprise mint policy). Cap plane = `cek/` (cek-runtime Host façade);
  `arch` deleted cut #4. `ch.webrtc` / `ch.media` / `ch.bridge`
  attach on first attribute access. Public names unchanged.
- `bridge/__init__.py` is PEP 562 lazy so `bridge.plugins` (Door D hub)
  does not import `bridge_plane` at factory boot.
- One-page PE map: `python/src/ux_channel/LAYERS.md`. Encyclopedia
  `python/docs/start/LAYERS.md` points at it.
- START_HERE / README / MENTAL_MODEL lead with the protocol, then HTTP.
  FastAPI stays `asgi/` (Door F).
- Gate: headless boot must not import L4 planes; lazy planes are
  idempotent; ux-compose frozen import paths exist.
- No package moves. No public-API renames. Compose `wire/` untouched.

## 2026-09-01 — Adapter residuals + island kernel

- `ux-bridge.js`: one `scan`; `hostFor` reads `op._el` first.
- `bridge.update` is generic: `adapter.update` → `handle.update` → remount.
  Same idea as `bridge.call` (`adapter.call` → `handle[method]`).
- Stock packs no longer re-wrap `update`/`call`. Methods live on the handle.
- Pack files: `adapters/builtins.js` (`builtin/*`) and `adapters/widgets.js`
  (vendor names). Shims `ux-fx.js` / `ux-ui.js` removed.
- `builtin/confetti`: `destroy` drops the resize listener; `rain` honors `raining`.
- `lottie-web` lives in widgets.js; `handle.update` remounts on the real host.
- Spotlight overlay is pack-private class `.ux-spotlight`.
- Kit: `builtins_script_tags()` / `widgets_script_tags()`.
- Docs teaching keys follow the running package `chart.js` (`CHART_PACKAGE`).
  Folder / CLI slugs (`chartjs`) stay.
- Public surface unchanged: `register` / `apply` / `scan` / `instances` / `version`.

## 2026-08-31 — Door H: closed core, four doors

- Browser runtime is a closed core. Python (or a driver) mints `Result.ops[]`.
  JS only applies. New client behaviour enters through doors, not new
  `applyOp` cases: `registerOp`, `on` (beforeApply / beforeOp / afterOp /
  afterApply), `configure` (existing error-plane knobs), `uxBridge.register`.
- Client bag is `uxChannel.signals`, written only by `signal.set`.
  No `store` alias.
- Persist is the existing Python flag: `st.client(..., persist=True)` after
  `state(ch, allow=[...])`. JS writes `localStorage["channel:sig:"+path]`
  and silently hydrates that prefix on boot (`SIG_PREFIX.length`, not
  `slice(8)`). No hydrate / restore-focus body attrs or configure knobs.
- Morph focus/scroll restore stays always-on. It is not persist.
- Docs: `docs/reference/client-runtime.md`, EXTENSIONS Door H, LONGEVITY
  Door H, `python/docs/client/JS_RUNTIME.md`, FEATURES §4.1 / §6,
  `python/docs/state/STATE.md` (dead `PLANES.md` link → state-planes),
  `python/docs/ts-client.stub.d.ts` (`registerOp`, `signals`).
- Test: `test_js_runtime_multi_load.py::test_client_runtime_doors`.
- Python `ClientPlane` / persist minting unchanged.

---

## 2026-08-28 — Live field latest-wins

- `input` / `change` on the same control abort the in-flight Intent
  (AbortController already on `postIntent`). Replaced Results do not
  morph and do not toast timeout. Click / swipe / longpress still drop
  while in-flight.
- Docs: JS_RUNTIME live fields. Test: `test_js_live_field_last_wins.py`.

---

## 2026-08-27 — Signal → Intent

- Client: `data-channel-on` grammar (`delay:`, `threshold:`, `throttle:`, `once`).
- Signals: click, change, input, blur, longpress, swipe.*; synth horizontal|vertical.
- Form attach on control signals; inherit on/target.
- No `data-channel-swipe*` / `on-debounce` / `on-threshold` attribute families.
- Docs: `python/docs/client/JS_RUNTIME.md`, `python/docs/FEATURES.md` §1.3b.

---

## 2026-08-15 — Enhance runtime wiring

- `enhance/attach.py` — HandshakeRegistry + SessionRecorder façade on Channel
- `enhance/asgi_wire.py` — pure helpers for hello + post-dispatch project
- `asgi/enhance_routes.py` — `POST {path}/hello` without editing core fastapi.py
- `Channel.boot` attaches enhance plane (opt-out: `config.enhance=False`)
- `ch.enhance.mint_continuation` mints real attenuated Caps
- Gate: `python/tests/gate/test_enhance_runtime.py` (8 passed)
- Classic IR 0.1 clients unchanged

---

## 2026-08-15 — Enhance plane activation

- Host handshake: `HandshakeRegistry` / `PeerSession` project Result.ops via PeerHello surfaces
- Real DOM drivers: `static/ux-peer-dom-drivers.js`
- Demo: `demos/enhance_search/`
- Waves A–G remain additive; classic IR 0.1 unchanged
