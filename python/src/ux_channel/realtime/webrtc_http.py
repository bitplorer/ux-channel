"""
HTTP helpers for the WebRTC plane — keep FastAPI routes thin.

Mirrors the style of ``push_security`` / ``ws_security``: pure functions,
explicit status+body dicts, no framework imports.

Security chain (every poll/post)::

    authorize_rtc (origin + ticket)
    → peer id: only its own characters, min length, then the ticket owner's part
    → allow_rtc_traffic (rate)
    → store.poll / store.signal
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any, Mapping

from ux_channel.devtools.ticket_revoke import _token_id
from ux_channel.protocol.types import typed
from ux_channel.realtime.webrtc import (
    GUEST,
    _peer_id_ok,
    _sanitize_id,
    allow_rtc_traffic,
    authorize_rtc,
    get_rtc_store,
    read_rtc_ticket,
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


def _own_peer_id(config: Any, room: str, peer: str, ticket: str, sub: str) -> str:
    """``peer`` ending in the part that belongs to the ticket's owner, added once.

    The owner is the ticket's ``sub`` (the ticket itself without one), so a
    renewed ticket keeps the id. Only the server can make the part, and it
    differs per room, so nobody can claim a member's id or follow a user
    from room to room.
    """
    secret = str(getattr(config, "secret", None) or "")
    key = hmac.new(secret.encode(), b"ux-channel-rtc-peer-v1", hashlib.sha256).digest()
    owner = f"sub:{sub}" if sub else f"ticket:{_token_id(ticket)}"
    digest = hmac.new(key, f"{room}\0{owner}".encode(), hashlib.sha256).hexdigest()
    part = "." + digest[:24]  # 96 bits
    if hmac.compare_digest(peer[-len(part):].encode(), part.encode()):
        return peer
    return peer + part


def ticket_identity(config: Any, room: str, ticket: str | None, sub: str) -> str:
    """The name for SFU and TURN credentials: the ticket's ``sub``, else ``guest.<part>``.

    A guest keeps the name as long as the ticket. Only the server can make the
    part, so no guest can ask for a user's name or for another guest's.
    """
    return sub or _own_peer_id(config, room, GUEST[:-1], ticket or secrets.token_urlsafe(16), "")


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
    limiter: Any = None,
    whip: bool = False,
) -> tuple[tuple[int, dict[str, Any]] | None, str]:
    """Shared auth + peer + rate gate: ``(error response or None, the caller's peer id)``.

    Use only the returned id after this: with tickets required it is the
    caller's own, whatever the request asked for.
    """
    ok, sub_or_reason = authorize_rtc(
        config, room, ticket=ticket, origin=origin, host=host, revocations=revocations
    )
    if not ok:
        note_auth_fail()
        return (403, {"ok": False, "error": sub_or_reason or "unauthorized"}), ""
    if not peer or _sanitize_id(peer) != peer or not _peer_id_ok(peer, config):
        return (400, {"ok": False, "error": "invalid peer id"}), ""
    if peer.startswith("whip-") and not whip:
        return (403, {"ok": False, "error": "peer id reserved for WHIP/WHEP"}), ""
    if not getattr(config, "webrtc_require_ticket", False):
        ticket = None  # not checked, so it names nobody
    if ticket:
        peer = _own_peer_id(config, room, peer, ticket, sub_or_reason)
        if len(peer) > 64:
            return (400, {"ok": False, "error": "peer id longer than 39 characters"}), ""
    allowed, why = allow_rtc_traffic(limiter, ticket=ticket, cost=cost, client_key=client_key)
    if not allowed:
        return (429, {"ok": False, "error": why or "rate limited"}), ""
    return None, peer


def gate_whip(
    config: Any, *, room: str, slot: str, ticket: str | None, revocations: Any, **gate: Any
) -> tuple[tuple[int, dict[str, Any]] | None, str, str]:
    """``_gate`` for a WHIP/WHEP request, its peer id, and the ticket's id."""
    peer, ticket_id, claims = f"whip-{slot}", "", None
    if ticket:
        claims, _ = read_rtc_ticket(config, ticket, room, revocations=revocations)
    if claims is not None:  # a valid ticket owns its slot even where none is required
        ticket_id = _token_id(ticket)
        peer = _own_peer_id(config, room, peer, ticket, str(claims.get("sub") or ""))
    err, peer = _gate(
        config, room=room, peer=peer, ticket=ticket, revocations=revocations, whip=True, **gate
    )
    if (
        err is None
        and slot == "pub"
        and getattr(config, "webrtc_require_ticket", False)
        and not (claims or {}).get("publish")
    ):
        why = "this ticket may not publish: sign it with sign_ticket(room, publish=True)"
        err = 403, {"ok": False, "error": why}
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
    limiter: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Authorize + rate-limit + poll. Returns ``(http_status, body_dict)``."""
    err, peer = _gate(
        config,
        room=room,
        peer=peer,
        ticket=ticket,
        origin=origin,
        host=host,
        client_key=client_key,
        cost=1.0,
        revocations=revocations,
        limiter=limiter,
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
    limiter: Any = None,
) -> tuple[int, dict[str, Any]]:
    """Authorize + rate-limit + signal|leave."""
    if not isinstance(body, Mapping):
        return 400, {"ok": False, "error": "object required"}
    try:
        room = typed(body, str, "room") or "default"
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    tok = ticket or (str(body.get("ticket")) if body.get("ticket") else None)
    op = str(body.get("op") or "").lower()
    # Gate the id the store will act on: leave takes "peer" first, signal "from".
    ids = ("peer", "from") if op == "leave" else ("from", "peer")
    peer = str(body.get(ids[0]) or body.get(ids[1]) or "")
    # signal floods cost more than leave
    cost = 2.0 if op == "signal" else 1.0
    err, peer = _gate(
        config,
        room=room,
        peer=peer,
        ticket=tok,
        origin=origin,
        host=host,
        client_key=client_key,
        cost=cost,
        revocations=revocations,
        limiter=limiter,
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
                from_peer=peer,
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
    client_key: str = "",
    revocations: Any = None,
    limiter: Any = None,
) -> tuple[int, dict[str, Any]]:
    """
    Authenticated ICE list (STUN + short-lived TURN).

    Same checks as poll (origin, ticket, rate). Never for anonymous HTML embeds.
    The TURN user is the ticket's owner and the server sets the lifetime.
    """
    ok, sub_or_reason = authorize_rtc(
        config, room, ticket=ticket, origin=origin, host=host, revocations=revocations
    )
    if not ok:
        note_auth_fail()
        return 403, {"ok": False, "error": sub_or_reason or "unauthorized"}
    if not getattr(config, "webrtc_require_ticket", False):
        ticket = None  # not checked, so it names nobody
    allowed, why = allow_rtc_traffic(limiter, ticket=ticket, client_key=client_key)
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
        stun=stun, username=ticket_identity(config, room, ticket, sub_or_reason)
    )
    return 200, {"ok": True, "iceServers": servers, "room": room}
