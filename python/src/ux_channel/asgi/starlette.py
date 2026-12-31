"""
Starlette host adapter — security parity with FastAPI (next steps).
"""

from __future__ import annotations

import hmac
import html
import inspect
import logging
import math

from ux_channel.asgi.core import limited_body
from ux_channel.asgi.pipeline import (
    check_body, csrf_refused, headers_from_starlette, is_form, json_object, origin_refused, warn_without_forms,
)
from ux_channel.wire.negotiate import encode_http_body
from ux_channel.wire.core import MEDIA_TYPES

from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlsplit

from ux_channel.asgi.upload import upload_response
from ux_channel.host.config import mount_path
from ux_channel.host.factory import connect_stores
from ux_channel.host.registry import NOT_SHOWN, ActionRegistry, cap_key
from ux_channel.host.uploads import files_in
from ux_channel.security.limits import log_text
from ux_channel.security.security import navigable_path, warn_trusted_proxy
from ux_channel.transport.push import close_channel_at_shutdown, stream_filter_args
from ux_channel.transport.stream import ResultStream, format_sse
from ux_channel.devtools.info import package_info
from ux_channel.devtools.trace import FrameKind, get_tracer
from ux_channel.protocol.types import Intent, Result

try:
    from starlette.applications import Starlette
    from starlette.datastructures import FormData
    from starlette.exceptions import HTTPException
    from starlette.requests import Request
    from starlette.responses import (
        HTMLResponse,
        JSONResponse,
        RedirectResponse,
        Response,
        StreamingResponse,
    )
    from starlette.routing import Mount, Route
    from starlette.staticfiles import StaticFiles
except ImportError as exc:  # pragma: no cover
    from ux_channel._version import INSTALL

    raise ImportError(
        f"ux_channel.asgi.starlette requires starlette. Install with: {INSTALL.format('starlette')}"
    ) from exc

CHANNEL_JSON = MEDIA_TYPES["json"]


def static_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "static"


def trace_authorized(request: Request, config: Any) -> bool:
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


def version_response(request: Request, registry: Any, config: Any) -> Response:
    if not trace_authorized(request, config):
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    return JSONResponse(package_info(registry))


def ready_response(request: Request, registry: Any, config: Any) -> Response:
    """Ready or not for everyone; the version and what is on only for the operator."""
    ok = hasattr(registry, "async_dispatch")
    body = package_info(registry if ok else None) if trace_authorized(request, config) else {}
    return JSONResponse({**body, "ok": ok, "status": "ready" if ok else "not_ready"}, status_code=200 if ok else 503)


MAX_FORM_FIELDS = 1000  # not every Starlette we allow has a limit of its own
CONTROL_FIELDS = ("_ux_action", "_ux_args", "_ux_cap", "_ux_target")


async def form_body(request: Request) -> dict[str, Any]:
    """The Intent of a form post, whose files the dispatch closes; ``ValueError`` for what is not one."""
    form = await request.form()
    try:
        return check_body(_intent_of(form))
    except ValueError:
        await form.close()
        raise


def _intent_of(form: FormData) -> dict[str, Any]:
    """A repeated name becomes a list, as in ux-channel.js."""
    items = form.multi_items()
    if len(items) > MAX_FORM_FIELDS:
        raise ValueError(f"a form has at most {MAX_FORM_FIELDS} fields")

    names = [name for name, _ in items]
    if twice := next((n for n in CONTROL_FIELDS if names.count(n) > 1), None):
        raise ValueError(f"{twice} is in the form twice")

    def text(*names: str) -> Optional[str]:
        values = (form.get(n) for n in names)
        return next((v for v in values if v and isinstance(v, str)), None)

    action = text("_ux_action", "action")
    if not action:
        raise ValueError("missing _ux_action in form")
    fields: dict[str, list[Any]] = {}
    for name, value in items:  # one pass: getlist() reads the whole form for each name
        if not name.startswith("_"):
            fields.setdefault(name, []).append(value)
    cap = text("_ux_cap", "cap")
    return {
        "action": action,
        "form": {k: v if len(v) > 1 else v[0] for k, v in fields.items()},
        "args": json_object((text("_ux_args") or "").encode()),  # signed: the Cap has their hash
        "cap": cap,
        "idempotency_key": cap and cap_key(cap),
        "target": text("_ux_target", "target"),
    }


def html_response(result: Result) -> Response:
    """The answer to an Intent in JSON whose caller asks for HTML: a redirect, or the first fragment."""
    for op in result.ops:
        if op.get("op") == "navigate":
            return RedirectResponse(op["href"], status_code=303)
    page = next(
        (str(op["html"]) for op in result.ops if op.get("op") in ("morph", "swap") and "html" in op),
        "",
    )
    if not page and result.error:
        page = f"<pre>{html.escape(f'{result.error.code}: {result.error.message}')}</pre>"
    if not page and "not_shown" in result.meta:
        page = f"<p>{NOT_SHOWN}</p>"
    return HTMLResponse(page, status_code=200 if result.ok else 422)


def _page_of(request: Request, page: Optional[str] = None) -> str:
    """Path and query of the page with the form: as its Cap says, else its Referer on this host, else ``/``."""
    if page is None:
        try:
            sent = urlsplit(request.headers.get("referer") or "")
        except ValueError:
            return "/"
        if sent.netloc.lower() != (request.headers.get("host") or "").lower():
            return "/"
        page = f"{sent.path}?{sent.query}" if sent.query else sent.path
    here = page.partition("?")[0] == request.url.path  # after a 422 the browser stands on the door
    return page if navigable_path(page) and not here else "/"


def _short_page(result: Result, page: str, status: int, headers: Optional[dict[str, str]] = None) -> Response:
    error = result.error
    lines = [error.message] if error else []
    for name, said in ((error and error.fields) or {}).items():
        lines.append(f"{name}: {', '.join(map(str, said if isinstance(said, (list, tuple)) else [said]))}")
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Not done</title>'
        '<meta name="viewport" content="width=device-width">'
        f'<div role="alert">{"".join(f"<p>{html.escape(str(line))}</p>" for line in lines)}</div>'
        f'<p><a href="{html.escape(page)}">Back to the page</a></p></html>',
        status_code=status,
        headers={**(headers or {}), "cache-control": "private, no-store"},
    )


def refused_form(
    request: Request, result: Result, status: int, headers: Optional[dict[str, str]] = None
) -> Optional[Response]:
    """The page for a form that a browser posted itself and that no action saw; None for other callers."""
    accept = (request.headers.get("accept") or "").lower()
    if not is_form(request.headers.get("content-type")) or "text/html" not in accept or CHANNEL_JSON in accept:
        return None
    return _short_page(result, _page_of(request), status, headers)


async def form_response(request: Request, registry: ActionRegistry, intent: Intent, result: Result) -> Response:
    """The answer for a browser that posted a form itself.

    A 303 to the page once the action ran, so a reload does not send the form again. A refusal
    paints the page here (``ch.form_page``), so the typed text is not lost, unless it navigates.
    """
    page = _page_of(request, intent.page)
    error = result.error
    if error and error.code == "cap_expired" and isinstance(error.details, dict) and error.details.get("once"):
        error.message += "; an earlier click may have gone through"
    answer: Optional[Response] = None
    href = next((op["href"] for op in result.ops if op.get("op") == "navigate"), "")
    to = urljoin(page, href)  # as in the browser, where "?tab=2" is on the page
    if to.startswith("//"):
        href, to = "", page
    if result.ok or href:
        answer = RedirectResponse(to, status_code=303)
    elif registry.form_page is not None:
        form = {
            name: value
            for name, value in (intent.form or {}).items()
            if not files_in({name: value})
        }
        try:
            answer = registry.form_page(request, page, result, form)
            if inspect.isawaitable(answer):
                answer = await answer
            if answer is not None and answer.status_code < 300:  # else the page itself redirects or refuses
                answer.status_code = 422
            elif answer is not None and answer.status_code in (307, 308):  # would post the form again, there
                answer.status_code = 303
        except Exception:
            logging.getLogger("ux_channel.asgi").exception("form_page failed action=%s", log_text(intent.action))
            answer = None
    if answer is None:
        answer = _short_page(result, page, 422)
    if error and error.code == "rate_limited" and answer.status_code == 422:
        from ux_channel.transport.backoff import extract_retry_after_s

        answer.status_code = 429
        wait = extract_retry_after_s(result) or 5
        answer.headers["retry-after"] = str(math.ceil(wait))
    answer.headers["cache-control"] = "private, no-store"
    return answer


def paths_with(app: Any, path: str) -> tuple[str, ...]:
    """The paths of this app's Channels, with ``path``. ``ValueError`` if one is there: it would get every call."""
    taken = getattr(app.state, "ux_channel_paths", ())
    if path in taken:
        raise ValueError(f"another Channel answers at {path} of this app: give this one its own path")
    return (*taken, path)


class StarletteHostAdapter:
    name = "starlette"

    def mount(
        self,
        app: Any,
        registry: ActionRegistry,
        *,
        path: Optional[str] = None,
        config: Any = None,
        **kwargs: Any,
    ) -> Any:
        mount_channel_starlette(app, registry, path=path, config=config, **kwargs)
        return app


def csrf_guard(registry: ActionRegistry) -> Callable[[Request], None]:
    """``ch.csrf_guard``."""

    # Not async: a Starlette route that forgot the ``await`` would have no guard.
    def guard(request: Request) -> None:
        refused = csrf_refused(headers_from_starlette(request.headers), registry.config)
        if refused:
            result, status, _ = refused
            raise HTTPException(status, result.error.message)

    return guard


def channel_routes(
    registry: ActionRegistry,
    *,
    path: Optional[str] = None,
    config: Any = None,
    trusted_proxy: bool = False,
) -> list[Any]:
    if getattr(registry.config or config, "mount_agent_mcp", False):
        raise TypeError("mount_agent_mcp: only the FastAPI host has the agent MCP routes")
    path = mount_path(path, registry.config or config)
    config = connect_stores(registry, config)
    if trusted_proxy:
        warn_trusted_proxy(True)
    warn_without_forms()
    max_request = int(getattr(config, "max_request_bytes", 256_000) or 256_000)
    health_list = bool(getattr(config, "health_list_actions", False))
    from ux_channel.security.ratelimit import address_limiter

    ip_limiter = address_limiter(config)

    async def uid_action(request: Request) -> Response:
        from ux_channel.asgi.pipeline import preflight_action
        from ux_channel.security.ratelimit import client_ip_from_scope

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
                result.to_dict(), status_code=status, headers=hdrs
            )
        try:
            raw = await limited_body(request, max_request)
        except ValueError:
            result = Result.failure("payload_too_large", "request too large")
            return refused_form(request, result, 413) or JSONResponse(result.to_dict(), status_code=413)
        try:
            form = is_form(request.headers.get("content-type"))
            body = await form_body(request) if form else json_object(raw)
            intent = Intent.from_dict(body)
        except Exception as exc:
            result = Result.failure("bad_request", f"invalid intent: {exc}")
            return refused_form(request, result, 400) or JSONResponse(result.to_dict(), status_code=400)
        get_tracer().emit(
            FrameKind.HTTP,
            f"POST action {intent.action}",
            request_id=intent.request_id,
            action=intent.action,
        )
        result = await registry.async_dispatch(intent, request=request, client=ip)
        accept = (request.headers.get("accept") or "").lower()
        if "text/event-stream" in accept or intent.accept_stream:
            stream = ResultStream()
            policy, hosts = stream_filter_args(registry)
            origin = request.headers.get("host")

            async def gen():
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
        if "text/html" in accept and CHANNEL_JSON not in accept:
            return await form_response(request, registry, intent, result) if form else html_response(result)
        from ux_channel.protocol.error_map import ensure_error_meta, http_status_for
        from ux_channel.transport.backoff import extract_retry_after_s

        result = ensure_error_meta(result)
        status = http_status_for(result)
        headers = {}
        ra = extract_retry_after_s(result)
        if ra is not None:
            headers["Retry-After"] = str(math.ceil(ra))
        elif status == 429:
            headers["Retry-After"] = "5"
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

    async def upload_action(request: Request) -> Response:
        return await upload_response(
            request, registry, config, ip_limiter=ip_limiter, trusted_proxy=trusted_proxy
        )

    async def health(_: Request) -> Response:
        from ux_channel.asgi.pipeline import health_payload

        return JSONResponse(health_payload(registry, health_list=health_list, path=path))

    async def version_ep(request: Request) -> Response:
        return version_response(request, registry, config)

    async def ready(request: Request) -> Response:
        return ready_response(request, registry, config)

    return [
        Route(f"{path}/action", uid_action, methods=["POST"]),
        Route(f"{path}/upload", upload_action, methods=["POST"]),
        Route(f"{path}/health", health, methods=["GET"]),
        Route(f"{path}/ready", ready, methods=["GET"]),
        Route(f"{path}/version", version_ep, methods=["GET"]),
        Mount(
            f"{path}/static",
            app=StaticFiles(directory=str(static_dir())),
            name="ux_channel-static",
        ),
    ]


def mount_channel_starlette(
    app: Starlette,
    registry: ActionRegistry,
    *,
    path: Optional[str] = None,
    config: Any = None,
    trusted_proxy: bool = False,
) -> None:
    routes = channel_routes(registry, path=path, config=config, trusted_proxy=trusted_proxy)
    paths = paths_with(app, mount_path(path, registry.config))
    app.routes.extend(routes)
    close_channel_at_shutdown(app, registry)
    app.state.ux_channel_registry = registry  # type: ignore[attr-defined]
    app.state.ux_channel_paths = paths
    app.state.ux_channel_trusted_proxy = trusted_proxy  # for add_route


# Same mount API as FastAPI (name parity) / docs examples
def mount_channel(
    app: Starlette,
    registry: ActionRegistry,
    *,
    path: Optional[str] = None,
    config: Any = None,
    trusted_proxy: bool = False,
    **kwargs: Any,
) -> None:
    """Alias of mount_channel_starlette for host-agnostic docs."""
    mount_channel_starlette(
        app, registry, path=path, config=config, trusted_proxy=trusted_proxy, **kwargs
    )
