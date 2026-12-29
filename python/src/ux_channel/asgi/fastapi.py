"""FastAPI host adapter — production-capable Channel HTTP surface.
Optional FastAPI host that mounts:
  - POST {path}/action   — Intent → Result
  - GET  {path}/health   — liveness (safe by default)
  - GET  {path}/ready    — readiness (registry present)
  - GET  {path}/static/* — client JS
Production extras (via ChannelConfig):
  - Content-Length / body size guards
  - Origin / same-origin…"""

from __future__ import annotations

from ux_channel.protocol import serde as _serde
from ux_channel.wire.negotiate import encode_http_body
from ux_channel.wire.core import MEDIA_TYPES

import functools
import hmac
import logging
import math
import secrets

from pathlib import Path
from typing import Any, Mapping, Optional, Union
from urllib.parse import quote

from ux_channel.asgi.core import limited_body
from ux_channel.asgi.routes import add_route
from ux_channel.asgi.pipeline import (
    check_body,
    content_type_error,
    headers_from_starlette,
    is_form,
    json_object,
    origin_refused,
    preflight_action,
    rate_limited,
    warn_without_forms,
)
from ux_channel.asgi.starlette import form_body, form_response, html_response, refused_form
from ux_channel.host.config import mount_path
from ux_channel.host.factory import connect_stores
from ux_channel.host.off_loop import join_through_cancel, off_loop
from ux_channel.host.registry import ActionRegistry
from ux_channel.transport.push import (
    close_channel_at_shutdown,
    registry_push_bus,
    stream_filter_args,
)
from ux_channel.security.ratelimit import address_limiter, client_ip_from_scope
from ux_channel.security.security import warn_trusted_proxy
from ux_channel.protocol.types import Intent, Result, typed
from ux_channel.devtools.trace import FrameKind, get_tracer

_log = logging.getLogger(__name__)
# Generic close reason: the limiter's own error text can hold a Redis URL.
_LIMITER_DOWN = "rate limiter unavailable"
# What the room routes turn off in add_route.
_ROOM_ROUTE = {
    "header": "WHIP clients and servers use them too; a ticket lets in, or the Origin where none is required",
    "limit": "the room gate counts per ticket: webrtc_rate_per_minute",
}


def _rtc_store_error(exc: Exception) -> str:
    """Client text for an RTC store error: input checks pass through, the rest is logged."""
    if isinstance(exc, (ValueError, OverflowError)):
        return str(exc)
    _log.exception("rtc store call failed")
    return "store unavailable"

try:
    from fastapi import APIRouter, FastAPI, Request, Response, WebSocket
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "ux_channel.asgi.fastapi requires FastAPI. "
        "Install with: pip install 'ux-channel[fastapi]'"
    ) from exc

CHANNEL_JSON = MEDIA_TYPES["json"]  # default; binary via Accept/Content-Type

def _trace_authorized(request: Request, config: Any) -> bool:
    """For every operator route: the trace_token (Bearer or ?token=).

    Without one configured: only if the config says development, and not from another site.
    """
    token = getattr(config, "trace_token", None)
    if not token:
        development = getattr(config, "environment", None) == "development"
        return development and origin_refused(headers_from_starlette(request.headers), config) is None
    scheme, _, bearer = (request.headers.get("authorization") or "").partition(" ")
    given = [request.query_params.get("token") or ""]
    if scheme.lower() == "bearer":
        given.append(bearer.strip())
    return any(hmac.compare_digest(g.encode(), token.encode()) for g in given)


def static_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "static"


class FastAPIHostAdapter:
    name = "fastapi"

    def mount(
        self,
        app: Any,
        registry: ActionRegistry,
        *,
        path: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        return mount_channel(app, registry, path=path, **kwargs)


def mount_channel(
    app: Union[FastAPI, Any],
    registry: ActionRegistry,
    *,
    path: Optional[str] = None,
    static_path: Optional[str] = None,
    config: Any = None,
    trusted_proxy: bool = False,
    mount_agent_mcp: Optional[bool] = None,
) -> APIRouter:
    """
    Mount Channel routes + static assets.

    Parameters
    ----------
    path:
        Default ``config.path``. One that differs from it raises ``ValueError``.
    config:
        The registry's ChannelConfig, if it has none yet. One that says something
        else than the registry's raises ``ValueError``.
    trusted_proxy:
        Honor X-Forwarded-For only when behind a known reverse proxy.
    mount_agent_mcp:
        Mount the agent MCP routes under ``{path}/mcp``. Default
        ``config.mount_agent_mcp``; True or False here wins over it.
    """
    path = mount_path(path, registry.config or config)
    config = connect_stores(registry, config)
    if mount_agent_mcp is None:
        mount_agent_mcp = bool(getattr(config, "mount_agent_mcp", False))
    static_path = static_path or f"{path}/static"

    max_request = int(getattr(config, "max_request_bytes", 256_000) or 256_000)
    health_list = bool(getattr(config, "health_list_actions", False))
    trace_http = bool(getattr(config, "trace_http", False))
    if trusted_proxy:
        warn_trusted_proxy(True)
    warn_without_forms()

    ip_limiter = address_limiter(config)

    if registry.ws_limiter is None:
        from ux_channel.transport.ws_limits import ws_limiter_from_config

        # One that cannot be built fails the mount; /ws never runs unlimited.
        registry.ws_limiter = ws_limiter_from_config(config, redis_url=registry.redis_url)
    if registry.rtc_limiter is None:
        from ux_channel.realtime.webrtc import rtc_limiter_from_config

        registry.rtc_limiter = rtc_limiter_from_config(config, redis_url=registry.redis_url)

    registry_push_bus(registry)
    close_channel_at_shutdown(app, registry)
    router = APIRouter(prefix=path, tags=["ux-channel"])

    async def is_revoked(ticket: str) -> bool:
        """For a stream that is open already."""
        listed = registry.revocations
        return bool(ticket) and await off_loop([listed], listed.is_revoked, ticket, lane="stream")

    async def let_in(check: Any, *args: Any, ticket: Optional[str], **options: Any) -> Any:
        """``check`` of a request: whether its ticket is revoked, and its ``limiter`` and ``store`` if any."""
        listed = registry.revocations
        call = functools.partial(check, *args, ticket=ticket, revocations=listed, **options)
        stores = [listed if ticket else None, options.get("limiter"), options.get("store")]
        return await off_loop(stores, call, lane="connect")

    @router.post("/action")
    async def uid_action(request: Request) -> Response:
        ip = client_ip_from_scope(request.scope, trusted_proxy)

        fail = preflight_action(
            headers_from_starlette(request.headers),
            config=config,
            ip_limiter=ip_limiter,
            client_ip=ip,
        )
        if fail is not None:
            result, status, extra = fail
            hdrs = {k.decode(): v.decode() for k, v in extra} if extra else None
            return refused_form(request, result, status, hdrs) or JSONResponse(
                result.to_dict(),
                status_code=status,
                media_type=CHANNEL_JSON,
                headers=hdrs,
            )

        accept = (request.headers.get("accept") or "").lower()
        want_html = "text/html" in accept and CHANNEL_JSON not in accept

        try:
            raw = await limited_body(request, max_request)
        except ValueError:
            result = Result.failure("payload_too_large", "request too large")
            return refused_form(request, result, 413) or JSONResponse(
                result.to_dict(), status_code=413, media_type=CHANNEL_JSON
            )
        try:
            form = is_form(request.headers.get("content-type"))
            body = check_body(await form_body(request)) if form else json_object(raw)
        except Exception as exc:
            result = Result.failure("bad_request", f"invalid request body: {exc}")
            return refused_form(request, result, 400) or JSONResponse(
                result.to_dict(), status_code=400, media_type=CHANNEL_JSON
            )

        try:
            intent = Intent.from_dict(body)
        except Exception as exc:
            result = Result.failure("bad_request", f"invalid intent: {exc}")
            return refused_form(request, result, 400) or JSONResponse(
                result.to_dict(), status_code=400, media_type=CHANNEL_JSON
            )

        tr = get_tracer()
        tr.emit(
            FrameKind.HTTP,
            f"POST action {intent.action}",
            request_id=intent.request_id,
            action=intent.action,
            detail={"path": str(request.url.path), "client": request.client.host if request.client else None},
        )
        result = await registry.async_dispatch(intent, request=request, client=ip)
        if result.meta is not None and intent.request_id:
            result.meta.setdefault("request_id", intent.request_id)

        # SSE progressive / single-chunk stream
        if "text/event-stream" in accept or getattr(intent, "accept_stream", False):
            from ux_channel.transport.stream import ResultStream, format_sse
            from fastapi.responses import StreamingResponse

            async def gen():
                stream = ResultStream()
                policy, hosts = stream_filter_args(registry)
                origin = request.headers.get("host")
                yield format_sse(
                    stream.chunk(
                        result,
                        done=True,
                        policy=policy,
                        allowed_hosts=hosts,
                        origin_host=origin,
                    ),
                    policy=policy,
                    allowed_hosts=hosts,
                    origin_host=origin,
                )

            return StreamingResponse(gen(), media_type="text/event-stream")

        if want_html:
            return await form_response(request, registry, intent, result) if form else html_response(result)

        status = _status_for(result)
        headers: dict[str, str] = {}
        ra_h = _retry_after_header(result, status)
        if ra_h is not None:
            headers["Retry-After"] = ra_h
        # HTTP /action is JSON only (CXB stays a library codec).
        blob = encode_http_body(
            result.to_dict(),
            accept=CHANNEL_JSON,
            content_type_in=CHANNEL_JSON,
        )
        from ux_channel.wire.negotiate import response_headers_for

        headers.update(response_headers_for(blob))
        return Response(
            content=blob.data,
            status_code=status,
            media_type=blob.media_type,
            headers=headers or None,
        )

    @router.post("/batch")
    async def batch_action(request: Request):
        """Dispatch the ``intents`` of the body in one round-trip (max 16 by default).

        Each entry, and each retry of one, counts as a call of its address: it is as much
        work as an ``/action``.
        """
        from ux_channel.transport.batch import dispatch_batch_async, DEFAULT_MAX_BATCH

        ip = client_ip_from_scope(request.scope, trusted_proxy)

        def refusal(fail) -> Response:
            result, status, extra = fail
            return JSONResponse(
                result.to_dict(),
                status_code=status,
                media_type=CHANNEL_JSON,
                headers={k.decode(): v.decode() for k, v in extra},
            )

        fail = preflight_action(
            headers_from_starlette(request.headers),
            config=config,
            ip_limiter=ip_limiter,
            client_ip=ip,
            route="/batch",
            forms=False,
        )
        if fail is not None:
            return refusal(fail)
        try:
            raw = await limited_body(request, max_request)
        except ValueError:
            return JSONResponse(
                Result.failure("payload_too_large", "request too large").to_dict(),
                status_code=413,
                media_type=CHANNEL_JSON,
            )
        try:
            body = json_object(raw)
            items = typed(body, list, "intents")
            if items is None:
                raise ValueError("intents is missing: the list of Intents to run")
            # All of them before the first one runs: no half-done batch.
            intents = [Intent.from_dict(item) for item in items]
            options = {
                "merge_ops": typed(body, bool, "merge_ops", default=True),
                "stop_on_error": typed(body, bool, "stop_on_error", default=False),
                "retry_retryable": typed(body, bool, "retry_retryable", default=False),
                "max_retries": typed(body, int, "max_retries", default=1),
                "retry_backoff_ms": typed(body, float, "retry_backoff_ms", default=50),
                "retry_backoff_max_ms": typed(body, float, "retry_backoff_max_ms", default=5000),
                "retry_backoff_strategy": typed(body, str, "retry_backoff_strategy", default="fixed"),
                "retry_backoff_factor": typed(body, float, "retry_backoff_factor", default=2.0),
                "retry_after_mode": typed(body, str, "retry_after_mode", default="max"),
                "retry_require_idempotent": typed(body, bool, "retry_require_idempotent", default=True),
            }
        except Exception as exc:
            return JSONResponse(
                Result.failure("bad_request", f"invalid batch: {exc}").to_dict(),
                status_code=400,
                media_type=CHANNEL_JSON,
            )
        max_items = DEFAULT_MAX_BATCH
        if ip_limiter is not None:
            max_items = min(max_items, int(ip_limiter.burst))  # more would never fit: a 413, not a 429
        if 1 < len(intents) <= max_items:
            fail = rate_limited(ip_limiter, ip, cost=len(intents) - 1)  # the first one is paid
            if fail is not None:
                return refusal(fail)
        out = await dispatch_batch_async(
            registry,
            intents,
            request=request,
            client=ip,
            max_items=max_items,
            may_retry=lambda: rate_limited(ip_limiter, ip) is None,
            **options,
        )
        from ux_channel.protocol.error_map import batch_http_status

        status = batch_http_status(out)
        # Prefer meta.http_status when enrich already set it
        meta = out.get("meta") if isinstance(out.get("meta"), dict) else None
        if meta and isinstance(meta.get("http_status"), int):
            status = int(meta["http_status"])
        resp_headers: dict[str, str] = {}
        # Prefer worst item / envelope meta.retry_after; else 429 default
        ra_h = None
        try:
            from ux_channel.transport.backoff import extract_retry_after_s, parse_retry_after

            meta = out.get("meta") if isinstance(out, dict) else None
            if isinstance(meta, dict) and meta.get("retry_after") is not None:
                ra_h = parse_retry_after(meta.get("retry_after"))
            if ra_h is None and isinstance(out.get("batch"), list):
                for item in out["batch"]:
                    s = extract_retry_after_s(item)
                    if s is not None:
                        ra_h = max(ra_h or 0.0, s)
            if ra_h is not None:
                resp_headers["Retry-After"] = str(math.ceil(ra_h))
            elif status == 429:
                resp_headers["Retry-After"] = "5"
        except Exception:
            if status == 429:
                resp_headers["Retry-After"] = "5"
        return JSONResponse(
            out, status_code=status, media_type=CHANNEL_JSON, headers=resp_headers or None
        )

    @router.get("/metrics")
    async def metrics_endpoint(request: Request):
        """Prometheus text if app.state.ux_channel_metrics is set."""
        if not _trace_authorized(request, config):
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        m = getattr(app.state, "ux_channel_metrics", None)
        if m is None or not hasattr(m, "render_prometheus"):
            return Response("# no metrics configured\n", media_type="text/plain")
        return Response(m.render_prometheus(), media_type="text/plain; version=0.0.4")

    @router.get("/catalog")
    async def action_catalog_endpoint(request: Request):
        """List registered actions (only in development, or with health_list_actions)."""
        if not health_list and getattr(config, "environment", None) != "development":
            return JSONResponse({"ok": False, "error": "catalog disabled"}, status_code=404)
        from ux_channel.host.action_catalog import action_catalog
        return {"ok": True, "actions": action_catalog(registry)}

    @router.get("/docs/howto")
    async def docs_howto_pointer():
        """Pointer for humans — the docs live in the repository, under python/docs/."""
        return {
            "ok": True,
            "message": "The docs are in the ux-channel repository",
            "docs": [
                "python/docs/README.md",
                "python/docs/start/HOW_TO.md",
                "python/docs/start/API.md",
                "python/docs/start/COOKBOOK.md",
                "python/docs/production/PRODUCTION.md",
                "python/docs/core/RESULT.md",
                "python/docs/dx/INSPECTOR.md",
            ],
        }

    @router.get("/version")
    async def version_endpoint():
        """Package + protocol version (safe for probes and client skew checks)."""
        from ux_channel.devtools.info import package_info
        return package_info(registry)

    @router.get("/health")
    async def health() -> dict[str, Any]:
        """Liveness — safe for public probes (no secrets, optional action list)."""
        from ux_channel.asgi.pipeline import health_payload

        return health_payload(registry, health_list=health_list, path=path)

    @router.get("/push/{topic}")
    async def push_stream(topic: str, request: Request):
        """SSE subscribe for server-push Results.

        Authorization (see ux_channel.push_security)::

          - public topic prefixes (default ``public.*``) when push_allow_public
          - signed push ticket (?ticket= or X-Channel-Push-Ticket)
          - shared push_token (Bearer or ?token=)
          - if push_require_auth is False (dev default): open

        Production defaults fail closed unless public / ticket / token.
        """
        import asyncio
        from ux_channel.security.push_security import (
            authorize_push_subscribe,
            extract_push_credentials,
        )
        from fastapi.responses import StreamingResponse

        creds = extract_push_credentials(
            headers=dict(request.headers),
            query=dict(request.query_params),
        )
        ok, reason = await let_in(
            authorize_push_subscribe,
            config,
            topic,
            token=creds.get("token"),
            ticket=creds.get("ticket"),
            bearer=creds.get("bearer"),
        )
        if not ok:
            return JSONResponse(
                Result.failure("unauthorized", reason or "push authorization required").to_dict(),
                status_code=401,
            )

        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        bus = registry_push_bus(registry)
        if joining := bus.subscribe(topic, q):
            await joining
        ticket = str(creds.get("ticket") or "")
        revocations = registry.revocations
        revoked = {"on": False}
        loop = asyncio.get_running_loop()

        def _wake() -> None:
            if not q.full():  # a full queue has the reader awake already
                q.put_nowait({"__ticket_revoked__": True})

        def _stop_push() -> None:
            revoked["on"] = True
            bus.unsubscribe(topic, q)
            # The revoke may run on another thread (a sync action, an HTTP route).
            loop.call_soon_threadsafe(_wake)

        # Immediate close is in-process only. Another worker's denylist write
        # is noticed on each wait timeout below.
        revocations.on_revoke(ticket, _stop_push)

        async def gen():
            try:
                if await is_revoked(ticket):  # since it was let in
                    return
                while not revoked["on"]:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=15.0)
                        if not isinstance(item, dict) or item.get("__ticket_revoked__"):
                            break
                        # The flag last: a revoke during the check is not in its answer.
                        if await is_revoked(ticket) or revoked["on"]:
                            break
                        yield f"data: {_serde.dumps(item, default=str)}\n\n"
                    except asyncio.TimeoutError:
                        # Immediate close via on_revoke is in-process
                        # only. Check the denylist before another keepalive.
                        if await is_revoked(ticket) or revoked["on"]:
                            break
                        yield ": keepalive\n\n"
            finally:
                bus.unsubscribe(topic, q)
                revocations.cancel_on_revoke(ticket, _stop_push)

        return StreamingResponse(gen(), media_type="text/event-stream")


    @router.websocket("/ws")
    async def uid_websocket(websocket: WebSocket):
        """
        Production WebSocket: topic subscribe (push bus) + optional Intent dispatch.

        Query: ``token``, ``ticket``, ``topics`` (comma-separated initial subs).
        Auth: SSE-equivalent policy (tickets / push_token / public.*) + Origin check.
        Actions over WS still require normal capability verification on the registry.
        """
        import asyncio
        from ux_channel.security.push_security import extract_push_credentials
        from ux_channel.security.ws_security import (
            authorize_ws_connect,
            authorize_ws_subscribe,
            check_ws_origin,
            parse_topics_param,
        )
        from ux_channel.transport.ws_protocol import (
            error_message,
            hello_message,
            parse_client_message,
            result_message,
        )

        if config is not None and getattr(config, "ws_enabled", True) is False:
            await websocket.close(code=1008)
            return

        origin = websocket.headers.get("origin")
        host = websocket.headers.get("host")
        ok_o, why_o = check_ws_origin(origin, config=config, request_host=host)
        if not ok_o:
            try:
                from ux_channel.security.security_events import emit_security
                emit_security("ws_origin_deny", reason=why_o or "origin")
            except Exception:
                pass
            await websocket.close(code=1008, reason=(why_o or "origin")[:120])
            return

        # Wave 1: connect rate limit per client address. A limiter that
        # raises (Redis down) refuses the socket, like the HTTP limiters.
        client_key = client_ip_from_scope(websocket.scope, trusted_proxy)
        lim = registry.ws_limiter
        if lim is not None:
            try:
                ok_c, why_c = await off_loop([lim], lim.allow_connect, client_key, lane="connect")
            except Exception:
                _log.exception("ws connect rate limiter failed; refusing socket")
                await websocket.close(code=1013, reason=_LIMITER_DOWN)
                return
            if not ok_c:
                from ux_channel.security.security_events import emit_security
                emit_security("ws_rate_connect", reason=why_c, client=client_key)
                await websocket.close(code=1008, reason=(why_c or "rate")[:120])
                return

        header_map: dict[str, str] = {}
        for k, v in websocket.scope.get("headers", []):
            header_map[k.decode("latin-1")] = v.decode("latin-1")
        q = {str(k): str(v) for k, v in websocket.query_params.items()}
        creds = extract_push_credentials(headers=header_map, query=q)
        if not creds.get("bearer"):
            auth = header_map.get("authorization") or ""
            if auth.lower().startswith("bearer "):
                creds["bearer"] = auth[7:].strip()

        initial = parse_topics_param(q.get("topics"))
        ok, reason = await let_in(
            authorize_ws_connect,
            config,
            token=creds.get("token"),
            ticket=creds.get("ticket"),
            bearer=creds.get("bearer"),
            initial_topics=initial,
        )
        if not ok:
            try:
                from ux_channel.security.security_events import emit_security
                emit_security("ws_connect_deny", reason=reason or "unauthorized", client=client_key)
            except Exception:
                pass
            await websocket.close(code=1008, reason=(reason or "unauthorized")[:120])
            return

        await websocket.accept()
        await websocket.send_json(hello_message())

        bus = registry_push_bus(registry)
        # fan-in: each topic queue drained into conn_q by helper tasks
        conn_q: asyncio.Queue = asyncio.Queue(maxsize=128)
        topic_queues: dict[str, asyncio.Queue] = {}
        drain_tasks: dict[str, asyncio.Task] = {}
        loop = asyncio.get_running_loop()
        revoked_flag = {"on": False}
        ticket = str(creds.get("ticket") or "")
        revocations = registry.revocations
        out_holder: dict[str, asyncio.Task | None] = {"task": None}

        def _on_ticket_revoked() -> None:
            """Drop this socket's subscriptions the moment its ticket is revoked."""
            revoked_flag["on"] = True
            for _topic, tq in list(topic_queues.items()):
                try:
                    bus.unsubscribe(_topic, tq)
                except Exception:
                    pass

            def _close() -> None:
                task = out_holder["task"]
                if task is not None and not task.done():
                    task.cancel()

                async def _ws_close() -> None:
                    try:
                        await websocket.close(code=1008, reason="ticket revoked")
                    except Exception:
                        pass

                try:
                    asyncio.create_task(_ws_close())
                except Exception:
                    pass

            try:
                loop.call_soon_threadsafe(_close)
            except RuntimeError:
                _close()

        # Immediate close is in-process only. Another worker's denylist write
        # is noticed on the keepalive branch below.
        revocations.on_revoke(ticket, _on_ticket_revoked)
        max_subs = int(getattr(config, "ws_max_subscriptions", 16) or 16) if config else 16
        max_msg = int(getattr(config, "ws_max_message_bytes", 256_000) or 256_000) if config else 256_000
        allow_actions = bool(getattr(config, "ws_allow_actions", True)) if config else True

        async def _drain(topic: str, tq: asyncio.Queue) -> None:
            try:
                while True:
                    item = await tq.get()
                    await conn_q.put(item)
            except asyncio.CancelledError:
                return

        async def _ticket_dead() -> bool:
            # The flag last: a revoke during the check is not in its answer.
            return await is_revoked(ticket) or revoked_flag["on"]

        async def _subscribe(topic: str) -> None:
            if await _ticket_dead():
                await websocket.send_json(
                    error_message("unauthorized", "push ticket revoked", topic=topic)
                )
                return
            ok_s, why_s = await let_in(
                authorize_ws_subscribe,
                config,
                topic,
                token=creds.get("token"),
                ticket=creds.get("ticket"),
                bearer=creds.get("bearer"),
            )
            if not ok_s:
                try:
                    from ux_channel.security.security_events import emit_security
                    emit_security("ws_subscribe_deny", topic=topic, reason=why_s or "subscribe denied", client=client_key)
                except Exception:
                    pass
                await websocket.send_json(
                    error_message("unauthorized", why_s or "subscribe denied", topic=topic)
                )
                return
            if topic in topic_queues:
                await websocket.send_json({"type": "subscribed", "topic": topic})
                return
            if len(topic_queues) >= max_subs:
                await websocket.send_json(error_message("limit", "too many subscriptions"))
                return
            tq: asyncio.Queue = asyncio.Queue(maxsize=64)
            joining = bus.subscribe(topic, tq)
            topic_queues[topic] = tq
            drain_tasks[topic] = asyncio.create_task(_drain(topic, tq))
            if joining:
                await joining
            # Wave integrity: presence is process-wide (see live.touch_presence)
            try:
                from ux_channel.host.live import touch_presence
                cid = f"{client_key}:{id(websocket)}"
                touch_presence(topic, cid)
            except Exception:
                pass
            await websocket.send_json({"type": "subscribed", "topic": topic})

        async def _unsubscribe(topic: str) -> None:
            tq = topic_queues.pop(topic, None)
            task = drain_tasks.pop(topic, None)
            if task:
                task.cancel()
            if tq is not None:
                bus.unsubscribe(topic, tq)
            await websocket.send_json({"type": "unsubscribed", "topic": topic})

        async def _close_revoked() -> None:
            """Drop subscriptions and close. In-process hooks already did this."""
            for topic_name, tq in list(topic_queues.items()):
                try:
                    bus.unsubscribe(topic_name, tq)
                except Exception:
                    pass
            try:
                await websocket.close(code=1008, reason="ticket revoked")
            except Exception:
                pass

        async def pump_out() -> None:
            try:
                if await _ticket_dead():  # since it was let in
                    await _close_revoked()
                    return
                while True:
                    try:
                        item = await asyncio.wait_for(conn_q.get(), timeout=20.0)
                        if await _ticket_dead():
                            await _close_revoked()
                            return
                        await websocket.send_json(result_message(item))
                    except asyncio.TimeoutError:
                        # Immediate close via on_revoke is in-process
                        # only. A cross-worker revoke is noticed on this ping.
                        if await _ticket_dead():
                            await _close_revoked()
                            return
                        try:
                            await websocket.send_json({"type": "ping"})
                        except Exception:
                            return
            except asyncio.CancelledError:
                return
            except Exception:
                return

        out_task = asyncio.create_task(pump_out())
        out_holder["task"] = out_task
        try:
            for t0 in initial:
                await _subscribe(t0)
            while True:
                try:
                    raw = await websocket.receive_text()
                except Exception:
                    break
                if await _ticket_dead():
                    await _close_revoked()
                    break
                # A limiter that raises ends the socket (fail closed).
                if lim is not None:
                    try:
                        ok_m, why_m = await off_loop(
                            [lim], lim.allow_message, client_key, lane="stream"
                        )
                    except Exception:
                        _log.exception("ws message rate limiter failed; closing socket")
                        await websocket.close(code=1013, reason=_LIMITER_DOWN)
                        break
                    if revoked_flag["on"]:
                        break
                    if not ok_m:
                        await websocket.send_json(error_message("rate", why_m or "rate limit"))
                        continue
                try:
                    msg = parse_client_message(raw, max_bytes=max_msg)
                except Exception as exc:
                    await websocket.send_json(error_message("bad_message", str(exc)))
                    continue
                mtype = str(msg.get("type") or "")
                if mtype == "ping":
                    await websocket.send_json({"type": "pong"})
                elif mtype == "subscribe":
                    await _subscribe(str(msg.get("topic") or ""))
                elif mtype == "unsubscribe":
                    await _unsubscribe(str(msg.get("topic") or ""))
                elif mtype == "intent":
                    if not allow_actions:
                        await websocket.send_json(
                            error_message("forbidden", "actions over websocket disabled")
                        )
                        continue
                    payload = {k: v for k, v in msg.items() if k != "type"}
                    try:
                        intent = Intent.from_dict(payload)
                    except Exception as exc:
                        await websocket.send_json(error_message("bad_intent", str(exc)))
                        continue
                    if not intent.action:
                        await websocket.send_json(error_message("bad_intent", "action required"))
                        continue
                    try:
                        result = await registry.async_dispatch(intent, client=client_key)
                    except Exception:
                        # Exception text can hold secrets (a Redis URL with its
                        # password); log it, send the client a generic error.
                        _log.exception("ws intent dispatch failed")
                        await websocket.send_json(
                            error_message("dispatch_error", "dispatch failed")
                        )
                        continue
                    await websocket.send_json(result_message(result))
                else:
                    await websocket.send_json(
                        error_message("unknown_type", f"unknown type {mtype!r}")
                    )
        finally:
            revocations.cancel_on_revoke(ticket, _on_ticket_revoked)
            out_task.cancel()
            for topic in list(topic_queues.keys()):
                try:
                    await _unsubscribe(topic)
                except Exception:
                    tq = topic_queues.pop(topic, None)
                    task = drain_tasks.pop(topic, None)
                    if task:
                        task.cancel()
                    if tq is not None:
                        try:
                            bus.unsubscribe(topic, tq)
                        except Exception:
                            pass


    @router.get("/ready")
    async def ready() -> Response:
        """Readiness — registry importable; light package diagnostics."""
        ok = registry is not None and hasattr(registry, "async_dispatch")
        from ux_channel.devtools.info import package_info
        payload = package_info(registry if ok else None)
        payload["ok"] = ok
        payload["status"] = "ready" if ok else "not_ready"
        return JSONResponse(payload, status_code=200 if ok else 503)

    if trace_http:
        
        @router.get("/dx")
        async def ux_dashboard(request: Request):
            """DX dashboard HTML; in production only with inspect_enabled and the trace_token."""
            from fastapi.responses import HTMLResponse

            from ux_channel.devtools.dashboard import build_dashboard_model, render_dashboard_html

            cfg_env = str(getattr(config, "environment", "production") or "production")
            if cfg_env == "production" and not bool(getattr(config, "inspect_enabled", False)):
                return HTMLResponse(
                    "<!doctype html><title>dx off</title><p>DX dashboard is off in production.</p>",
                    status_code=404,
                )
            if not _trace_authorized(request, config):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            doc = {}
            try:
                # registry-bound channel may not exist; lightweight model
                doc = {
                    "ok": True,
                    "diagnose": {
                        "environment": cfg_env,
                        "path": path,
                        "actions": len(getattr(registry, "_actions", {}) or {}),
                    },
                    "hints": ["Use uxchannel dashboard for full offline report with p95 graphs."],
                }
            except Exception:
                doc = {"ok": False}
            model = build_dashboard_model(doctor=doc, latencies=[])
            return HTMLResponse(render_dashboard_html(model))


        @router.get("/trace")
        async def trace_dump(request: Request, request_id: str | None = None, limit: int = 200):
            """Wireshark-like dump of recent action/bridge frames (dev only)."""
            if not _trace_authorized(request, config):
                return JSONResponse({"ok": False, "error": "trace unauthorized"}, status_code=401)
            tr = get_tracer()
            if not tr.enabled:
                return JSONResponse({"enabled": False, "frames": [], "conversations": []})
            frames = tr.frames(request_id=request_id, limit=limit)
            return {
                "enabled": True,
                "count": len(frames),
                "frames": [f.to_dict() for f in frames],
                "conversations": tr.conversations(),
            }

        @router.get("/trace/conversations")
        async def trace_conversations(request: Request):
            if not _trace_authorized(request, config):
                return JSONResponse({"ok": False, "error": "trace unauthorized"}, status_code=401)
            tr = get_tracer()
            return {"enabled": tr.enabled, "conversations": tr.conversations()}

        @router.delete("/trace")
        async def trace_clear(request: Request):
            if not _trace_authorized(request, config):
                return JSONResponse({"ok": False, "error": "trace unauthorized"}, status_code=401)
            get_tracer().clear()
            return {"ok": True}

        @router.post("/trace/client")
        async def trace_client(request: Request):
            """Ingest browser-side frames (inspector) into the same ring buffer."""
            if not _trace_authorized(request, config):
                return JSONResponse({"ok": False, "error": "trace unauthorized"}, status_code=401)
            tr = get_tracer()
            if not tr.enabled:
                return JSONResponse({"ok": False, "reason": "trace disabled"}, status_code=403)
            body, refused = await _json_body(request)
            if refused is not None:
                return refused
            try:
                events = typed(body, list, "frames", "events", default=[])
                # All of them before the first one is stored.
                frames = [
                    {
                        "kind": typed(ev, str, "kind") or "client",
                        "summary": typed(ev, str, "summary") or "client event",
                        "request_id": typed(ev, str, "request_id"),
                        "action": typed(ev, str, "action"),
                        "duration_ms": typed(ev, float, "duration_ms"),
                        "ok": typed(ev, bool, "ok"),
                        "detail": typed(ev, Mapping, "detail"),
                        "trace_id": typed(ev, str, "trace_id"),
                    }
                    for ev in events[:100]
                    if isinstance(ev, dict)
                ]
            except ValueError as exc:
                return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            for frame in frames:
                if not tr.config.capture_payloads:
                    frame["summary"] = "client event"
                tr.emit(**frame)
            return {"ok": True, "ingested": min(len(events), 100)}


    # --- Agent / MCP modular surface (opt-in) ---
    if mount_agent_mcp:
        agent_token = getattr(config, "agent_token", None) if config else None
        confirm_secret = getattr(config, "agent_confirmation_secret", None) if config else None
        mcp_verticals = tuple(getattr(config, "mcp_verticals", ()) or ()) if config else ()
        mcp_regions = tuple(getattr(config, "mcp_resource_regions", ()) or ()) if config else ()
        import asyncio
        import copy
        import time

        from ux_channel.agent_runtime.policy import AgentPolicy
        from ux_channel.agent_runtime.session import CallBudget
        from ux_channel.mcp.adapter import CallRateExceeded, count_call, tool_call
        from ux_channel.mcp.asgi_routes import create_mcp_adapter, open_session, resolve_mcp_auth
        from ux_channel.mcp.sessions import build_session_store
        from ux_channel.mcp.verticals import register_builtin_verticals

        try:
            register_builtin_verticals(replace=True)
        except Exception:
            pass

        # P7: prefer Redis session store when redis_url set
        if registry.mcp_sessions is None:
            registry.mcp_sessions = build_session_store(
                registry.redis_url,
                prefix=registry.redis_prefix,
                secret=getattr(config, "secret", ""),
                agent_token=agent_token,
                path=path,
            )

        async def _auth(request: Request):
            sessions, revocations = registry.mcp_sessions, registry.revocations
            check = functools.partial(
                resolve_mcp_auth, request, config=config, sessions=sessions, revocations=revocations
            )
            return await off_loop([sessions, revocations], check, lane="connect")

        def _too_many(exc: CallRateExceeded) -> JSONResponse:
            # The budget is a minute from its first call, so this wait is always enough.
            return JSONResponse({"error": str(exc)}, status_code=429, headers={"Retry-After": "60"})

        def _agent_policy() -> AgentPolicy:
            p = getattr(app.state, "uid_agent_policy", None)
            if p is not None:
                return p
            env = getattr(config, "environment", "production") if config else "production"
            if env == "development":
                return AgentPolicy.development()
            return AgentPolicy(allow_actions=frozenset(), allow_all=False)

        def _channel():
            return getattr(app.state, "ux_channel", None) or getattr(registry, "channel", None)

        def _adapter_for(sess=None):
            # Who the agent is comes from the config; a session only narrows it.
            # A copy: what a handler or hook writes to it must not reach the next call.
            me = copy.deepcopy(config.agent_principal)
            verts, rooms, room, sid = mcp_verticals, config.agent_rooms, "", None
            # The bare token has no session, so its budget lasts as long as one could.
            calls, life = "token", config.mcp_session_ttl_s
            if sess is not None:
                me.scopes = tuple(s for s in me.scopes if s in sess.scopes)
                verts, room, sid = sess.verticals, sess.room, sess.session_id
                rooms = (room,) if room else ()
                calls, life = f"s:{sid}", sess.exp - time.time() + 1
            return create_mcp_adapter(
                registry,
                policy=_agent_policy(),
                principal=me,
                budget=CallBudget(registry.mcp_sessions.count, calls, life),
                confirmation_secret=confirm_secret,
                only_marked=True,
                verticals=verts,
                resource_regions=mcp_regions,
                rooms=rooms,
                room=room,
                channel=_channel(),
                session_id=sid,
            )

        @router.get("/mcp/tools")
        async def mcp_tools_list(request: Request):
            ok, sess, _mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return _adapter_for(sess).list_tools()

        @router.post("/mcp/tools/call")
        async def mcp_tools_call(request: Request):
            ok, sess, _mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            body, refused = await _json_body(request)
            if refused is not None:
                return refused
            adapter = _adapter_for(sess)
            if body.get("jsonrpc") or body.get("method"):
                return await adapter.handle_jsonrpc(body)
            try:
                call = tool_call(body)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            out = await adapter.call_tool(**call)
            status = 200 if not out.get("isError") else 422
            return JSONResponse(out, status_code=status)

        @router.post("/mcp/rpc")
        async def mcp_jsonrpc(request: Request):
            ok, sess, _mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            body, refused = await _json_body(request)
            if refused is not None:
                return refused
            return await _adapter_for(sess).handle_jsonrpc(body)

        @router.get("/mcp/resources")
        async def mcp_resources_list(request: Request):
            ok, sess, _mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return _adapter_for(sess).list_resources()

        @router.get("/mcp/resources/read")
        async def mcp_resources_read(request: Request):
            ok, sess, _mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            uri = request.query_params.get("uri") or ""
            if not uri:
                return JSONResponse({"error": "uri required"}, status_code=400)
            try:
                return await _adapter_for(sess).read_resource_async(uri)
            except CallRateExceeded as exc:
                return _too_many(exc)
            except PermissionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=403)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)

        @router.post("/mcp/session")
        async def mcp_session_create(request: Request):
            """Bootstrap agent_token → session ticket for the same identity or less."""
            ok, sess, mode = await _auth(request)
            if not ok or mode != "token":
                return JSONResponse(
                    {"error": "unauthorized", "detail": "agent_token required to mint session"},
                    status_code=401,
                )
            body, refused = await _json_body(request)
            if refused is not None:
                return refused
            caller, sessions = _adapter_for().runner.session, registry.mcp_sessions

            def mint() -> Any:
                # Each session has a budget of its own, so opening them must have an end too.
                count_call(caller)
                return open_session(body, config=config, sessions=sessions, revocations=registry.revocations)

            try:
                return (await off_loop([sessions], mint, lane="connect")).to_public()
            except CallRateExceeded as exc:
                return _too_many(exc)
            except PermissionError as exc:
                return JSONResponse({"error": "forbidden", "detail": str(exc)}, status_code=403)
            except ValueError as exc:
                return JSONResponse({"error": "bad_request", "detail": str(exc)}, status_code=400)

        @router.post("/mcp/session/revoke")
        async def mcp_session_revoke(request: Request):
            ok, sess, mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            body, refused = await _json_body(request)
            if refused is not None:
                return refused
            # Only an empty body means the caller's own session, not a wrong or misspelled field.
            tid = body.get("ticket", body.get("session_id"))
            if not body and sess is not None:
                tid = sess.ticket
            if not tid or not isinstance(tid, str):
                return JSONResponse({"error": "ticket required"}, status_code=400)
            store, revocations = registry.mcp_sessions, registry.revocations

            def revoke() -> bool:
                target = store.get_by_ticket(tid) or store.get(tid)
                if target is None:
                    from ux_channel.devtools.ticket_revoke import signed_ticket

                    # Any other string is not kept: a caller could fill the store.
                    known = signed_ticket(config, tid)
                    if known:
                        revocations.revoke(tid)
                    return known
                # Ticket first: if this raises, the session is still there for a retry.
                revocations.revoke(target.ticket)
                store.revoke(tid)
                return True

            # To its end: a revoke that waits for a thread is not dropped with its request.
            known = await off_loop([store, revocations], revoke, lane="connect", to_end=True)
            return {"revoked": known, "ticket": tid}


        @router.get("/mcp/resources/subscribe")
        async def mcp_resources_subscribe(request: Request):
            """
            SSE resource invalidation stream (P8).

            Query: topic=mcp.resource.{room} | mcp.resource.session.{id}
            Auth: agent_token or MCP session ticket (same as other MCP routes).
            """
            from fastapi.responses import StreamingResponse
            from ux_channel.mcp.subscribe import (
                resource_topic_for_room,
                resource_topic_for_session,
            )

            ok, sess, _mode = await _auth(request)
            if not ok:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            topic = (request.query_params.get("topic") or "").strip()
            if not topic and sess is not None:
                topic = resource_topic_for_session(sess.session_id)
            # only allow mcp.resource.* topics
            if not topic.startswith("mcp.resource."):
                return JSONResponse({"error": "topic must be mcp.resource.*"}, status_code=400)
            # A session watches itself and its room; the bare token the configured rooms.
            if sess is None:
                allowed = {resource_topic_for_room(r) for r in config.agent_rooms}
            else:
                allowed = {resource_topic_for_session(sess.session_id)}
                if sess.room:
                    allowed.add(resource_topic_for_room(sess.room))
            if topic not in allowed:
                return JSONResponse({"error": "topic not allowed"}, status_code=403)

            q: asyncio.Queue = asyncio.Queue(maxsize=64)
            bus = registry_push_bus(registry)
            if joining := bus.subscribe(topic, q):
                await joining

            ticket = sess.ticket if sess is not None else ""
            revoked: list[bool] = []

            def stop() -> None:
                revoked.append(True)

            async def gen():
                registry.revocations.on_revoke(ticket, stop)
                try:
                    # hello
                    yield f"data: {_serde.dumps({'event': 'subscribed', 'topic': topic})}\n\n"
                    while True:
                        if await request.is_disconnected():
                            break
                        try:
                            item = await asyncio.wait_for(q.get(), timeout=15.0)
                            frame = f"data: {_serde.dumps(item, default=str)}\n\n"
                        except asyncio.TimeoutError:
                            frame = ": keepalive\n\n"
                        # The flag last: a revoke during the check is not in its answer.
                        if sess is not None and (
                            not sess.alive() or await is_revoked(ticket) or revoked
                        ):
                            break
                        yield frame
                finally:
                    bus.unsubscribe(topic, q)
                    registry.revocations.cancel_on_revoke(ticket, stop)

            return StreamingResponse(gen(), media_type="text/event-stream")


    async def _early_ticket(request: Request) -> Optional[Response]:
        """Refuse a bad ticket in the query or its own header before the body is read.

        The body can hold the ticket too, and names the room: the handler checks both.
        A bearer token may be the app's login next to a ticket in the body: the handler decides.
        """
        from ux_channel.realtime.webrtc import authorize_rtc
        from ux_channel.realtime.webrtc_http import extract_rtc_ticket

        ticket = extract_rtc_ticket(
            query=dict(request.query_params),
            headers={k: v for k, v in request.headers.items() if k != "authorization"},
        )
        if ticket:
            ok, why = await let_in(
                authorize_rtc,
                config,
                None,  # the body names the room; the handler checks it
                ticket=ticket,
                origin=request.headers.get("origin"),
                host=request.headers.get("host"),
            )
            if not ok:
                return JSONResponse({"ok": False, "error": why}, status_code=403)
        return None

    async def _json_body(request: Request) -> tuple[dict[str, Any], Optional[Response]]:
        """The JSON object of a request, for a route whose token, ticket or Origin check comes first."""
        raw, refused = await _limited_body(request)
        if refused is not None or not raw:  # no body: it needs no type, and asks for the defaults
            return {}, refused
        error = content_type_error(
            request.headers.get("content-type"), request.url.path.removeprefix(path)
        )
        if not error:
            try:
                return json_object(raw), None
            except ValueError as exc:
                error = str(exc)
        return {}, JSONResponse({"ok": False, "error": error}, status_code=400)

    async def _limited_body(request: Request) -> tuple[bytes, Optional[Response]]:
        try:
            return await limited_body(request, max_request), None
        except ValueError:
            return b"", JSONResponse({"ok": False, "error": "request too large"}, status_code=413)

    def room_route(route: str, handler: Any, access: Any, **off: str) -> None:
        add_route(
            app, registry, route, handler,
            path=path, access=access, without={**_ROOM_ROUTE, **off}, trusted_proxy=trusted_proxy,
        )

# WebRTC signaling (HTTP poll + WebSocket trickle)
    if config is None or getattr(config, "webrtc_enabled", True):

        @router.get("/rtc/ice")
        async def uid_rtc_ice(request: Request):
            """Authenticated ICE (STUN + short-lived TURN). Query: room, ticket."""
            from ux_channel.realtime.webrtc_http import extract_rtc_ticket, handle_rtc_ice

            room = request.query_params.get("room") or "default"
            status, body = await let_in(
                handle_rtc_ice,
                config,
                room=room,
                ticket=extract_rtc_ticket(
                    query=dict(request.query_params),
                    headers={k: v for k, v in request.headers.items()},
                ),
                origin=request.headers.get("origin"),
                host=request.headers.get("host"),
                client_key=client_ip_from_scope(request.scope, trusted_proxy),
                limiter=registry.rtc_limiter,
            )
            return JSONResponse(
                body,
                status_code=status,
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        @router.get("/rtc")
        async def uid_rtc_poll(request: Request):
            """Poll WebRTC signaling: join/heartbeat + roster + inbox."""
            from ux_channel.realtime.webrtc import get_rtc_store
            from ux_channel.realtime.webrtc_http import extract_rtc_ticket, handle_rtc_poll

            room = request.query_params.get("room") or "default"
            try:
                since = int(request.query_params.get("since") or 0)
            except ValueError:
                since = 0
            status, body = await let_in(
                handle_rtc_poll,
                config,
                store=get_rtc_store(registry),
                room=room,
                peer=request.query_params.get("peer") or "",
                name=request.query_params.get("name") or "",
                since=since,
                ticket=extract_rtc_ticket(
                    query=dict(request.query_params),
                    headers={k: v for k, v in request.headers.items()},
                ),
                origin=request.headers.get("origin"),
                host=request.headers.get("host"),
                client_key=client_ip_from_scope(request.scope, trusted_proxy),
                limiter=registry.rtc_limiter,
            )
            return JSONResponse(
                body,
                status_code=status,
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        async def uid_rtc_post(request: Request, body: Any, _address: Optional[str]) -> Response:
            """Post WebRTC signal, ice-done, or leave."""
            from ux_channel.realtime.webrtc import get_rtc_store
            from ux_channel.realtime.webrtc_http import extract_rtc_ticket, handle_rtc_post

            status, out = await let_in(
                handle_rtc_post,
                config,
                body,
                store=get_rtc_store(registry),
                ticket=extract_rtc_ticket(
                    query=dict(request.query_params),
                    headers={k: v for k, v in request.headers.items()},
                    body=body,
                ),
                origin=request.headers.get("origin"),
                host=request.headers.get("host"),
                client_key=client_ip_from_scope(request.scope, trusted_proxy),
                limiter=registry.rtc_limiter,
            )
            return JSONResponse(
                out,
                status_code=status,
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )

        room_route("/rtc", uid_rtc_post, _early_ticket)

        @router.websocket("/rtc/ws")
        async def uid_rtc_ws(websocket: WebSocket):
            """
            WebRTC signaling over WebSocket (faster trickle ICE).

            Query: room, peer, name, ticket
            Client JSON: {op: signal|leave|ping|hello, ...}
            Server JSON: {type: hello|roster|signal|peer_left|pong|error, ...}

            Signals are sent from the peer's inbox, each once and in order. A push only
            says that the inbox has something, so a lost push delays a signal but loses none.
            """
            import asyncio
            import queue as queue_mod

            from ux_channel.realtime.webrtc import await_rtc_inbox, get_rtc_store, rtc_budget_key
            from ux_channel.transport.ws_protocol import parse_client_message
            from ux_channel.realtime.webrtc_http import _gate, extract_rtc_ticket

            q = {str(k): str(v) for k, v in websocket.query_params.items()}
            max_msg = int(getattr(config, "ws_max_message_bytes", 256_000) or 256_000)
            room = q.get("room") or "default"
            name = q.get("name") or ""
            client_key = client_ip_from_scope(websocket.scope, trusted_proxy)
            ticket = extract_rtc_ticket(query=q, headers=dict(websocket.headers))
            err, peer = await let_in(
                _gate,
                config,
                room=room,
                peer=q.get("peer") or "",
                ticket=ticket,
                origin=websocket.headers.get("origin"),
                host=websocket.headers.get("host"),
                client_key=client_key,
                limiter=registry.rtc_limiter,
            )
            if err is not None:
                try:
                    from ux_channel.realtime.webrtc_metrics import note_ws
                    note_ws("deny")
                except Exception:
                    pass
                await websocket.close(code=1008, reason=err[1]["error"][:120])
                return

            store = get_rtc_store(registry)  # one that cannot be built refuses the socket
            await websocket.accept()
            try:
                from ux_channel.realtime.webrtc_metrics import note_ws
                note_ws("accept")
            except Exception:
                pass
            conn_id = secrets.token_hex(16)

            async def in_room(call: Any, *args: Any, **options: Any) -> Any:
                """To its end: a poll that goes on after the leave would put the peer back."""
                call = functools.partial(call, *args, **options)
                return await off_loop([store], call, lane="stream", to_end=True)

            async def leave() -> None:
                try:
                    await in_room(store.leave, room, peer, conn_id)
                except Exception:
                    pass

            # Only a required ticket keeps this socket open, so only that one can end it.
            door = ticket if getattr(config, "webrtc_require_ticket", False) else ""
            greeted = False
            try:
                try:
                    snap = await in_room(store.poll, room, peer, name=name, since=0, conn_id=conn_id)
                except Exception as exc:
                    why = _rtc_store_error(exc)
                    await websocket.send_json({"type": "error", "error": why})
                    if why == "store unavailable":
                        await websocket.close(code=1011, reason=why)
                    else:  # room full / bad input: the peer's problem, normal close as before
                        await websocket.close()
                    return
                if await is_revoked(door):  # since it was let in
                    await websocket.close(code=1008, reason="ticket revoked")
                    return
                await websocket.send_json(
                    {
                        "type": "hello",
                        "room": room,
                        "peer": peer,
                        "peers": snap.get("peers") or [],
                        "signals": snap.get("signals") or [],
                    }
                )
                greeted = True
            finally:
                if not greeted:  # the poll may have joined the room
                    await leave()

            inbox: queue_mod.Queue = queue_mod.Queue(maxsize=256)
            store.subscribe(room, peer, inbox)
            since = 0
            for s in snap.get("signals") or []:
                if isinstance(s, dict) and s.get("id"):
                    since = max(since, int(s["id"]))
            sending = asyncio.Lock()  # pump_in and pump_out both send signals

            async def send_signals(read) -> dict:
                """Send the signals ``read`` finds after ``since``, the last one sent here."""
                nonlocal since
                async with sending:
                    out = await in_room(read)
                    for s in out.get("signals") or []:
                        await websocket.send_json({"type": "signal", "room": room, **s})
                        since = int(s["id"])
                return out

            def poll_store() -> dict:
                return store.poll(room, peer, name=name, since=since, conn_id=conn_id)

            def read_inbox() -> dict:
                try:
                    return {"signals": store.inbox(room, peer, since)}
                except Exception:
                    _log.warning("rtc inbox read failed; the next poll reads it", exc_info=True)
                    return {}

            revocations = registry.revocations
            lim = registry.ws_limiter
            budget = rtc_budget_key(door, client_key)  # one for all sockets of a ticket

            async def pump_in() -> None:
                try:
                    while True:
                        raw = await websocket.receive_text()
                        if await is_revoked(door):
                            return
                        if lim is not None:
                            try:
                                ok_m, why_m = await off_loop(
                                    [lim], lim.allow_message, budget, lane="stream"
                                )
                            except Exception:
                                _log.exception("rtc message rate limiter failed; closing socket")
                                await websocket.close(code=1013, reason=_LIMITER_DOWN)
                                return
                            if not ok_m:
                                await websocket.send_json({"type": "error", "error": why_m})
                                continue
                        try:
                            body = parse_client_message(raw, max_bytes=max_msg)
                        except Exception:
                            await websocket.send_json(
                                {"type": "error", "error": "invalid json"}
                            )
                            continue
                        op = (body.get("op") or "").lower()
                        if op == "ping":
                            await websocket.send_json({"type": "pong"})
                            continue
                        if op == "hello" or op == "poll":
                            try:
                                out = await send_signals(poll_store)
                                await websocket.send_json(
                                    {
                                        "type": "roster",
                                        "peers": out.get("peers") or [],
                                        "room": room,
                                    }
                                )
                            except Exception as exc:
                                await websocket.send_json(
                                    {"type": "error", "error": _rtc_store_error(exc)}
                                )
                            continue
                        if op == "leave":
                            await in_room(store.leave, room, peer, conn_id)
                            await websocket.close()
                            return
                        if op == "signal":
                            try:
                                # The room and peer this socket was let in as, not the body's.
                                out = await in_room(
                                    store.signal,
                                    room,
                                    from_peer=peer,
                                    to_peer=body.get("to") or "",
                                    kind=body.get("kind") or "",
                                    payload=body.get("payload"),
                                )
                                await websocket.send_json(
                                    {"type": "ack", "id": out.get("id")}
                                )
                            except Exception as exc:
                                await websocket.send_json(
                                    {"type": "error", "error": _rtc_store_error(exc)}
                                )
                            continue
                        await websocket.send_json(
                            {"type": "error", "error": "unknown op"}
                        )
                except Exception:
                    return

            async def pump_out() -> None:
                try:
                    if await is_revoked(door):  # since it was let in
                        return
                    await send_signals(read_inbox)  # what came between the snapshot and the subscription
                    while True:
                        msg = await await_rtc_inbox(inbox, idle_s=20.0)
                        if await is_revoked(door):
                            return
                        if msg is None:
                            # keepalive — the wait did not occupy a thread
                            try:
                                await websocket.send_json({"type": "pong"})
                            except Exception:
                                return
                            # heartbeat poll to refresh presence TTL
                            try:
                                await send_signals(poll_store)
                            except Exception:
                                pass
                            continue
                        if isinstance(msg, dict) and msg.get("type") == "signal":
                            if msg["id"] > since:
                                await send_signals(read_inbox)
                            continue
                        try:
                            await websocket.send_json(msg)
                        except Exception:
                            return
                except Exception:
                    return

            t_in = asyncio.create_task(pump_in())
            t_out = asyncio.create_task(pump_out())
            loop = asyncio.get_running_loop()

            def _on_rtc_revoked() -> None:
                # Both: a message whose check began before the revoke must not go on.
                loop.call_soon_threadsafe(t_in.cancel)
                loop.call_soon_threadsafe(t_out.cancel)

            revocations.on_revoke(door, _on_rtc_revoked)
            try:
                await asyncio.wait({t_in, t_out}, return_when=asyncio.FIRST_COMPLETED)
                t_in.cancel()
                t_out.cancel()
                if await is_revoked(door):
                    await websocket.close(code=1008, reason="ticket revoked")
            finally:
                revocations.cancel_on_revoke(door, _on_rtc_revoked)
                store.unsubscribe(room, peer, inbox)
                t_in.cancel()
                t_out.cancel()
                # A poll they still wait for ends before the leave, also when this is cancelled again.
                await join_through_cancel(asyncio.ensure_future(asyncio.wait({t_in, t_out})))
                await leave()


# WebRTC metrics + WHIP/WHEP (optional)
    @router.get("/rtc/metrics")
    async def uid_rtc_metrics(request: Request):
        """JSON snapshot of WebRTC signaling counters (P1)."""
        if not _trace_authorized(request, config):
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
        from ux_channel.realtime.webrtc_metrics import rtc_metrics

        return JSONResponse(rtc_metrics.snapshot())

    if config is not None and getattr(config, "whip_enabled", False):

        async def _whip_gate(slot: str, request: Request) -> Optional[Response]:
            from ux_channel.realtime.webrtc_http import extract_rtc_ticket, gate_whip

            err, *request.state.whip_peer = await let_in(
                gate_whip,
                config,
                room=request.path_params["room"],
                slot=slot,
                ticket=extract_rtc_ticket(
                    query=dict(request.query_params), headers=dict(request.headers)
                ),
                origin=request.headers.get("origin"),
                host=request.headers.get("host"),
                client_key=client_ip_from_scope(request.scope, trusted_proxy),
                limiter=registry.rtc_limiter,
            )
            return None if err is None else JSONResponse(err[1], status_code=err[0])

        async def uid_whip_publish(request: Request, raw: bytes, _address: Optional[str]) -> Response:
            """
            WHIP-like publish: store SDP offer for the room's one publisher slot.

            Same gate as /rtc. Body: raw SDP or JSON {sdp, type}. Returns 201 with
            the answer a member has signalled to this publisher, otherwise
            202 + Location.
            """
            from ux_channel.realtime.webrtc import get_rtc_store
            from ux_channel.realtime.webrtc_http import whip_publisher
            from ux_channel.realtime.whip import is_sdp_offer, parse_sdp_body

            room = request.path_params["room"]
            pub, ticket_id = request.state.whip_peer
            ctype = (request.headers.get("content-type") or "").lower()
            if "json" in ctype:
                try:
                    sdp = str(json_object(raw).get("sdp") or "")
                except ValueError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=400)
            else:
                sdp = parse_sdp_body(raw)
            if not is_sdp_offer(sdp):
                return JSONResponse({"error": "SDP offer required"}, status_code=400)
            store = get_rtc_store(registry)

            def publish() -> Optional[dict[str, Any]]:
                """The publisher's inbox, None when the room has another one."""
                whip_publisher(store, room, registry.revocations)
                if not store.claim_publisher(room, pub, ticket_id):
                    return None
                try:
                    inbox = store.poll(room, pub, name="whip-publisher", since=0)
                except OverflowError:  # room full: not in it, so not its publisher
                    store.release_publisher(room, (pub, ticket_id))
                    raise
                store.signal(
                    room,
                    from_peer=pub,
                    to_peer="whip-sub",
                    kind="offer",
                    payload={"type": "offer", "sdp": sdp},
                )
                return inbox

            try:
                inbox = await off_loop([store, registry.revocations], publish, lane="connect")
            except Exception as exc:
                return JSONResponse({"error": _rtc_store_error(exc)}, status_code=409)
            if inbox is None:
                return JSONResponse({"error": "room already has a publisher"}, status_code=409)
            location = {"Location": f"{path}/whip/{quote(room, safe='')}"}
            # look for answer in publisher inbox
            for s in inbox.get("signals") or []:
                if s.get("kind") == "answer":
                    ans = s.get("payload") or {}
                    body = ans.get("sdp") if isinstance(ans, dict) else str(ans)
                    return Response(
                        content=body or "",
                        status_code=201,
                        media_type="application/sdp",
                        headers=location,
                    )
            return Response(
                status_code=202,
                headers=location,
                content=b"",
            )

        async def uid_whep_play(request: Request, raw: bytes, _address: Optional[str]) -> Response:
            """WHEP-like play: same gate as /rtc; returns the publisher's latest offer.

            Viewers share the peer ``whip-sub``: its inbox holds only what the
            publisher tells every viewer.
            """
            from ux_channel.realtime.webrtc import get_rtc_store
            from ux_channel.realtime.webrtc_http import whip_publisher
            from ux_channel.realtime.whip import is_sdp_offer, parse_sdp_body

            room = request.path_params["room"]
            sdp = parse_sdp_body(raw)
            store = get_rtc_store(registry)

            def play() -> Optional[str]:
                """The publisher's latest offer."""
                publisher = whip_publisher(store, room, registry.revocations)
                inbox = store.poll(room, "whip-sub", name="whip-subscriber", since=0)
                for s in reversed(inbox.get("signals") or []):
                    # Any member can signal to whip-sub; only /whip can send as the publisher.
                    if s.get("kind") != "offer" or s.get("from") != publisher:
                        continue
                    # also store viewer offer for publisher
                    if is_sdp_offer(sdp):
                        store.signal(
                            room,
                            from_peer="whip-sub",
                            to_peer=s["from"],
                            kind="offer",
                            payload={"type": "offer", "sdp": sdp},
                        )
                    return s["payload"]["sdp"]
                return None

            try:
                offer = await off_loop([store, registry.revocations], play, lane="connect")
            except Exception as exc:
                return JSONResponse({"error": _rtc_store_error(exc)}, status_code=409)
            if offer is None:
                return JSONResponse({"error": "no publisher offer yet"}, status_code=404)
            return Response(content=offer, status_code=201, media_type="application/sdp")

        sdp_body = "the body is SDP"
        room_route("/whip/{room}", uid_whip_publish, functools.partial(_whip_gate, "pub"), json=sdp_body)
        room_route("/whep/{room}", uid_whep_play, functools.partial(_whip_gate, "sub"), json=sdp_body)

    # SFU token mint (optional) — gated like RTC (origin/ticket/rate)
    async def uid_sfu_token(request: Request, body: Any, _address: Optional[str]) -> Response:
        """Mint external SFU join token when sfu_provider configured."""
        from ux_channel.realtime.sfu import handle_sfu_token
        from ux_channel.realtime.webrtc_http import extract_rtc_ticket

        origin = request.headers.get("origin")
        host = request.headers.get("host")
        status, payload = await let_in(
            handle_sfu_token,
            config,
            body,
            ticket=extract_rtc_ticket(
                query=dict(request.query_params), headers=dict(request.headers), body=body
            ),
            origin=origin,
            host=host,
            client_key=client_ip_from_scope(request.scope, trusted_proxy),
            limiter=registry.rtc_limiter,
        )
        return JSONResponse(payload, status_code=status)

    room_route("/sfu/token", uid_sfu_token, _early_ticket)

    app.include_router(router)
    app.mount(
        static_path,
        StaticFiles(directory=str(static_dir())),
        name="ux_channel-static",
    )
    app.state.ux_channel_registry = registry  # type: ignore[attr-defined]
    return router


def _status_for(result: Result) -> int:
    from ux_channel.protocol.error_map import ensure_error_meta, http_status_for

    return http_status_for(ensure_error_meta(result))


def _retry_after_header(result: Result, status: int) -> str | None:
    """RFC 7231 Retry-After seconds from Result meta, else default for 429."""
    from ux_channel.transport.backoff import extract_retry_after_s
    from ux_channel.protocol.error_map import ensure_error_meta

    ensure_error_meta(result)
    ra = extract_retry_after_s(result)
    if ra is not None:
        return str(math.ceil(ra))
    if status == 429:
        return "5"
    return None
