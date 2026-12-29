"""Routes of an add-on, behind the same checks as the Channel's own (#400)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Awaitable, Callable, Mapping, Optional

from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from ux_channel.asgi.core import CHANNEL_JSON, limited_body
from ux_channel.asgi.pipeline import (
    PreflightFail, content_type_error, csrf_refused, headers_from_starlette, json_object, origin_refused, rate_limited,
)
from ux_channel.host.config import mount_path
from ux_channel.host.off_loop import join_through_cancel, off_loop
from ux_channel.protocol.types import Result
from ux_channel.security.ratelimit import MemoryRateLimiter, client_ip_from_scope
from ux_channel.transport.ws_limits import ws_limiter_from_config
from ux_channel.transport.ws_protocol import parse_client_message

_log = logging.getLogger(__name__)
_CAN_BE_OFF = {"header", "limit", "access", "json"}
_QUIET_S = 20.0  # how long a quiet socket stays open after a revoke in another worker


def _refusal(fail: PreflightFail) -> Response:
    result, status, extra = fail
    return JSONResponse(
        result.to_dict(), status_code=status, media_type=CHANNEL_JSON,
        headers={k.decode(): v.decode() for k, v in extra},
    )


def _check_settings(
    route: str, without: Mapping[str, str], can_be_off: set[str], per_minute: Optional[int], access: Any
) -> None:
    if not route.startswith("/"):
        raise ValueError(f"{route}: a route starts with /")
    for check, reason in without.items():
        if check not in can_be_off or not reason:
            raise ValueError(f"{route}: without takes {sorted(can_be_off)}, each with a reason, not {check!r}: {reason!r}")
    for check, given in (("limit", per_minute), ("access", access)):
        if (given is None) != (check in without):
            raise ValueError(f"{route}: give per_minute and access, or without={{{check!r}: 'the reason'}}, and not both")


def _limiter(per_minute: Optional[int]) -> Optional[MemoryRateLimiter]:
    return None if per_minute is None else MemoryRateLimiter(rate_per_minute=per_minute, burst=per_minute)


def _behind_proxy(app: Any, trusted_proxy: Optional[bool]) -> bool:
    """``trusted_proxy``, or else what ``mount_channel`` of the same app was given."""
    if trusted_proxy is None:
        return getattr(getattr(app, "state", None), "ux_channel_trusted_proxy", False)
    return trusted_proxy


def _counted_address(cfg: Any, scope: Any, trusted_proxy: bool) -> Optional[str]:
    """The address that a limit counts; None if the app turned the limits per address off."""
    if cfg is not None and not cfg.address_limit_per_minute:
        return None
    return client_ip_from_scope(scope, trusted_proxy)


def _name_what_is_off(endpoint: Any, name: str, without: Mapping[str, str]) -> None:
    endpoint.without = dict(without)  # what a test can read
    for check, reason in without.items():
        _log.info("%s without the check %r: %s", name, check, reason)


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
    trusted_proxy: Optional[bool] = None,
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
    ``trusted_proxy`` is what ``mount_channel`` of this app got, unless you give it.
    """
    _check_settings(route, without, _CAN_BE_OFF, per_minute, access)
    path = mount_path(path, getattr(registry, "config", None) or config)
    limiter = _limiter(per_minute)
    asks_header = method != "GET" and "header" not in without

    async def endpoint(request: Request) -> Response:
        # Read here: the Channel may get its config after this mount.
        cfg = getattr(registry, "config", None) or config
        address = _counted_address(cfg, request.scope, _behind_proxy(app, trusted_proxy))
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
    _name_what_is_off(endpoint, f"{method} {path}{route}", without)
    add = getattr(app, "add_api_route", None) or app.add_route
    add(f"{path}{route}", endpoint, methods=[method])


class Socket:
    """An open WebSocket of ``add_socket``. ``async for message in socket`` gives JSON objects.

    ``request`` has the headers, the query and the ``state`` of the request that opened it.
    The loop ends when the client is gone or the ticket is revoked; ``send`` raises then.
    """

    def __init__(self, websocket: WebSocket, request: HTTPConnection, registry: Any, cfg: Any, ticket: str, budget: str):
        self.request = request
        self._websocket, self._ticket, self._budget = websocket, ticket, budget
        self._revocations, self._limiter = registry.revocations, registry.ws_limiter
        self._max_bytes = int(getattr(cfg, "ws_max_message_bytes", 256_000) or 256_000)
        self._loop = asyncio.get_running_loop()
        self._revoked = False
        self._gone: Optional[WebSocketDisconnect] = None
        self._over = asyncio.Event()

    def _stop(self) -> None:
        """The ticket is revoked. Any thread may call this."""
        self._revoked = True  # at once: a message whose check began before must not go on
        self._loop.call_soon_threadsafe(self._over.set)

    async def _dead(self) -> bool:
        listed = self._revocations
        if self._ticket and not self._revoked:
            if await off_loop([listed], listed.is_revoked, self._ticket, lane="stream"):
                self._stop()
        return self._revoked

    async def _until_revoked(self) -> None:
        while not await self._dead():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._over.wait(), _QUIET_S)

    async def send(self, message: Mapping[str, Any]) -> None:
        if await self._dead():
            raise ConnectionError("ticket revoked")
        try:
            await self._websocket.send_json(message)
        except WebSocketDisconnect as exc:
            self._gone = exc
            raise

    async def close(self, code: int = 1000, reason: str = "") -> None:
        with contextlib.suppress(Exception):  # closed already, or the client is gone
            await self._websocket.close(code=code, reason=reason)

    def __aiter__(self) -> "Socket":
        return self

    async def __anext__(self) -> dict[str, Any]:
        while True:
            try:
                raw = await self._websocket.receive_text()
            except (WebSocketDisconnect, KeyError, RuntimeError):  # gone, not text, closed here
                raise StopAsyncIteration from None
            if await self._dead():
                raise StopAsyncIteration
            limiter = self._limiter
            try:
                allowed, why = await off_loop([limiter], limiter.allow_message, self._budget, lane="stream")
            except Exception:
                _log.exception("message rate limiter failed; closing socket")
                await self.close(1013, "rate limiter unavailable")  # its own text can hold a Redis URL
                raise StopAsyncIteration from None
            if not allowed:
                await self.send({"type": "error", "error": why})
                continue
            try:
                message = parse_client_message(raw, max_bytes=self._max_bytes)
            except ValueError:
                await self.send({"type": "error", "error": "invalid json"})
                continue
            if self._revoked:  # during the checks
                raise StopAsyncIteration
            return message


def add_socket(
    app: Any,
    registry: Any,
    route: str,
    handler: Callable[[Socket, Optional[str]], Awaitable[None]],
    *,
    path: Optional[str] = None,
    per_minute: Optional[int] = None,
    access: Optional[Callable[[HTTPConnection], Awaitable[str]]] = None,
    without: Mapping[str, str] = {},
    trusted_proxy: Optional[bool] = None,
    config: Any = None,
) -> None:
    """Add a WebSocket ``{path}{route}`` to a FastAPI or Starlette app: ``add_route`` for sockets.

    Before the socket is accepted: the Origin; ``per_minute`` new sockets of one address; ``access``.
    For each message: ``ws_messages_per_minute``, one budget per ticket or else per address;
    ``ws_max_message_bytes``; JSON. A bad message gets an answer and does not reach *handler*.

    ``access(request)`` returns the ticket that lets the socket in, ``""`` if it needs none, or raises
    ``PermissionError("why")``. The socket ends when that ticket is revoked: at once in this worker,
    and for a revoke in another one before the next message either way, or after 20 quiet seconds.
    ``handler(socket, address)`` runs until it returns; then the socket closes. *address* as in ``add_route``.
    ``without`` turns off ``limit`` or ``access``, each with the reason.
    """
    _check_settings(route, without, {"limit", "access"}, per_minute, access)
    path = mount_path(path, getattr(registry, "config", None) or config)
    limiter = _limiter(per_minute)

    async def endpoint(websocket: WebSocket) -> None:
        cfg = getattr(registry, "config", None) or config
        # Without receive and send: only the socket below reads and answers.
        request = HTTPConnection(websocket.scope)
        behind = _behind_proxy(app, trusted_proxy)
        address = _counted_address(cfg, websocket.scope, behind)
        refused = origin_refused(headers_from_starlette(websocket.headers), cfg)
        if not refused and limiter and address:
            refused = rate_limited(limiter, address)
        if refused:
            await websocket.close(code=1008, reason=refused[0].error.message)
            return
        ticket = ""
        if access is not None:
            try:
                ticket = await access(request)
            except PermissionError as exc:
                if exc.errno is not None:  # of the system, such as a file: not for the client
                    raise
                await websocket.close(code=1008, reason=str(exc)[:120])
                return
            if not isinstance(ticket, str):
                raise TypeError(f"{route}: access returns a ticket or an empty string, not {type(ticket).__name__}")
        if registry.ws_limiter is None:  # one that cannot be built refuses the socket
            registry.ws_limiter = ws_limiter_from_config(cfg, redis_url=registry.redis_url)
        revocations = registry.revocations
        whose = f"ticket:{revocations.ref(ticket)}" if ticket else f"ip:{client_ip_from_scope(websocket.scope, behind)}"
        socket = Socket(websocket, request, registry, cfg, ticket, f"{route}:{whose}")
        revocations.on_revoke(ticket, socket._stop)
        try:
            await websocket.accept()
            work = asyncio.ensure_future(handler(socket, address))
            watch = asyncio.ensure_future(socket._until_revoked())
            try:
                await asyncio.wait({work, watch}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                # Before the close, which waits for the client, and only once: a second cancel
                # would interrupt the cleanup of the handler.
                work.cancel()
                watch.cancel()
                try:
                    if socket._revoked:
                        await socket.close(1008, "ticket revoked")
                finally:
                    # That cleanup ends first, also when this is cancelled again.
                    await join_through_cancel(asyncio.ensure_future(asyncio.wait({work, watch})))
        finally:
            revocations.cancel_on_revoke(ticket, socket._stop)
        failed = [task.exception() for task in (work, watch) if not task.cancelled() and task.exception()]
        # That this client left while the handler was sending is no error.
        if failed and not socket._revoked and failed[0] is not socket._gone:
            raise failed[0]
        await socket.close()

    endpoint.__name__ = getattr(handler, "__name__", "endpoint")
    _name_what_is_off(endpoint, f"WS {path}{route}", without)
    app.router.routes.append(WebSocketRoute(f"{path}{route}", endpoint))
