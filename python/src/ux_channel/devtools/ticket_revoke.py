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
    ch.revoke_subject("user-7")  # every ticket signed for this ``sub`` so far
    assert ch.registry.revocations.is_revoked(ticket)

An add-on gets tickets of its own that both calls end, see ``TicketKind``::

    seats = ch.registry.revocations.add_kind("my-addon-seat-v1", max_age=300)
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import logging
import math
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, NamedTuple, Optional, Protocol

from itsdangerous import URLSafeTimedSerializer
from itsdangerous.encoding import base64_decode, base64_encode
from itsdangerous.exc import BadData, SignatureExpired

logger = logging.getLogger("ux_channel.ticket_revoke")

# How long a revoked ticket is remembered: raising a ticket age to 30 days later
# does not bring one back.
_KEEP_S = 30 * 86400.0
# Workers' clocks and the store's clock (Redis TTL) may disagree.
_SKEW_S = 300.0
# A revoked subject's tickets are refused up to this long after the revoke: another
# worker's clock may be ahead. Not longer, because the subject may sign in again.
_ISSUE_SKEW_S = 5.0
# Later than any ticket is issued, and a number that JSON can hold.
_ALWAYS = 1e12

# Here, so that a check does not load the modules of the other kinds.
PUSH_TICKET_SALT = "ux-channel-push-ticket"
RTC_TICKET_SALT = "ux-channel-rtc-v1"
WORKPLACE_TICKET_SALT = "ux-channel-workplace-v1"
MCP_TICKET_SALT = "ux-channel-mcp-session-v1"
_SALTS = (PUSH_TICKET_SALT, RTC_TICKET_SALT, WORKPLACE_TICKET_SALT, MCP_TICKET_SALT)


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


def _subject_id(sub: str) -> str:
    return hashlib.sha256(b"sub\0" + sub.encode("utf-8", "surrogatepass")).hexdigest()[:32]


class RevocationStore(Protocol):
    """Marks by id, of a ticket or of a subject."""

    def revoke(self, key_id: str, *, before: float = _ALWAYS, ttl_s: float = 3600) -> None:
        """Remember for ``ttl_s`` to refuse what was issued up to ``before``.

        Never lowers nor shortens an earlier mark, also when two workers write at once.
        """

    def marks(self, *key_ids: str) -> list[Optional[float]]:
        """``before`` of each id, or None."""


class MemoryRevocationStore:
    _in_memory = True

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._marks: dict[str, tuple[float, float]] = {}  # before, until

    def revoke(self, key_id: str, *, before: float = _ALWAYS, ttl_s: float = 3600) -> None:
        now = time.time()
        with self._lock:
            while self._marks and next(iter(self._marks.values()))[1] < now:
                del self._marks[next(iter(self._marks))]  # oldest first
            held = self._marks.pop(key_id, (0.0, 0.0))
            self._marks[key_id] = max(before, held[0]), max(now + max(1.0, float(ttl_s)), held[1])

    def marks(self, *key_ids: str) -> list[Optional[float]]:
        now = time.time()
        with self._lock:
            held = [self._marks.get(key_id, (0.0, 0.0)) for key_id in key_ids]
        return [before if until >= now else None for before, until in held]


class RedisRevocationStore:
    def __init__(self, redis_url: str | Any, *, prefix: str = "uidch:revoke:") -> None:
        from ux_channel.redis_extra import _client

        self.r = _client(redis_url)
        self.prefix = prefix

    def revoke(self, key_id: str, *, before: float = _ALWAYS, ttl_s: float = 3600) -> None:
        key, ttl = f"{self.prefix}{key_id}", int(max(1, ttl_s))

        def extend(pipe: Any) -> None:
            held, left = pipe.get(key), pipe.ttl(key)
            pipe.multi()
            pipe.set(key, max(before, float(held or 0)), ex=max(ttl, left))

        self.r.transaction(extend, key)  # runs again if another worker wrote the key

    def marks(self, *key_ids: str) -> list[Optional[float]]:
        held = self.r.mget([f"{self.prefix}{key_id}" for key_id in key_ids])
        return [None if before is None else float(before) for before in held]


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

    def revoke(self, key_id: str, *, before: float = _ALWAYS, ttl_s: float = 3600) -> None:
        now = time.time()

        def extend(held: Any) -> list[float]:
            old_before, old_until = held or (0, 0)
            return [max(before, old_before), max(now + ttl_s, old_until)]

        self.state.change(self.PREFIX + key_id, extend, ttl_s=lambda mark: mark[1] - now)

    def marks(self, *key_ids: str) -> list[Optional[float]]:
        held = [self.state.get(self.PREFIX + key_id) for key_id in key_ids]
        return [mark and mark[0] for mark in held]


def _signer(config: Any, ticket: str, salts: Iterable[str] = _SALTS) -> Optional[URLSafeTimedSerializer]:
    """What signed this ticket of one of the kinds ``salts``; None if ``config`` did not."""
    keys = [getattr(config, "secret", None), *(getattr(config, "previous_secrets", ()) or ())]
    for secret in filter(None, keys):
        for salt in salts:
            serializer = URLSafeTimedSerializer(str(secret), salt=salt)
            # validate() checks the signature only; loads_unsafe() also unpacks an unsigned payload.
            if serializer.make_signer(salt).validate(ticket):
                return serializer
    return None


def signed_ticket(config: Any, ticket: str) -> bool:
    """True for a push, RTC, workplace or MCP session ticket signed by ``config``, also an expired one."""
    return _signer(config, ticket) is not None


class _Told(NamedTuple):
    """An add-on that hears of a revoke, in threads of its own: a slow one holds up no other."""

    name: str
    salt: str
    call: Callable[[dict[str, Any]], Any]
    threads: ThreadPoolExecutor

    def tell(self, claims: dict[str, Any]) -> None:
        def run() -> None:
            try:
                if inspect.isawaitable(self.call(claims)):  # a lambda around an async function, for example
                    raise TypeError("on_revoke returned something to await, and nobody does")
            except BaseException:  # else a SystemExit would go unseen here
                logger.exception("on_revoke of %r failed", self.name)

        try:
            self.threads.submit(run)
        except RuntimeError:  # no new threads, because the process ends
            logger.exception("on_revoke of %r did not run", self.name)


class TicketRevocationList:
    """One Channel's revoked tickets; ``min_ttl_s`` must cover the life of any ticket."""

    _wraps = "store"

    def __init__(
        self, store: Optional[RevocationStore] = None, *, min_ttl_s: float = _KEEP_S + _SKEW_S
    ) -> None:
        self.store: RevocationStore = store or MemoryRevocationStore()
        self.min_ttl_s = min_ttl_s
        self._config: Any = None  # reads the subject of a ticket
        self._salts = _SALTS
        self._told: list[_Told] = []
        # Kept: an open stream asks before each item, and a signature costs 0.2 ms.
        self._signed_ref = functools.lru_cache(4096)(self._read_ref)
        self._hook_lock = threading.Lock()
        self._hooks: dict[str, list[Callable[[], None]]] = {}

    def cover(self, config: Any) -> None:
        """Read the tickets of ``config``, and keep revokes at least as long as it accepts one.

        Not those already stored, also by a worker whose config has shorter ages.
        """
        self._config = config
        self._signed_ref.cache_clear()
        ages = (
            float(getattr(config, "push_ticket_max_age", None) or 0),
            float(getattr(config, "webrtc_ticket_max_age", None) or 0),  # workplace tickets too
            float(getattr(config, "mcp_session_ttl_s", None) or 0),
        )
        self.min_ttl_s = max(self.min_ttl_s, max(ages) + _SKEW_S)

    def add_kind(
        self, name: str, *, max_age: float, on_revoke: Optional[Callable[[dict[str, Any]], Any]] = None
    ) -> TicketKind:
        """Tickets of an add-on, accepted for ``max_age`` seconds.

        Call it in every process that signs, reads or revokes: one that does not know the kind may
        forget a revoke too early. ``ValueError`` if another add-on here has that ``name``.

        ``on_revoke(claims)`` is for what runs outside this app and has to be told. It gets the
        claims of a revoked ticket of this kind, also an expired one, or only ``{"sub": ...}`` for
        ``revoke_subject``, whether or not that person has a ticket. It runs once for each call, only
        in the process and for the Channel where that call was made, in a thread, after the revoke
        is stored or has failed. The revoke does not wait for it, and its errors are only logged.
        """
        if on_revoke is not None and (not callable(on_revoke) or inspect.iscoroutinefunction(on_revoke)):
            raise TypeError("on_revoke must be a plain function: it runs in a thread")
        salt = f"ux-channel-kind:{name}"  # never what signs something of the Channel
        if not name or salt in self._salts:
            raise ValueError(f"a kind of tickets needs a name of its own, not {name!r}")
        if not 0 < max_age < math.inf:
            raise ValueError("max_age must be a positive number of seconds")
        self._salts += (salt,)
        self.min_ttl_s = max(self.min_ttl_s, max_age + _SKEW_S)
        if on_revoke is not None:
            threads = ThreadPoolExecutor(4, thread_name_prefix=f"ux-channel-revoke-{name}")
            self._told.append(_Told(name, salt, on_revoke, threads))
        return TicketKind(self, salt, max_age)

    def ref(self, ticket: str) -> str:
        """What ``ref_revoked`` needs to know of a ticket: neither the ticket nor its subject in clear."""
        signed, _, sig = ticket.encode("utf-8").rpartition(b".")
        try:
            # One spelling: base64 skips foreign characters, so one ticket could fill the cache.
            return self._signed_ref((signed + b"." + base64_encode(base64_decode(sig))).decode("utf-8"))
        except BadData:
            return _token_id(ticket)

    def _read_ref(self, ticket: str) -> str:
        signer = self._config and _signer(self._config, ticket, self._salts)
        if not signer:  # raised, because the cache would keep what anyone sends
            raise BadData("not signed here")
        claims, issued = signer.loads(ticket, return_timestamp=True)
        token_id, sub = _token_id(ticket), claims.get("sub")
        if sub is None or sub == "":
            return token_id
        return f"{token_id}:{_subject_id(str(sub))}:{issued.timestamp():.0f}"

    def ref_revoked(self, ref: str) -> bool:
        token_id, *subject = ref.split(":")
        ticket_mark, *subject_mark = self.store.marks(token_id, *subject[:1])
        return ticket_mark is not None or any(
            mark is not None and float(subject[1]) <= mark for mark in subject_mark
        )

    def on_revoke(self, ticket: str, callback: Callable[[], None]) -> None:
        """Run ``callback`` on this process when ``ticket`` or its subject is revoked.

        ``callback`` should unsubscribe or close the socket. It runs
        synchronously inside ``revoke``, before ``revoke`` returns.
        """
        if not ticket or callback is None:
            return
        ids = self.ref(ticket).split(":")[:2]
        with self._hook_lock:
            for key_id in ids:
                self._hooks.setdefault(key_id, []).append(callback)

    def cancel_on_revoke(self, ticket: str, callback: Callable[[], None]) -> None:
        if not ticket or callback is None:
            return
        ids = self.ref(ticket).split(":")[:2]
        with self._hook_lock:
            for key_id in ids:
                left = [h for h in self._hooks.pop(key_id, []) if h != callback]  # not `is`: each read of a method is a new object
                if left:
                    self._hooks[key_id] = left

    def revoke(self, ticket: str, *, ttl_s: float = 0) -> None:
        """Refuse ``ticket`` from now on, for ``min_ttl_s`` or a longer ``ttl_s``.

        A store error is raised after this process's sockets are closed.
        """
        if ticket:
            try:
                self._revoke(_token_id(ticket), _ALWAYS, ttl_s)
            finally:
                for told in self._told:
                    if signer := _signer(self._config, ticket, (told.salt,)):
                        told.tell(signer.loads(ticket))

    def revoke_subject(self, sub: str, *, for_good: bool = False) -> None:
        """Refuse every ticket signed for ``sub`` so far; ``for_good`` also later ones.

        Kept for ``min_ttl_s``. A store error is raised after this process's sockets are closed.
        """
        if not isinstance(sub, str) or not sub:
            raise ValueError("sub must be a text that is not empty: tickets without one belong to nobody")
        if self._config is None:  # else nothing here could read whose a ticket is
            raise RuntimeError("revoke_subject needs the config of its Channel: mount it first")
        try:
            self._revoke(_subject_id(sub), _ALWAYS if for_good else time.time() + _ISSUE_SKEW_S)
        finally:
            for told in self._told:
                told.tell({"sub": sub})

    def _revoke(self, key_id: str, before: float, ttl_s: float = 0) -> None:
        try:
            self.store.revoke(key_id, before=before, ttl_s=max(self.min_ttl_s, ttl_s))
        finally:
            with self._hook_lock:
                hooks = self._hooks.pop(key_id, [])
            for hook in hooks:
                try:
                    hook()
                except Exception:
                    logger.exception("ticket revoke hook failed")

    def is_revoked(self, ticket: str) -> bool:
        if not ticket:
            return False
        try:
            ref = self.ref(ticket)
        except UnicodeEncodeError:  # a lone surrogate from JSON: no ticket has one
            return True
        return self.ref_revoked(ref)


class TicketKind:
    """The tickets of one add-on. Only ``TicketRevocationList.add_kind`` makes one."""

    def __init__(self, revocations: TicketRevocationList, salt: str, max_age: float) -> None:
        self._revocations, self._salt, self._max_age = revocations, salt, max_age

    def sign(self, sub: str, **claims: Any) -> str:
        """A new ticket for ``sub``, whom ``ch.revoke_subject`` signs out; ``""`` if it is nobody's.

        Its holder can read ``claims``, but not change them. No two tickets are alike.
        """
        if not isinstance(sub, str):
            raise TypeError(f"sub must be a text, not {type(sub).__name__}")
        secret = getattr(self._revocations._config, "secret", None)
        if not secret:
            raise RuntimeError("a ticket needs the config of its Channel: mount it first")
        signer = URLSafeTimedSerializer(str(secret), salt=self._salt)
        return signer.dumps({**claims, "sub": sub, "jti": secrets.token_urlsafe(16)})

    def read(self, ticket: Any) -> dict[str, Any]:
        """The claims, with ``sub`` and ``jti``. Raises ``PermissionError("why")``, as ``add_socket`` wants it.

        Refused are a ticket of another kind, one that is too old, and one that is revoked.
        A store error is raised too. It waits for the store: in an ``async def`` call it in a thread.
        """
        try:
            signer = isinstance(ticket, str) and _signer(self._revocations._config, ticket, (self._salt,))
            claims = signer and signer.loads(ticket, max_age=self._max_age)
        except SignatureExpired:
            raise PermissionError("ticket expired") from None
        except (BadData, UnicodeEncodeError):  # a lone surrogate from JSON
            claims = None
        if not claims:
            raise PermissionError("invalid ticket")
        if self._revocations.is_revoked(ticket):
            raise PermissionError("ticket revoked")
        return claims


def ticket_revoked(revocations: Optional[TicketRevocationList], ticket: str) -> bool:
    if revocations is None:
        raise TypeError("checking a ticket needs its Channel's list: revocations=ch.registry.revocations")
    return revocations.is_revoked(ticket)
