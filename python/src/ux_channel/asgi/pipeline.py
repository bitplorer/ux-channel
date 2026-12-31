"""
What the POST routes accept, for every host: content types, channel header, origin,
size, client version and IP rate limit (``preflight_action``), and the JSON of a body
(``json_object``). One module, so hosts and routes cannot drift.
"""

from __future__ import annotations

import json
import logging
import math
import sys
from importlib.util import find_spec
from typing import Any, Mapping, Optional, Tuple

from ux_channel._version import INSTALL
from ux_channel.transport.middleware import check_client_version
from ux_channel.security.security import channel_header_ok, content_length_ok, origin_allowed
from ux_channel.protocol.json_codec import check_json_limits
from ux_channel.protocol.types import Result
from ux_channel.wire.core import MEDIA_TYPES, available_formats

logger = logging.getLogger("ux_channel.asgi")

# (Result, http_status, optional_extra_headers)
PreflightFail = Tuple[Result, int, list[tuple[bytes, bytes]]]

HTTP_JSON = MEDIA_TYPES.get("json", "application/ux-channel+json")
_HTTP_JSON_TYPES = frozenset(
    {
        "application/json",
        "application/ux-channel+json",
        "application/uid+json",
        "text/plain",
        "text/json",
    }
)
_HTTP_FORM_TYPES = frozenset(
    {
        "application/x-www-form-urlencoded",
        "multipart/form-data",
    }
)


def media_type_name(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";")[0].strip().lower()


def is_form(content_type: str | None) -> bool:
    return media_type_name(content_type) in _HTTP_FORM_TYPES


def forms_available() -> bool:
    """Starlette parses forms with python-multipart."""
    return find_spec("python_multipart") is not None


def warn_without_forms() -> None:
    if not forms_available():
        logger.warning(
            "form posts to /action answer 503: python-multipart is not installed "
            "(%s)",
            INSTALL.format("asgi"),
        )


def content_type_error(content_type: str | None, route: str, *, forms: bool = False) -> str:
    """Why *route* refuses this Content-Type, or ``""``.

    Routes read JSON; only ``/action`` reads forms too. A missing type is refused.
    ``/whip`` and ``/whep`` read SDP and do not ask.
    """
    if media_type_name(content_type) in _HTTP_JSON_TYPES or (forms and is_form(content_type)):
        return ""
    kinds = "JSON or form" if forms else "JSON"
    return (
        f"HTTP {route} requires a {kinds} Content-Type; "
        "CXB is a library codec (see health.formats vs health.codecs)"
    )


# Intent args stop at 12 levels (check_json_limits); a batch or an MCP call wraps them in a few more.
MAX_BODY_DEPTH = 32


def check_body(body: Any) -> dict[str, Any]:
    """*body*, if it is an object that an answer can repeat; else ``ValueError``.

    A string can hold half a surrogate pair, a number can be NaN, and nesting has no end:
    a response with one of those cannot be encoded.
    """
    if not isinstance(body, dict):
        raise ValueError("object required")
    check_json_limits(body, max_depth=MAX_BODY_DEPTH, max_keys=sys.maxsize, max_list=sys.maxsize)
    try:
        json.dumps(body, ensure_ascii=False, allow_nan=False, default=str).encode()
    except ValueError:
        raise ValueError("invalid json") from None  # the original text can hold the string
    return body


def _int(text: str) -> int:
    number = int(text)
    if not -(2**63) <= number < 2**64:
        raise ValueError  # orjson, which may write the answer, stops at 64 bits
    return number


def json_object(raw: bytes) -> dict[str, Any]:
    """The JSON object in a request body, ``{}`` for an empty one; else ``ValueError``."""
    try:
        # json, not _serde: what is readable must not depend on orjson.
        body = json.loads(raw.decode() or "{}", parse_int=_int)
    except Exception:  # RecursionError too
        raise ValueError("invalid json") from None
    return check_body(body)


def health_payload(
    registry: Any,
    *,
    health_list: bool = False,
    path: str = "/ux-channel",
) -> dict[str, Any]:
    """Honest liveness body: formats = HTTP today; codecs = library."""
    path = (path or "/ux-channel").rstrip("/") or "/ux-channel"
    codecs = list(available_formats())
    if "json" not in codecs:
        codecs.insert(0, "json")
    body: dict[str, Any] = {
        "ok": True,
        "v": "1",
        "package": "ux-channel",
        "status": "live",
        "formats": [HTTP_JSON],
        "codecs": codecs,
        "http": {
            "action": {
                "path": f"{path}/action",
                "content_type": HTTP_JSON,
                "accept_response": [HTTP_JSON],
            }
        },
        "policy": {
            "present_cap_must_verify": True,
            "once_jti_enforced": bool(getattr(registry, "once_jti_enforced", True)),
        },
    }
    if health_list:
        names = getattr(registry, "names", None)
        body["actions"] = names() if callable(names) else []
    return body


def rate_limited(ip_limiter: Any, client_ip: str, *, cost: int = 1) -> Optional[PreflightFail]:
    """Take *cost* calls from the budget of an address; the 429 if it has fewer left."""
    ip = client_ip or "unknown"
    if ip_limiter is None or ip_limiter.allow(f"ip:{ip}", cost=cost):
        return None
    try:
        from ux_channel.security.security_events import emit_security
        emit_security("http_rate_limit", reason="Too many requests", client=str(ip))
    except Exception:
        pass
    # Long enough for this call to fit; the try itself takes one more.
    rate = getattr(ip_limiter, "rate_per_sec", None)
    wait = max(5, math.ceil((cost + 1) / rate)) if rate else 5
    return (
        Result.failure("rate_limited", "Too many requests", retryable=True, retry_after=wait),
        429,
        [(b"retry-after", str(wait).encode())],
    )


def origin_refused(h: Mapping[str, str], config: Any) -> Optional[PreflightFail]:
    origin = h.get("origin")
    if origin_allowed(
        origin,
        allowed_origins=tuple(getattr(config, "allowed_origins", ()) or ()),
        enforce_same_origin=bool(getattr(config, "enforce_same_origin", True)),
        request_host=h.get("host"),
    ):
        return None
    try:
        from ux_channel.security.security_events import emit_security
        emit_security("http_origin_deny", reason="origin not allowed", client=str(origin or ""))
    except Exception:
        pass
    return Result.failure("forbidden", "origin not allowed"), 403, []


def _form_of_own_page(h: Mapping[str, str], config: Any) -> bool:
    """A form cannot send ``X-Channel``. Its Origin has to be there, and allowed by a real comparison."""
    origin, host = h.get("origin"), h.get("host")
    allowed = tuple(getattr(config, "allowed_origins", ()) or ())
    if not origin or not is_form(h.get("content-type")):
        return False
    # The Origin rule ignores the port. The browser tells ("none": the visitor did it, no page),
    # also behind a proxy that changes Host.
    if not allowed and (not host or h.get("sec-fetch-site", "none") not in ("same-origin", "none")):
        return False
    return origin_allowed(origin, allowed_origins=allowed, enforce_same_origin=True, request_host=host)


def _header_refused(h: Mapping[str, str], config: Any) -> Optional[PreflightFail]:
    if channel_header_ok(h, required=True) or _form_of_own_page(h, config):
        return None
    try:
        from ux_channel.security.security_events import emit_security
        emit_security("http_csrf_deny", reason="missing X-Channel header")
    except Exception:
        pass
    why = "missing X-Channel header"
    if is_form(h.get("content-type")):
        why += ", and the form is not from a page of this origin"
    return Result.failure("forbidden", why), 403, []


def csrf_refused(headers: Mapping[str, str], config: Any) -> Optional[PreflightFail]:
    """Why another site may have sent this request: a foreign origin, or no ``X-Channel``.

    A form needs no header if its Origin is there and allowed. Unlike ``/action`` this also
    holds with ``require_channel_header=False``.
    """
    return origin_refused(headers, config) or _header_refused(headers, config)


def preflight_action(
    headers: Mapping[str, str],
    *,
    config: Any = None,
    ip_limiter: Any = None,
    client_ip: str = "unknown",
    route: str = "/action",
    forms: bool = True,
    only_type: Optional[str] = None,
) -> Optional[PreflightFail]:
    """
    Run the preflight of a route that dispatches Intents. Return ``None`` if the
    request may proceed. ``forms``: the caller reads form bodies. ``only_type``: it reads a body
    of this one type and limits its size itself; no page can send that without ``X-Channel``,
    so the header is asked for whatever the config says.

    ``headers`` should be a case-insensitive or lowercased mapping of
    header name → value (string).
    """
    # normalize
    h = {str(k).lower(): str(v) for k, v in headers.items()}

    max_request = int(getattr(config, "max_request_bytes", 256_000) or 256_000)
    require_ch = bool(getattr(config, "require_channel_header", True))

    cl = h.get("content-length")
    if only_type is None and not content_length_ok(cl, max_request):
        return (
            Result.failure("payload_too_large", "request too large"),
            413,
            [],
        )

    refused = origin_refused(h, config)
    if refused:
        return refused

    ctype = (h.get("content-type") or "").lower()
    if only_type is None:
        wrong_type = content_type_error(ctype, route, forms=forms)
    else:
        wrong_type = "" if media_type_name(ctype) == only_type else f"HTTP {route} requires the Content-Type {only_type}"
    if wrong_type:
        return Result.failure("bad_request", wrong_type), 400, []
    refused = _header_refused(h, config) if require_ch or only_type else None
    if refused:
        return refused

    if is_form(ctype) and not forms_available():
        return Result.failure("unavailable", "this server cannot read form posts"), 503, []

    min_client = getattr(config, "min_client_version", None) if config else None
    if min_client:
        cv = h.get("x-channel-client-version")
        err = check_client_version(cv, min_version=str(min_client))
        if err:
            return (
                Result.failure("upgrade_required", err, retryable=False),
                426,
                [],
            )

    return rate_limited(ip_limiter, client_ip)


def headers_from_starlette(request_headers: Any) -> dict[str, str]:
    """Convert Starlette/FastAPI Headers to a plain dict."""
    try:
        return {k.lower(): v for k, v in request_headers.items()}
    except Exception:
        return {str(k).lower(): str(v) for k, v in dict(request_headers).items()}
