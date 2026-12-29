"""Optional enhance routes for a FastAPI or Starlette app.

Usage (after mount_channel)::

    from ux_channel.asgi.enhance_routes import mount_enhance_routes
    mount_enhance_routes(app, registry)
"""
from typing import Any, Optional

from ux_channel.asgi.core import CHANNEL_JSON
from ux_channel.asgi.pipeline import headers_from_starlette
from ux_channel.asgi.routes import add_route
from ux_channel.protocol.types import Result

MAX_HELLO_BYTES = 4096  # a hello with every surface and feature takes under 1 KB
HELLOS_PER_MINUTE = 30  # per address


def mount_enhance_routes(
    app: Any,
    registry: Any,
    *,
    path: Optional[str] = None,
    config: Any = None,
    trusted_proxy: Optional[bool] = None,
) -> None:
    """Add POST {path}/hello for PeerHello negotiation.

    ``path`` and ``config``: the same as for ``mount_channel``. ``trusted_proxy``: as in ``add_route``.
    """
    from starlette.responses import JSONResponse

    from ux_channel.enhance.asgi_wire import handle_hello, resolve_enhance
    from ux_channel.enhance.attach import attach_enhance

    async def peer_hello(request: Any, body: dict[str, Any], address: Optional[str]) -> Any:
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
            return JSONResponse(
                Result.failure("bad_request", f"invalid hello: {exc}").to_dict(),
                status_code=400, media_type=CHANNEL_JSON,
            )
        except OverflowError as exc:
            return JSONResponse(
                Result.failure("unavailable", str(exc), retryable=True, retry_after=60).to_dict(),
                status_code=503, media_type=CHANNEL_JSON, headers={"Retry-After": "60"},
            )
        return JSONResponse(ack, status_code=200, media_type=CHANNEL_JSON)

    add_route(
        app, registry, "/hello", peer_hello,
        path=path, config=config, trusted_proxy=trusted_proxy,
        max_bytes=MAX_HELLO_BYTES, per_minute=HELLOS_PER_MINUTE,
        without={"access": "a client says hello before it has a session"},
    )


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
