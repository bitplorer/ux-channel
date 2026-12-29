"""
SFU adapter surface (P2) — pluggable bridge to external media servers.

uxchannel mesh (``/rtc``) stays for small rooms. For large meetings, point
clients at an SFU. This module defines a **stable interface** so apps do not
hard-code LiveKit/mediasoup URLs in business logic.

Example stub::

    from ux_channel.realtime.sfu import SfuConfig, NullSfu, LiveKitSfu

    sfu = LiveKitSfu(SfuConfig(url=os.environ["LIVEKIT_URL"], api_key=..., api_secret=...))
    token = sfu.create_token(room="lobby", identity=user_id)

Application Developer tooling (preferred)::

    p = ch.media.plugin("lobby", sub=user_id)  # auto mesh|sfu
    p = ch.media.plugin("lobby", sub=user_id, mode="sfu")
"""

from __future__ import annotations

from ux_channel.protocol import serde as _serde

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from ux_channel.protocol.types import typed

_log = logging.getLogger(__name__)


@dataclass
class SfuConfig:
    """Connection details for an external SFU."""

    url: str = ""
    api_key: str = ""
    api_secret: str = ""
    # optional default room prefix
    room_prefix: str = ""


class SfuAdapter(Protocol):
    def create_token(
        self,
        *,
        room: str,
        identity: str,
        name: str = "",
        can_publish: bool = True,
        can_subscribe: bool = True,
        ttl_s: int = 3600,
    ) -> str: ...

    def room_url(self, room: str) -> str: ...


class NullSfu:
    """No-op SFU — raises if used for tokens (forces explicit config)."""

    def __init__(self, config: SfuConfig | None = None) -> None:
        self.config = config or SfuConfig()

    def create_token(self, **kwargs: Any) -> str:
        raise RuntimeError(
            "No SFU configured. Set LiveKit/mediasoup credentials or use mesh /rtc."
        )

    def room_url(self, room: str) -> str:
        return ""


class LiveKitSfu:
    """
    LiveKit join tokens: an HS256 JWT with LiveKit's video grant. No LiveKit package needed.
    """

    def __init__(self, config: SfuConfig) -> None:
        if not config.url or not config.api_key or not config.api_secret:
            raise ValueError("LiveKitSfu requires url, api_key, api_secret")
        self.config = config

    def room_url(self, room: str) -> str:
        base = self.config.url.rstrip("/")
        return f"{base}"

    def create_token(
        self,
        *,
        room: str,
        identity: str,
        name: str = "",
        can_publish: bool = True,
        can_subscribe: bool = True,
        ttl_s: int = 3600,
    ) -> str:
        room = f"{self.config.room_prefix}{room}"
        import base64
        import hashlib
        import hmac
        import time as _time

        def _b64url(data: bytes) -> str:
            return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

        now = int(_time.time())
        # A grant that is absent is off: metadata changes, room admin, recorder, hidden.
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "iss": self.config.api_key,
            "sub": identity,
            "nbf": now,
            "exp": now + int(ttl_s),
            "name": name or identity,
            "video": {
                "roomJoin": True,
                "room": room,
                "canPublish": can_publish,
                "canPublishData": can_publish,
                "canSubscribe": can_subscribe,
            },
        }

        h = _b64url(_serde.dumps(header).encode())
        pld = _b64url(_serde.dumps(payload).encode())
        sig = hmac.new(
            self.config.api_secret.encode("utf-8"),
            f"{h}.{pld}".encode("ascii"),
            hashlib.sha256,
        ).digest()
        return f"{h}.{pld}.{_b64url(sig)}"


def get_sfu(config: Any = None) -> SfuAdapter:
    """Factory from ChannelConfig fields ``sfu_provider``, ``sfu_url``, …"""
    if config is None:
        return NullSfu()
    provider = (getattr(config, "sfu_provider", None) or "none").lower()
    if provider in ("", "none", "mesh"):
        return NullSfu()
    cfg = SfuConfig(
        url=str(getattr(config, "sfu_url", "") or ""),
        api_key=str(getattr(config, "sfu_api_key", "") or ""),
        api_secret=str(getattr(config, "sfu_api_secret", "") or ""),
        room_prefix=str(getattr(config, "sfu_room_prefix", "") or ""),
    )
    if provider == "livekit":
        return LiveKitSfu(cfg)
    raise ValueError(
        f"Unknown sfu_provider {provider!r}. Supported: none|mesh|livekit"
    )


__all__ = [
    "SfuConfig",
    "SfuAdapter",
    "NullSfu",
    "LiveKitSfu",
    "get_sfu",
    "handle_sfu_token",
]


def handle_sfu_token(
    config: Any,
    body: dict[str, Any] | None,
    *,
    ticket: str | None = None,
    origin: str | None = None,
    host: str | None = None,
    client_key: str = "",
    revocations: Any = None,
    limiter: Any = None,
) -> tuple[int, dict[str, Any]]:
    """
    Production-safe SFU join-token mint.

    Same mental gate as mesh RTC where applicable:
    * the origin policy of the actions, if an Origin is sent
    * room ticket when ``webrtc_require_ticket`` (or ``sfu_require_ticket``)
    * rate limit via RTC limiter

    The ticket alone says who joins (its ``sub``, else a guest) and whether they
    may publish. The body can only ask for less.
    """
    body = body or {}
    if not isinstance(body, dict):
        return 400, {"ok": False, "error": "object required"}

    provider = (getattr(config, "sfu_provider", None) or "none").lower()
    if provider in ("", "none", "mesh"):
        return 501, {"ok": False, "error": "sfu not configured"}

    from ux_channel.realtime.webrtc import DEFAULT_ROOM, allow_rtc_traffic, authorize_rtc, read_rtc_ticket, rtc_name
    from ux_channel.realtime.webrtc_http import ticket_identity

    try:
        room = rtc_name(typed(body, str, "room") or DEFAULT_ROOM)
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    ttl = body.get("ttl_s")
    try:
        ttl_s = 3600 if ttl is None else int(ttl)
    except (TypeError, ValueError, OverflowError):
        return 400, {"ok": False, "error": "ttl_s must be a number of seconds"}
    # The room ticket may expire at any moment; its token does at most one ticket age later.
    ttl_s = max(1, min(ttl_s, int(getattr(config, "webrtc_ticket_max_age", 300) or 300)))

    # Reuse RTC origin/ticket gate (media join is as sensitive as mesh)
    tok = ticket or (str(body.get("ticket")) if body.get("ticket") else None)
    ok, reason = authorize_rtc(
        config, room, ticket=tok, origin=origin, host=host, revocations=revocations
    )
    if not ok:
        return 403, {"ok": False, "error": reason or "unauthorized"}
    claims: dict[str, Any] | None = {}
    if tok:
        claims, reason = read_rtc_ticket(config, tok, room, revocations=revocations)
        if claims is None:
            return 403, {"ok": False, "error": reason}
    elif getattr(config, "sfu_require_ticket", None):
        return 403, {"ok": False, "error": "ticket required"}
    identity = ticket_identity(config, room, tok, str(claims.get("sub") or ""))
    can_publish = bool(claims.get("publish")) and bool(body.get("can_publish", True))

    allowed, why = allow_rtc_traffic(limiter, ticket=tok, cost=3.0, client_key=client_key)
    if not allowed:
        return 429, {"ok": False, "error": why or "rate limited"}

    try:
        sfu = get_sfu(config)
        token = sfu.create_token(
            room=room,
            identity=identity,
            can_publish=can_publish,
            can_subscribe=bool(body.get("can_subscribe", True)),
            ttl_s=ttl_s,
        )
        return 200, {
            "ok": True,
            "token": token,
            "url": sfu.room_url(room),
            "room": room,
            "identity": identity,
            "canPublish": can_publish,
            "provider": provider,
        }
    except RuntimeError as exc:
        return 501, {"ok": False, "error": str(exc)}
    except Exception:
        _log.exception("sfu token mint failed")
        return 500, {"ok": False, "error": "sfu token mint failed"}
