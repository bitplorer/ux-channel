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
import inspect
import logging
import threading
import time
from typing import Any, Callable, Optional, Protocol

from itsdangerous import URLSafeTimedSerializer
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
    _in_memory = True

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

        def extend(pipe: Any) -> None:
            longer = pipe.ttl(key) >= ttl
            pipe.multi()
            if not longer:
                pipe.set(key, "1", ex=ttl)

        self.r.transaction(extend, key)  # runs again if another worker wrote the key

    def is_revoked(self, token_id: str) -> bool:
        return bool(self.r.get(f"{self.prefix}{token_id}"))


class StateRevocationStore:
    """Over a shared StateStore, so its other processes and a restart see a revoke."""

    _wraps = "state"

    # "/" never appears in a state key, so no st.shared / st.session key can touch it.
    PREFIX = "ticket/revoked/"

    def __init__(self, state: Any) -> None:
        try:
            inspect.signature(state.change).bind("key", max, ttl_s=max)
        except (AttributeError, TypeError) as exc:
            # Else the first revoke would fail, and its ticket stay valid.
            raise TypeError(f"{type(state).__name__}.change must take ttl_s=, as StateStore.change does") from exc
        self.state = state

    def revoke(self, token_id: str, *, ttl_s: float = 3600) -> None:
        now = time.time()
        self.state.change(
            self.PREFIX + token_id,
            lambda old: max(old or 0, now + ttl_s),
            ttl_s=lambda until: until - now,
        )

    def is_revoked(self, token_id: str) -> bool:
        return self.state.get(self.PREFIX + token_id) is not None


def signed_ticket(config: Any, ticket: str) -> bool:
    """True for a push, RTC or workplace ticket signed by ``config``, also an expired one."""
    from ux_channel.realtime.webrtc import RTC_TICKET_SALT
    from ux_channel.security.push_security import _PUSH_SALT
    from ux_channel.workplace.ticket import WORKPLACE_TICKET_SALT

    secrets = [getattr(config, "secret", None), *(getattr(config, "previous_secrets", ()) or ())]
    # validate() checks the signature only; loads_unsafe() also unpacks an unsigned payload.
    return any(
        URLSafeTimedSerializer(str(secret), salt=salt).make_signer(salt).validate(ticket)
        for secret in secrets
        if secret
        for salt in (_PUSH_SALT, RTC_TICKET_SALT, WORKPLACE_TICKET_SALT)
    )


class TicketRevocationList:
    """One Channel's revoked tickets; ``min_ttl_s`` must cover the life of any ticket."""

    _wraps = "store"

    def __init__(
        self, store: Optional[RevocationStore] = None, *, min_ttl_s: float = _KEEP_S + _SKEW_S
    ) -> None:
        self.store: RevocationStore = store or MemoryRevocationStore()
        self.min_ttl_s = min_ttl_s
        self._hook_lock = threading.Lock()
        self._hooks: dict[str, list[Callable[[], None]]] = {}

    def cover(self, config: Any) -> None:
        """Keep revokes at least as long as ``config`` accepts a ticket.

        Not those already stored, also by a worker whose config has shorter ages.
        """
        ages = (
            float(getattr(config, "push_ticket_max_age", None) or 0),
            float(getattr(config, "webrtc_ticket_max_age", None) or 0),  # workplace tickets too
            float(getattr(config, "mcp_session_ttl_s", None) or 0),
        )
        self.min_ttl_s = max(self.min_ttl_s, max(ages) + _SKEW_S)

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
        try:
            token_id = _token_id(ticket)
        except UnicodeEncodeError:  # a lone surrogate from JSON: no ticket has one
            return True
        return self.store.is_revoked(token_id)


def ticket_revoked(revocations: Optional[TicketRevocationList], ticket: str) -> bool:
    if revocations is None:
        raise TypeError("checking a ticket needs its Channel's list: revocations=ch.registry.revocations")
    return revocations.is_revoked(ticket)
