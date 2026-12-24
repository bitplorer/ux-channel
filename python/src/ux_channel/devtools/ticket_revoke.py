"""
Ticket revocation — logout / ban kills live push tickets.

WHY
---
HMAC tickets cannot be "deleted" cryptographically. A denylist (by raw token
hash) makes logout meaningful for push, WS, RTC and workplace tickets. Each
Channel has its own, on ``ch.registry.revocations``: in its Redis when it has
one (shared by the workers of that mount path), else in this process.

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

logger = logging.getLogger("ux_channel.ticket_revoke")

_DAY_S = 86400.0


def _token_id(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()[:32]


class RevocationStore(Protocol):
    def revoke(self, token_id: str, *, ttl_s: float = 3600) -> None: ...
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
            self._until[token_id] = now + max(1.0, float(ttl_s))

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
        self.r.set(f"{self.prefix}{token_id}", "1", ex=int(max(1, ttl_s)))

    def is_revoked(self, token_id: str) -> bool:
        return bool(self.r.get(f"{self.prefix}{token_id}"))


class TicketRevocationList:
    """One Channel's revoked tickets; ``min_ttl_s`` must cover the life of any ticket."""

    def __init__(
        self, store: Optional[RevocationStore] = None, *, min_ttl_s: float = _DAY_S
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
    config: Any, *, redis_url: Optional[str] = None, path: str = ""
) -> TicketRevocationList:
    # Channels may share a Redis: one list per mount path, across that path's workers.
    store = RedisRevocationStore(redis_url, prefix=f"uidch:revoke:{path}:") if redis_url else None
    ages = (
        float(getattr(config, name, None) or 0)
        for name in ("push_ticket_max_age", "webrtc_ticket_max_age", "workplace_ticket_max_age")
    )
    # A day is the longest a workplace ticket verifies unless its max_age says more.
    return TicketRevocationList(store, min_ttl_s=max(_DAY_S, *ages))


def ticket_revoked(revocations: Optional[TicketRevocationList], ticket: str) -> bool:
    if revocations is None:
        raise TypeError("checking a ticket needs its Channel's list: revocations=ch.registry.revocations")
    return revocations.is_revoked(ticket)
