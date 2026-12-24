"""
Ticket revocation — logout / ban kills live push tickets.

WHY
---
HMAC tickets cannot be "deleted" cryptographically. A denylist makes logout
meaningful for push, WS, RTC, workplace and MCP session tickets. Each Channel
has its own list object, ``ch.registry.revocations``. It is kept in Redis when
the Channel has one, else in a shared state store (``FileStateStore``), and both
are shared by every Channel on them. Without either it lives in this process:
lost on restart, unknown to other workers.

USAGE
-----
::

    ch.revoke_ticket(ticket)
    assert ch.registry.revocations.is_revoked(ticket)
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, Callable, Optional, Protocol

from itsdangerous.encoding import base64_decode
from itsdangerous.exc import BadData

logger = logging.getLogger("ux_channel.ticket_revoke")

# How long a revoked ticket is remembered: raising a ticket age to 30 days later
# does not bring one back.
_KEEP_S = 30 * 86400.0
# Workers' clocks and the store's clock (Redis TTL) may disagree.
_SKEW_S = 300.0


def _token_id(ticket: str) -> str:
    """Identity of a ticket: the bytes its signature covers, plus the decoded signature.

    Never the raw string: several base64 spellings decode to the same signature,
    and itsdangerous accepts them all.
    """
    signed, _, sig = ticket.encode("utf-8").rpartition(b".")
    try:
        sig = base64_decode(sig)
    except BadData:
        pass  # verifies nowhere
    return hashlib.sha256(signed + b"." + sig).hexdigest()[:32]


class RevocationStore(Protocol):
    def revoke(self, token_id: str, *, ttl_s: float = 3600) -> None:
        """Remember for ``ttl_s``; never shortens an earlier, longer revoke."""

    def is_revoked(self, token_id: str) -> bool: ...


class MemoryRevocationStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}

    def revoke(self, token_id: str, *, ttl_s: float = 3600) -> None:
        now = time.time()
        with self._lock:
            while self._until and next(iter(self._until.values())) < now:
                del self._until[next(iter(self._until))]  # oldest first
            until = max(now + max(1.0, float(ttl_s)), self._until.pop(token_id, 0.0))
            self._until[token_id] = until

    def is_revoked(self, token_id: str) -> bool:
        now = time.time()
        with self._lock:
            exp = self._until.get(token_id)
            if exp is None:
                return False
            if exp < now:
                del self._until[token_id]
                return False
            return True


class RedisRevocationStore:
    def __init__(self, redis_url: str | Any, *, prefix: str = "uidch:revoke:") -> None:
        from ux_channel.redis_extra import _client

        self.r = _client(redis_url)
        self.prefix = prefix

    def revoke(self, token_id: str, *, ttl_s: float = 3600) -> None:
        key, ttl = f"{self.prefix}{token_id}", int(max(1, ttl_s))
        if not self.r.set(key, "1", ex=ttl, nx=True) and self.r.ttl(key) < ttl:
            self.r.set(key, "1", ex=ttl)

    def is_revoked(self, token_id: str) -> bool:
        return bool(self.r.get(f"{self.prefix}{token_id}"))


class StateRevocationStore:
    """Over a shared StateStore, so its other processes and a restart see a revoke."""

    # "/" never appears in a state key, so no st.shared / st.session key can touch it.
    PREFIX = "ticket/revoked/"

    def __init__(self, state: Any) -> None:
        self.state = state

    def revoke(self, token_id: str, *, ttl_s: float = 3600) -> None:
        key, until = self.PREFIX + token_id, time.time() + ttl_s
        if self.state.set_if_absent(key, until, ttl_s=ttl_s):
            return
        if self.state.get(key, 0) < until:
            self.state.set(key, until)
            self.state.expire(key, ttl_s)

    def is_revoked(self, token_id: str) -> bool:
        return self.state.get(self.PREFIX + token_id) is not None


class TicketRevocationList:
    """One Channel's revoked tickets; ``min_ttl_s`` must cover the life of any ticket."""

    def __init__(
        self, store: Optional[RevocationStore] = None, *, min_ttl_s: float = _KEEP_S
    ) -> None:
        self.store: RevocationStore = store or MemoryRevocationStore()
        self.min_ttl_s = min_ttl_s
        self._hook_lock = threading.Lock()
        self._hooks: dict[str, list[Callable[[], None]]] = {}

    def on_revoke(self, ticket: str, callback: Callable[[], None]) -> None:
        """Run ``callback`` on this process when ``ticket`` is revoked.

        ``callback`` should unsubscribe or close the socket. It runs
        synchronously inside ``revoke``, before ``revoke`` returns.
        """
        if not ticket or callback is None:
            return
        tid = _token_id(ticket)
        with self._hook_lock:
            self._hooks.setdefault(tid, []).append(callback)

    def cancel_on_revoke(self, ticket: str, callback: Callable[[], None]) -> None:
        if not ticket or callback is None:
            return
        tid = _token_id(ticket)
        with self._hook_lock:
            hooks = self._hooks.get(tid)
            if not hooks:
                return
            self._hooks[tid] = [h for h in hooks if h is not callback]
            if not self._hooks[tid]:
                del self._hooks[tid]

    def revoke(self, ticket: str, *, ttl_s: float = 0) -> None:
        """Refuse ``ticket`` from now on, for ``min_ttl_s`` or a longer ``ttl_s``.

        A store error is raised after this process's sockets are closed.
        """
        if not ticket:
            return
        tid = _token_id(ticket)
        try:
            self.store.revoke(tid, ttl_s=max(self.min_ttl_s, ttl_s))
        finally:
            with self._hook_lock:
                hooks = self._hooks.pop(tid, [])
            for hook in hooks:
                try:
                    hook()
                except Exception:
                    logger.exception("ticket revoke hook failed")

    def is_revoked(self, ticket: str) -> bool:
        if not ticket:
            return False
        return self.store.is_revoked(_token_id(ticket))


def revocations_from_config(
    config: Any, *, redis_url: Optional[str] = None
) -> TicketRevocationList:
    ages = (
        float(getattr(config, name, None) or 0)
        for name in (
            "push_ticket_max_age",
            "webrtc_ticket_max_age",
            "workplace_ticket_max_age",
            "mcp_session_ttl_s",
        )
    )
    return TicketRevocationList(
        RedisRevocationStore(redis_url) if redis_url else None,
        min_ttl_s=max(_KEEP_S, *ages) + _SKEW_S,
    )


def ticket_revoked(revocations: Optional[TicketRevocationList], ticket: str) -> bool:
    if revocations is None:
        raise TypeError("checking a ticket needs its Channel's list: revocations=ch.registry.revocations")
    return revocations.is_revoked(ticket)
