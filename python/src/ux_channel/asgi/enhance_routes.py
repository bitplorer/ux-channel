"""Optional FastAPI enhance routes — mount without editing core fastapi.py.

Usage (after mount_channel)::

    from ux_channel.asgi.enhance_routes import mount_enhance_routes
    mount_enhance_routes(app, registry, path="/ux-channel")

Or rely on Channel.boot + the hooks below when using the patched fastapi host.
"""
# No `from __future__ import annotations`: FastAPI cannot resolve the local `Request`.
from typing import Any

MAX_HELLO_BYTES = 4096  # a hello with every surface and feature takes under 1 KB
HELLOS_PER_MINUTE = 30  # per address


def mount_enhance_routes(
    app: Any,
    registry: Any,
    *,
    path: str = "/ux-channel",
    config: Any = None,
    trusted_proxy: bool = False,
) -> Any:
    """Add POST {path}/hello and wrap is not required when core fastapi is patched.

    Always safe to call — registers /hello for PeerHello negotiation.
    ``trusted_proxy``: the same as for ``mount_channel``.
    """
    try:
        from fastapi import APIRouter, Request, Response
        from fastapi.responses import JSONResponse
    except ImportError as exc:  # pragma: no cover
        raise ImportError("fastapi required for enhance routes") from exc

    from ux_channel.protocol.types import Result
    from ux_channel.wire.core import MEDIA_TYPES
    from ux_channel.asgi.core import limited_body
    from ux_channel.enhance.asgi_wire import handle_hello, resolve_enhance
    from ux_channel.enhance.attach import attach_enhance
    from ux_channel.asgi.pipeline import (
        content_type_error, csrf_refused, headers_from_starlette, json_object, rate_limited,
    )
    from ux_channel.security.ratelimit import MemoryRateLimiter, client_ip_from_scope

    path = path.rstrip("/") or "/ux-channel"
    CHANNEL_JSON = MEDIA_TYPES["json"]
    router = APIRouter(prefix=path, tags=["ux-channel-enhance"])

    limiter = MemoryRateLimiter(rate_per_minute=HELLOS_PER_MINUTE, burst=HELLOS_PER_MINUTE)

    def refuse(code: str, message: str, status: int) -> Response:
        return JSONResponse(
            Result.failure(code, message).to_dict(), status_code=status, media_type=CHANNEL_JSON
        )

    @router.post("/hello")
    async def peer_hello(request: Request) -> Response:
        # Read here: the Channel may get its config after this mount.
        cfg = getattr(registry, "config", None) or config
        address = None
        if getattr(cfg, "address_limit_per_minute", 0):  # 0 turns the limits per address off
            address = client_ip_from_scope(request.scope, trusted_proxy)
        refused = csrf_refused(headers_from_starlette(request.headers), cfg) or (
            rate_limited(limiter, address) if address else None
        )
        if refused:
            result, status, extra = refused
            return JSONResponse(
                result.to_dict(), status_code=status, media_type=CHANNEL_JSON,
                headers={k.decode(): v.decode() for k, v in extra},
            )
        try:
            raw = await limited_body(request, MAX_HELLO_BYTES)
        except ValueError:
            return refuse("payload_too_large", "request too large", 413)
        # As on the other routes, no body needs no type.
        wrong_type = raw and content_type_error(request.headers.get("content-type"), "/hello")
        if wrong_type:
            return refuse("bad_request", wrong_type, 400)
        try:
            body = json_object(raw)
        except ValueError as exc:
            return refuse("bad_request", f"invalid hello: {exc}", 400)
        enh = resolve_enhance(registry=registry, app_state=getattr(request.app, "state", None))
        if enh is None:
            ch = getattr(registry, "channel", None) or getattr(request.app.state, "ux_channel", None)
            if ch is not None:
                enh = attach_enhance(ch)
        if enh is None:
            return JSONResponse(
                {"ok": False, "error": "enhance plane not attached — call attach_enhance(ch)"},
                status_code=503,
                media_type=CHANNEL_JSON,
            )
        try:
            ack = handle_hello(
                enh,
                headers=headers_from_starlette(request.headers),
                body=body,
                address=address,
            )
        except (TypeError, ValueError) as exc:
            return refuse("bad_request", f"invalid hello: {exc}", 400)
        except OverflowError as exc:
            return JSONResponse(
                Result.failure("unavailable", str(exc), retryable=True, retry_after=60).to_dict(),
                status_code=503, media_type=CHANNEL_JSON, headers={"Retry-After": "60"},
            )
        return JSONResponse(ack, status_code=200, media_type=CHANNEL_JSON)

    app.include_router(router)
    return router


def project_result_for_request(
    *,
    registry: Any,
    request: Any,
    result: Any,
    intent: Any = None,
) -> Any:
    """Helper for hosts that want post-dispatch projection without patching fastapi."""
    from ux_channel.protocol.types import Result
    from ux_channel.enhance.asgi_wire import resolve_enhance, project_after_dispatch
    from ux_channel.asgi.pipeline import headers_from_starlette

    enh = resolve_enhance(registry=registry, app_state=getattr(getattr(request, "app", None), "state", None))
    if enh is None:
        return result
    headers = headers_from_starlette(request.headers) if hasattr(request, "headers") else {}
    projected = project_after_dispatch(
        enh,
        headers=headers,
        result=result,
        intent=intent,
    )
    return Result.from_dict(projected)
