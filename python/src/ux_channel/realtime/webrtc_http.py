"""
HTTP helpers for the WebRTC plane — keep FastAPI routes thin.

Mirrors the style of ``push_security`` / ``ws_security``: pure functions,
explicit status+body dicts, no framework imports.

Security chain (every poll/post)::

    authorize_rtc (origin + ticket)
    → peer id: only its own characters, min length
    → allow_rtc_traffic (rate)
    → store.poll / store.signal
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Mapping

from ux_channel.devtools.ticket_revoke import _token_id
from ux_channel.realtime.webrtc import (
    _peer_id_ok,
    _sanitize_id,
    allow_rtc_traffic,
    authorize_rtc,
    get_rtc_store,
    verify_rtc_ticket,
)
from ux_channel.realtime.webrtc_metrics import note_auth_fail

__all__ = [
    "handle_rtc_poll",
    "handle_rtc_post",
    "handle_rtc_ice",
    "extract_rtc_ticket",
]


def extract_rtc_ticket(
    *,
    query: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    body: Mapping[str, Any] | None = None,
) -> str | None:
    """Ticket from JSON body, query, ``X-Channel-Rtc-Ticket`` or ``Authorization: Bearer``."""
    if body and body.get("ticket"):
        return str(body["ticket"])
    if query and query.get("ticket"):
        return str(query["ticket"])
    if headers:
        low = {k.lower(): str(v) for k, v in headers.items()}
        if low.get("x-channel-rtc-ticket"):
            return low["x-channel-rtc-ticket"]
        scheme, _, bearer = low.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":  # how WHIP clients send it
            return bearer.strip() or None
    return None


def _gate(
    config: Any,
    *,
    room: str,
    peer: str,
    ticket: str | None,
    origin: str | None,
    host: str | None,
    client_key: str = "",
    cost: float = 1.0,
    revocations: Any = None,
    whip: bool = False,
) -> tuple[int, dict[str, Any]] | None:
    """Shared auth + peer + rate gate. Returns error response or None if OK."""
    ok, reason = authorize_rtc(
        config, room, ticket=ticket, origin=origin, host=host, revocations=revocations
    )
    if not ok:
        note_auth_fail()
        return 403, {"ok": False, "error": reason or "unauthorized"}
    if not peer or _sanitize_id(peer) != peer or not _peer_id_ok(peer, config):
        return 400, {"ok": False, "error": "invalid peer id"}
    if peer.startswith("whip-") and not whip:
        return 403, {"ok": False, "error": "peer id reserved for WHIP/WHEP"}
    allowed, why = allow_rtc_traffic(
        config,
        ticket=ticket if getattr(config, "webrtc_require_ticket", False) else None,
        cost=cost,
        client_key=client_key,
    )
    if not allowed:
        return 429, {"ok": False, "error": why or "rate limited"}
    return None


def gate_whip(
    config: Any, *, room: str, slot: str, ticket: str | None, revocations: Any, **gate: Any
) -> tuple[tuple[int, dict[str, Any]] | None, str, str]:
    """``_gate`` for a WHIP/WHEP request, the peer id its ticket owns, and the ticket's id.

    The id follows the ticket's ``sub`` (the ticket itself without one), so a
    renewed ticket keeps the session and another member cannot take it.
    """
    ok, sub = verify_rtc_ticket(config, ticket, room, revocations=revocations) if ticket else (False, "")
    ticket_id = _token_id(ticket) if ok else ""
    owner = "" if not ok else f"sub:{sub}" if sub else f"ticket:{ticket_id}"
    secret = str(getattr(config, "secret", None) or "")
    peer = f"whip-{slot}-" + hmac.new(secret.encode(), owner.encode(), hashlib.sha256).hexdigest()[:16]
    err = _gate(
        config, room=room, peer=peer, ticket=ticket, revocations=revocations, whip=True, **gate
    )
    return err, peer, ticket_id


def whip_publisher(store: Any, room: str, revocations: Any) -> str | None:
    """Peer id of the room's publisher. Frees the slot when its ticket was revoked."""
    held = store.publisher(room)
    if held and held[1] and revocations.store.is_revoked(held[1]):
        if store.release_publisher(room, held):
            store.leave(room, held[0])
        held = store.publisher(room)  # someone else may have it by now
    return held[0] if held else None


def handle_rtc_poll(
    config: Any,
    *,
    room: str,
    peer: str,
    name: str = "",
    since: int = 0,
    ticket: str | None = None,
    origin: str | None = None,
    host: str | None = None,
    client_key: str = "",
    revocations: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Authorize + rate-limit + poll. Returns ``(http_status, body_dict)``."""
    err = _gate(
        config,
        room=room,
        peer=peer,
        ticket=ticket,
        origin=origin,
        host=host,
        client_key=client_key,
        cost=1.0,
        revocations=revocations,
    )
    if err is not None:
        return err
    store = get_rtc_store(config)
    try:
        out = store.poll(room, peer, name=name, since=since)
        return 200, out
    except OverflowError as exc:
        return 409, {"ok": False, "error": str(exc)}
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}


def handle_rtc_post(
    config: Any,
    body: Mapping[str, Any],
    *,
    ticket: str | None = None,
    origin: str | None = None,
    host: str | None = None,
    client_key: str = "",
    revocations: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Authorize + rate-limit + signal|leave."""
    if not isinstance(body, Mapping):
        return 400, {"ok": False, "error": "object required"}
    room = str(body.get("room") or "default")
    tok = ticket or (str(body.get("ticket")) if body.get("ticket") else None)
    op = str(body.get("op") or "").lower()
    # Gate the id the store will act on: leave takes "peer" first, signal "from".
    ids = ("peer", "from") if op == "leave" else ("from", "peer")
    peer = str(body.get(ids[0]) or body.get(ids[1]) or "")
    # signal floods cost more than leave
    cost = 2.0 if op == "signal" else 1.0
    err = _gate(
        config,
        room=room,
        peer=peer or "anon",
        ticket=tok,
        origin=origin,
        host=host,
        client_key=client_key,
        cost=cost,
        revocations=revocations,
    )
    if err is not None:
        return err

    store = get_rtc_store(config)
    try:
        if op == "leave":
            return 200, store.leave(room, peer)
        if op == "signal":
            kind = str(body.get("kind") or "")
            out = store.signal(
                room,
                from_peer=str(body.get("from") or ""),
                to_peer=str(body.get("to") or ""),
                kind=kind,
                payload=body.get("payload"),
            )
            return 200, out
        return 400, {"ok": False, "error": "op must be signal|leave"}
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    except OverflowError as exc:
        return 409, {"ok": False, "error": str(exc)}


def handle_rtc_ice(
    config: Any,
    *,
    room: str = "default",
    ticket: str | None = None,
    origin: str | None = None,
    host: str | None = None,
    sub: str = "uid",
    ttl_s: int | None = None,
    client_key: str = "",
    revocations: Any = None,
) -> tuple[int, dict[str, Any]]:
    """
    Authenticated ICE list (STUN + short-lived TURN).

    Same checks as poll (origin, ticket, rate). Never for anonymous HTML embeds.
    """
    ok, reason = authorize_rtc(
        config, room, ticket=ticket, origin=origin, host=host, revocations=revocations
    )
    if not ok:
        note_auth_fail()
        return 403, {"ok": False, "error": reason or "unauthorized"}
    allowed, why = allow_rtc_traffic(
        config,
        ticket=ticket if getattr(config, "webrtc_require_ticket", False) else None,
        client_key=client_key,
    )
    if not allowed:
        return 429, {"ok": False, "error": why or "rate limited"}
    # Build via a lightweight plane-less helper
    from ux_channel.realtime.webrtc_turn import ice_servers_with_turn

    stun = [{"urls": "stun:stun.l.google.com:19302"}]
    # honor config.webrtc_ice_servers stun-only entries
    extra = getattr(config, "webrtc_ice_servers", None) if config else None
    if extra:
        stun = [
            {"urls": s["urls"]}
            for s in extra
            if isinstance(s, dict) and s.get("urls") and not s.get("credential")
        ] or stun
    servers = ice_servers_with_turn(
        stun=stun, username=sub or "uid", ttl_s=ttl_s
    )
    return 200, {"ok": True, "iceServers": servers, "room": room}
