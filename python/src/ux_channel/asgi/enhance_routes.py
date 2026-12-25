"""Optional FastAPI enhance routes — mount without editing core fastapi.py.

Usage (after mount_channel)::

    from ux_channel.asgi.enhance_routes import mount_enhance_routes
    mount_enhance_routes(app, registry, path="/ux-channel")

Or rely on Channel.boot + the hooks below when using the patched fastapi host.
"""
# No `from __future__ import annotations`: FastAPI cannot resolve the local `Request`.
import json
from typing import Any

MAX_HELLO_BYTES = 4096  # a hello with every surface and feature takes under 1 KB


def mount_enhance_routes(
    app: Any,
    registry: Any,
    *,
    path: str = "/ux-channel",
    config: Any = None,
) -> Any:
    """Add POST {path}/hello and wrap is not required when core fastapi is patched.

    Always safe to call — registers /hello for PeerHello negotiation.
    """
    try:
        from fastapi import APIRouter, Request, Response
        from fastapi.responses import JSONResponse
    except ImportError as exc:  # pragma: no cover
        raise ImportError("fastapi required for enhance routes") from exc

    from ux_channel.protocol.types import Result
    from ux_channel.wire.core import MEDIA_TYPES
    from ux_channel.wire.negotiate import decode_http_body
    from ux_channel.asgi.core import read_body
    from ux_channel.enhance.asgi_wire import handle_hello, resolve_enhance
    from ux_channel.enhance.attach import attach_enhance
    from ux_channel.asgi.pipeline import headers_from_starlette

    path = path.rstrip("/") or "/ux-channel"
    CHANNEL_JSON = MEDIA_TYPES["json"]
    router = APIRouter(prefix=path, tags=["ux-channel-enhance"])

    def refuse(code: str, message: str, status: int) -> Response:
        return JSONResponse(
            Result.failure(code, message).to_dict(), status_code=status, media_type=CHANNEL_JSON
        )

    @router.post("/hello")
    async def peer_hello(request: Request) -> Response:
        too_large = f"hello is larger than {MAX_HELLO_BYTES} bytes"
        try:
            raw = await read_body(request.receive, MAX_HELLO_BYTES)
        except ValueError:
            return refuse("payload_too_large", too_large, 413)
        try:
            body = decode_http_body(
                raw or b"{}",
                content_type=request.headers.get("content-type"),
                max_bytes=MAX_HELLO_BYTES,
            )
            # Encoded like the answer: what fails here would fail there, with the session kept.
            size = len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode())
        except Exception as exc:
            return refuse("bad_request", f"invalid hello: {exc}", 400)
        if not isinstance(body, dict):
            return refuse("bad_request", "hello body must be an object", 400)
        if size > MAX_HELLO_BYTES:  # a CXB frame writes a repeated string once
            return refuse("payload_too_large", too_large, 413)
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
            )
        except (TypeError, ValueError) as exc:
            return refuse("bad_request", f"invalid hello: {exc}", 400)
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
