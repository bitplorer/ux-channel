"""Routes of an add-on, behind the same checks as the Channel's own (#400)."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Mapping, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ux_channel.asgi.core import CHANNEL_JSON, limited_body
from ux_channel.asgi.pipeline import (
    PreflightFail, content_type_error, csrf_refused, headers_from_starlette, json_object, origin_refused, rate_limited,
)
from ux_channel.host.config import mount_path
from ux_channel.protocol.types import Result
from ux_channel.security.ratelimit import MemoryRateLimiter, client_ip_from_scope

_log = logging.getLogger(__name__)
_CAN_BE_OFF = {"header", "limit", "access", "json"}


def _refusal(fail: PreflightFail) -> Response:
    result, status, extra = fail
    return JSONResponse(
        result.to_dict(), status_code=status, media_type=CHANNEL_JSON,
        headers={k.decode(): v.decode() for k, v in extra},
    )


def add_route(
    app: Any,
    registry: Any,
    route: str,
    handler: Callable[[Request, Any, Optional[str]], Awaitable[Response]],
    *,
    method: str = "POST",
    path: Optional[str] = None,
    per_minute: Optional[int] = None,
    access: Optional[Callable[[Request], Awaitable[Optional[Response]]]] = None,
    max_bytes: Optional[int] = None,
    without: Mapping[str, str] = {},
    trusted_proxy: bool = False,
    config: Any = None,
) -> None:
    """Add ``{path}{route}`` to a FastAPI or Starlette app. *handler* runs only if every check passed.

    The checks, in this order: the Origin; ``X-Channel``, as for ``ch.csrf_guard`` (not for a GET);
    ``per_minute`` calls of one address; ``access``; the size of the body; its JSON type; its JSON.
    A GET must not change anything: a link or an image on another site can call it.

    ``handler(request, body, address)``: *body* is the JSON object, ``{}`` without one. *address* is
    None if the app turned the limits per address off.
    ``access(request)`` returns None, or the response that refuses. It cannot read the body.
    ``max_bytes`` can only lower ``max_request_bytes`` of the config.
    ``without`` turns checks off: ``header``, ``limit``, ``access`` or ``json`` (*body* is then bytes),
    each with the reason. The Origin and the size are always checked. A route that names neither a
    limit nor ``without={"limit": ...}`` is a ValueError; the same for ``access``.
    """
    if not route.startswith("/"):
        raise ValueError(f"{route}: a route starts with /")
    for check, reason in without.items():
        if check not in _CAN_BE_OFF or not reason:
            raise ValueError(f"{route}: without takes {sorted(_CAN_BE_OFF)}, each with a reason, not {check!r}: {reason!r}")
    for check, given in (("limit", per_minute), ("access", access)):
        if (given is None) != (check in without):
            raise ValueError(f"{route}: give per_minute and access, or without={{{check!r}: 'the reason'}}, and not both")
    path = mount_path(path, getattr(registry, "config", None) or config)
    limiter = MemoryRateLimiter(rate_per_minute=per_minute, burst=per_minute) if per_minute is not None else None
    asks_header = method != "GET" and "header" not in without

    async def endpoint(request: Request) -> Response:
        # Read here: the Channel may get its config after this mount.
        cfg = getattr(registry, "config", None) or config
        address = None
        if cfg is None or cfg.address_limit_per_minute:  # 0 turns the limits per address off
            address = client_ip_from_scope(request.scope, trusted_proxy)
        refused = (csrf_refused if asks_header else origin_refused)(headers_from_starlette(request.headers), cfg)
        if not refused and limiter and address:
            refused = rate_limited(limiter, address)
        if refused:
            return _refusal(refused)
        if access is not None:
            # A request of its own, without the stream: nobody reads a body around the limit.
            answer = await access(Request(request.scope))
            if answer is not None:
                return answer
        most = int(getattr(cfg, "max_request_bytes", 256_000) or 256_000)
        try:
            body: Any = await limited_body(request, min(most, most if max_bytes is None else max_bytes))
        except ValueError:
            return _refusal((Result.failure("payload_too_large", "request too large"), 413, []))
        if "json" not in without:
            # As on the other routes, no body needs no type.
            wrong = body and content_type_error(request.headers.get("content-type"), route)
            try:
                body = json_object(body) if not wrong else {}
            except ValueError as exc:
                wrong = f"invalid request body: {exc}"
            if wrong:
                return _refusal((Result.failure("bad_request", wrong), 400, []))
        return await handler(request, body, address)

    endpoint.__name__ = getattr(handler, "__name__", "endpoint")
    endpoint.without = dict(without)  # type: ignore[attr-defined]  # what a test can read
    for check, reason in without.items():
        _log.info("%s %s%s without the check %r: %s", method, path, route, check, reason)
    add = getattr(app, "add_api_route", None) or app.add_route
    add(f"{path}{route}", endpoint, methods=[method])
