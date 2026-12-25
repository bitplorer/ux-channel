"""Intent outbox — queue Intents when the channel/mesh cannot apply them yet.

CONSTITUTION
Offline / partition does **not** invent a second mutation door.
Queued items are still Intent-shaped (action + args + optional cap metadata)
and drain through the same registry / ``Workplace.dispatch`` / agents path.

    Mesh is down or claim expired → enqueue
    Link restored / claim refreshed → drain →…"""

from __future__ import annotations

from ux_channel.protocol import serde as _serde

import hashlib
import json
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import Any, Callable, Iterable, Iterator, Mapping, NoReturn, Optional, Protocol, Sequence

__all__ = [
    "OutboxStatus",
    "OutboxItem",
    "OutboxError",
    "OutboxExpired",
    "IntentOutbox",
    "MemoryIntentOutbox",
    "RedisIntentOutbox",
    "drain_outbox",
    "attach_outbox",
    "get_outbox",
]


class OutboxError(ValueError):
    """Outbox policy or storage error."""


class OutboxExpired(OutboxError):
    """The work of this ``idempotency_key`` finished, but its item is no longer kept."""


class OutboxStatus(str, Enum):
    """Lifecycle of a queued Intent-shaped job."""

    PENDING = "pending"
    DRAINING = "draining"
    DONE = "done"
    FAILED = "failed"
    DEAD = "dead"  # max retries exceeded


@dataclass
class OutboxItem:
    """One queued Intent-shaped job."""

    id: str
    action: str
    args: dict[str, Any] = field(default_factory=dict)
    room: str = ""
    peer_id: str = ""
    scopes: tuple[str, ...] = ()
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: int = 0
    max_attempts: int = 8
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_error: Optional[str] = None
    result_ok: Optional[bool] = None
    claim: str = ""  # names the current or last claim
    idempotency_key: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["scopes"] = list(self.scopes)
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "OutboxItem":
        st = data.get("status", "pending")
        if not isinstance(st, OutboxStatus):
            st = OutboxStatus(str(st))
        return cls(
            id=str(data["id"]),
            action=str(data["action"]),
            args=dict(data.get("args") or {}),
            room=str(data.get("room") or ""),
            peer_id=str(data.get("peer_id") or ""),
            scopes=tuple(str(s) for s in (data.get("scopes") or ())),
            status=st,
            attempts=int(data.get("attempts") or 0),
            max_attempts=int(data.get("max_attempts") or 8),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or time.time()),
            last_error=data.get("last_error"),
            result_ok=data.get("result_ok"),
            claim=str(data.get("claim") or ""),
            idempotency_key=data.get("idempotency_key"),
            meta=dict(data.get("meta") or {}),
        )


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _idem_slot(room: str, peer_id: str, action: str, key: str) -> str:
    # Peers choose their own keys, so a key only means something for its caller and action.
    return _digest([str(room or ""), str(peer_id or ""), str(action), str(key)])


def _args_digest(args: Optional[Mapping[str, Any]]) -> str:
    # Of the stored form: every key is text there, so mixed key types can be sorted.
    return _digest(_serde.loads(_serde.dumps(dict(args or {}))))


def _refuse_other_args(key: str, stored: str, fingerprint: str) -> None:
    if stored != fingerprint:
        raise OutboxError(f"idempotency_key {key!r} was already used with other args")


def _refuse_expired(key: str) -> NoReturn:
    raise OutboxExpired(
        f"idempotency_key {key!r} was already used: that work finished and its item has expired"
    )


KEEP_S = 7 * 86400  # how long a done or dead item is kept
# Its key is remembered longer, so that a very late repeat is refused, not run twice.
_KEY_KEEPS = 4


def _checked_keep_s(keep_s: float) -> float:
    # Redis takes neither inf nor 0 as an expiry, and would only say so once the work ran.
    if not 0 < keep_s <= 100 * 365 * 86400:
        raise ValueError(f"keep_s must be above 0 and at most 100 years in seconds, got {keep_s!r}")
    return keep_s


class IntentOutbox(Protocol):
    """Storage protocol for Intent-shaped offline jobs."""

    def enqueue(
        self,
        action: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        room: str = "",
        peer_id: str = "",
        scopes: Sequence[str] = (),
        idempotency_key: Optional[str] = None,
        max_attempts: int = 8,
        meta: Optional[Mapping[str, Any]] = None,
    ) -> OutboxItem: ...

    def get(self, item_id: str) -> Optional[OutboxItem]: ...

    def list(
        self,
        *,
        status: Optional[OutboxStatus] = None,
        limit: int = 100,
    ) -> list[OutboxItem]: ...

    def claim(self, n: int = 10) -> Iterator[OutboxItem]: ...

    def mark_done(self, claimed: OutboxItem, *, ok: bool = True) -> bool: ...

    def mark_failed(self, claimed: OutboxItem, error: str) -> bool: ...

    def pending_count(self) -> int: ...


_FINISHED = (OutboxStatus.DONE, OutboxStatus.DEAD)

logger = logging.getLogger("ux_channel.transport.outbox")


def _warn_if_dead(item: Optional[OutboxItem]) -> None:
    if item is not None and item.status is OutboxStatus.DEAD:
        logger.warning(
            "outbox item %s (%r) is dead after %d attempts, see its last_error",
            item.id,
            item.action,
            item.attempts,
        )


class _Claims:
    """Who may run and finish an item: one rule for every store.

    A claim is a lease of ``lease_s`` from the moment it is taken. After that
    the worker counts as dead and another one may claim the item. Each claim
    has its own random ``claim``, which tells a late worker from the current one.

    ``_update`` may call ``change`` again on its own stored write: Redis can run
    a write and lose the reply. A change that finds its claim says True again.
    """

    lease_s: float

    def _unfinished_ids(self) -> Iterable[str]:
        """Ids that are not done or dead, oldest first."""
        raise NotImplementedError

    def _update(
        self, item_id: str, change: Callable[[OutboxItem], bool]
    ) -> Optional[OutboxItem]:
        """Read the item and store it if ``change`` returns True, atomically."""
        raise NotImplementedError

    def claim(self, n: int = 10) -> Iterator[OutboxItem]:
        """Up to ``n`` items, oldest first, each claimed only when the caller asks for it."""

        def take(item: OutboxItem, claim: str) -> bool:
            if item.claim == claim:
                return True
            now = time.time()
            if item.status in _FINISHED or (
                item.status is OutboxStatus.DRAINING
                and now - item.updated_at < self.lease_s
            ):
                return False
            item.updated_at = now
            if item.attempts >= item.max_attempts:  # the last worker never reported
                item.status = OutboxStatus.DEAD
                item.last_error = "claim expired, no attempts left"
            else:
                item.status = OutboxStatus.DRAINING
                item.attempts += 1
            item.claim = claim  # on a dead item too: a repeated write still logs it
            return True

        claimed = 0
        for item_id in self._unfinished_ids():
            if claimed >= int(n):
                return
            claim = uuid.uuid4().hex
            item = self._update(item_id, lambda item: take(item, claim))
            _warn_if_dead(item)
            if item is not None and item.status is OutboxStatus.DRAINING:
                claimed += 1
                yield item

    def _finish(self, claimed: OutboxItem, status: OutboxStatus, **result: Any) -> bool:
        def finish(item: OutboxItem) -> bool:
            if item.claim != claimed.claim:
                return False
            if item.status is not OutboxStatus.DRAINING:
                return item.status is status
            item.status = status
            item.updated_at = time.time()
            for name, value in result.items():
                setattr(item, name, value)
            return True

        item = self._update(claimed.id, finish)
        _warn_if_dead(item)
        return item is not None

    def mark_done(self, claimed: OutboxItem, *, ok: bool = True) -> bool:
        """False when ``claimed`` is no longer the current claim; nothing changes."""
        return self._finish(claimed, OutboxStatus.DONE, result_ok=ok, last_error=None)

    def mark_failed(self, claimed: OutboxItem, error: str) -> bool:
        """False when ``claimed`` is no longer the current claim; nothing changes."""
        spent = claimed.attempts >= claimed.max_attempts
        status = OutboxStatus.DEAD if spent else OutboxStatus.FAILED
        return self._finish(claimed, status, last_error=str(error)[:500])


class MemoryIntentOutbox(_Claims):
    """Process-local outbox (dev / single worker)."""

    def __init__(self, *, lease_s: float = 300, keep_s: float = KEEP_S) -> None:
        self.lease_s = lease_s
        self.keep_s = _checked_keep_s(keep_s)
        self._lock = threading.Lock()
        self._items: dict[str, OutboxItem] = {}
        self._idem: dict[str, tuple[str, str]] = {}  # slot -> (item id, args digest)
        # (finished at, item id) and (finished at, slot), oldest first
        self._finished: deque[tuple[float, str]] = deque()
        self._spent: deque[tuple[float, str]] = deque()

    def _drop_expired(self) -> None:
        """Call with the lock held."""
        now = time.time()
        for queue, rows, keep_s in (
            (self._finished, self._items, self.keep_s),
            (self._spent, self._idem, self.keep_s * _KEY_KEEPS),
        ):
            while queue and now - queue[0][0] >= keep_s:
                rows.pop(queue.popleft()[1], None)

    def enqueue(
        self,
        action: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        room: str = "",
        peer_id: str = "",
        scopes: Sequence[str] = (),
        idempotency_key: Optional[str] = None,
        max_attempts: int = 8,
        meta: Optional[Mapping[str, Any]] = None,
    ) -> OutboxItem:
        if idempotency_key:
            slot = _idem_slot(room, peer_id, action, idempotency_key)
            fingerprint = _args_digest(args)
        with self._lock:
            self._drop_expired()
            if idempotency_key and slot in self._idem:
                existing_id, stored = self._idem[slot]
                _refuse_other_args(idempotency_key, stored, fingerprint)
                if existing_id not in self._items:
                    _refuse_expired(idempotency_key)
                return self._items[existing_id]
            item = OutboxItem(
                id="obx_" + uuid.uuid4().hex[:16],
                action=str(action),
                args=dict(args or {}),
                room=str(room or ""),
                peer_id=str(peer_id or ""),
                scopes=tuple(str(s) for s in scopes),
                max_attempts=int(max_attempts),
                idempotency_key=idempotency_key,
                meta=dict(meta or {}),
            )
            self._items[item.id] = item
            if idempotency_key:
                self._idem[slot] = (item.id, fingerprint)
            return item

    def get(self, item_id: str) -> Optional[OutboxItem]:
        with self._lock:
            self._drop_expired()
            return self._items.get(item_id)

    def list(
        self,
        *,
        status: Optional[OutboxStatus] = None,
        limit: int = 100,
    ) -> list[OutboxItem]:
        with self._lock:
            self._drop_expired()
            rows = list(self._items.values())
        if status is not None:
            rows = [r for r in rows if r.status is status]
        rows.sort(key=lambda r: r.created_at)
        return rows[: int(limit)]

    def _unfinished_ids(self) -> Iterable[str]:
        with self._lock:
            rows = sorted(self._items.values(), key=lambda r: r.created_at)
            return [r.id for r in rows if r.status not in _FINISHED]

    def _update(
        self, item_id: str, change: Callable[[OutboxItem], bool]
    ) -> Optional[OutboxItem]:
        with self._lock:
            item = self._items.get(item_id)
            was_finished = item is not None and item.status in _FINISHED
            if item is None or not change(item):
                return None
            if item.status in _FINISHED and not was_finished:
                self._finished.append((item.updated_at, item.id))
                if item.idempotency_key:
                    slot = _idem_slot(item.room, item.peer_id, item.action, item.idempotency_key)
                    self._spent.append((item.updated_at, slot))
            # A copy: a later claim must not change what this worker holds.
            return replace(item)

    def pending_count(self) -> int:
        with self._lock:
            return sum(
                1
                for i in self._items.values()
                if i.status in (OutboxStatus.PENDING, OutboxStatus.FAILED)
            )


class RedisIntentOutbox(_Claims):
    """
    Redis-backed outbox for multi-worker drain.

    Keys: ``{prefix}item:{id}`` hash/json, ``{prefix}pending`` zset by created_at,
    ``{prefix}dead`` zset by time of death, ``{prefix}idem:{slot}`` → ``id:args digest``,
    plus ``:finished`` once the item is done or dead (slot: room + peer + action + key).
    """

    def __init__(
        self,
        redis_url: str | Any,
        *,
        prefix: str = "uidch:outbox:",
        lease_s: float = 300,
        keep_s: float = KEEP_S,
    ) -> None:
        from ux_channel.redis_extra import _client

        self.r = _client(redis_url)
        self.prefix = prefix
        self.lease_s = lease_s
        self.keep_s = _checked_keep_s(keep_s)

    def _item_key(self, item_id: str) -> str:
        return f"{self.prefix}item:{item_id}"

    def _slot_key(self, item: OutboxItem) -> str:
        slot = _idem_slot(item.room, item.peer_id, item.action, item.idempotency_key)
        return f"{self.prefix}idem:{slot}"

    def enqueue(
        self,
        action: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        room: str = "",
        peer_id: str = "",
        scopes: Sequence[str] = (),
        idempotency_key: Optional[str] = None,
        max_attempts: int = 8,
        meta: Optional[Mapping[str, Any]] = None,
    ) -> OutboxItem:
        # Made once: write runs again after a lost race and after a lost reply.
        item = OutboxItem(
            id="obx_" + uuid.uuid4().hex[:16],
            action=str(action),
            args=dict(args or {}),
            room=str(room or ""),
            peer_id=str(peer_id or ""),
            scopes=tuple(str(s) for s in scopes),
            max_attempts=int(max_attempts),
            idempotency_key=idempotency_key,
            meta=dict(meta or {}),
        )
        item_key = self._item_key(item.id)
        if idempotency_key:
            slot = self._slot_key(item)
            fingerprint = _args_digest(args)

        def write(pipe: Any) -> OutboxItem:
            if idempotency_key:
                entry = pipe.get(slot)
                if entry:
                    entry = entry.decode() if isinstance(entry, bytes) else entry
                    existing_id, stored, *finished = entry.split(":")
                    raw = pipe.get(self._item_key(existing_id))
                    if raw or finished:
                        _refuse_other_args(idempotency_key, stored, fingerprint)
                        if not raw:
                            _refuse_expired(idempotency_key)
                        return OutboxItem.from_dict(_serde.loads(raw))
            else:
                raw = pipe.get(item_key)
                if raw:  # Redis ran the first write, only its reply was lost
                    return OutboxItem.from_dict(_serde.loads(raw))
            pipe.multi()
            pipe.set(item_key, _serde.dumps(item.to_dict()))
            pipe.zadd(f"{self.prefix}pending", {item.id: item.created_at})
            if idempotency_key:
                pipe.set(slot, f"{item.id}:{fingerprint}")
            return item

        # WATCH + MULTI: a worker that loses the slot runs write again and finds the
        # winner's item; one that dies leaves neither a slot nor an item.
        return self._transaction(write, slot if idempotency_key else item_key)

    def _transaction(self, write: Callable[[Any], Any], watched: str) -> Any:
        """``Redis.transaction`` with an end: that one repeats a lost reply forever."""
        from redis.exceptions import ConnectionError as RedisConnectionError

        runs = 0

        def bounded(pipe: Any) -> Any:
            nonlocal runs
            runs += 1
            if runs > 16:  # a lost race ends after a run or two
                raise RedisConnectionError("Redis keeps breaking off at EXEC")
            return write(pipe)

        return self.r.transaction(bounded, watched, value_from_callable=True)

    def get(self, item_id: str) -> Optional[OutboxItem]:
        raw = self.r.get(self._item_key(item_id))
        if not raw:
            return None
        return OutboxItem.from_dict(_serde.loads(raw))

    def list(
        self,
        *,
        status: Optional[OutboxStatus] = None,
        limit: int = 100,
    ) -> list[OutboxItem]:
        """``DEAD`` items, or the waiting and running ones. Done items are not listed."""
        most = max(1, int(limit) * 3)
        if status is OutboxStatus.DEAD:
            kept = f"({time.time() - self.keep_s}"
            ids = self.r.zrangebyscore(f"{self.prefix}dead", kept, "+inf", start=0, num=most)
        else:
            ids = self.r.zrange(f"{self.prefix}pending", 0, most - 1)
        rows: list[OutboxItem] = []
        for i in ids:
            iid = i.decode() if isinstance(i, bytes) else str(i)
            item = self.get(iid)
            if item is None:
                continue
            if status is not None and item.status is not status:
                continue
            rows.append(item)
            if len(rows) >= int(limit):
                break
        return rows

    def _unfinished_ids(self) -> Iterable[str]:
        # shortcut: reads every waiting id, page it when queues reach ~100k items
        ids = self.r.zrange(f"{self.prefix}pending", 0, -1)
        return [i.decode() if isinstance(i, bytes) else i for i in ids]

    def _update(
        self, item_id: str, change: Callable[[OutboxItem], bool]
    ) -> Optional[OutboxItem]:
        key = self._item_key(item_id)

        def write(pipe: Any) -> Optional[OutboxItem]:
            raw = pipe.get(key)
            item = OutboxItem.from_dict(_serde.loads(raw)) if raw else None
            if item is None or not change(item):
                return None
            finished = item.status in _FINISHED
            keep_ms = max(1, int(self.keep_s * 1000)) if finished else None
            pipe.multi()
            pipe.set(key, _serde.dumps(item.to_dict()), px=keep_ms)
            if finished:
                pipe.zrem(f"{self.prefix}pending", item_id)
                if item.idempotency_key:
                    entry = f"{item_id}:{_args_digest(item.args)}:finished"
                    pipe.set(self._slot_key(item), entry, px=keep_ms * _KEY_KEEPS)
            if item.status is OutboxStatus.DEAD:
                dead = f"{self.prefix}dead"
                pipe.zadd(dead, {item_id: item.updated_at})
                pipe.zremrangebyscore(dead, "-inf", item.updated_at - self.keep_s)
                pipe.pexpire(dead, keep_ms)
            return item

        return self._transaction(write, key)

    def pending_count(self) -> int:
        return int(self.r.zcard(f"{self.prefix}pending") or 0)


def drain_outbox(
    outbox: IntentOutbox,
    dispatch: Callable[[str, Mapping[str, Any], OutboxItem], Any],
    *,
    batch: int = 20,
) -> dict[str, int]:
    """
    Call ``dispatch(action, args, item)`` for up to ``batch`` items.

    Each item is claimed right before it runs, so its lease covers one run.

    ``dispatch`` should raise on failure; return value may be a Result
    (``.ok`` checked when present).

    Delivery is at least once: ``dispatch`` may run again for the same
    ``item.id``. An item whose claim was lost meanwhile counts as neither
    done nor failed.

    An error of the outbox itself is raised. When it comes after ``dispatch``
    ran, the item stays claimed and runs again only after its lease.
    """
    stats = {"claimed": 0, "done": 0, "failed": 0}
    for item in outbox.claim(batch):
        stats["claimed"] += 1
        try:
            result = dispatch(item.action, item.args, item)
            ok = True
            if result is not None and hasattr(result, "ok"):
                ok = bool(getattr(result, "ok"))
            msg = str(getattr(result, "error", None) or "result not ok")
        except Exception as exc:
            ok, msg = False, f"{type(exc).__name__}: {exc}"
        # Outside the try: a mark_done that fails must not queue finished work again.
        if ok:
            stats["done"] += outbox.mark_done(item, ok=True)
        else:
            stats["failed"] += outbox.mark_failed(item, msg)
    return stats


def attach_outbox(channel: Any, outbox: Optional[IntentOutbox] = None) -> IntentOutbox:
    """
    Attach an outbox to ``channel`` (creates memory or Redis from config if omitted).

    Returns the outbox instance for enqueue/drain.
    """
    existing = getattr(channel, "_intent_outbox", None)
    if existing is not None and outbox is None:
        return existing  # type: ignore[return-value]
    box: IntentOutbox
    if outbox is not None:
        box = outbox
    else:
        redis_url = getattr(getattr(channel, "config", None), "redis_url", None)
        if redis_url:
            try:
                box = RedisIntentOutbox(redis_url)
            except Exception:
                box = MemoryIntentOutbox()
        else:
            box = MemoryIntentOutbox()
    channel._intent_outbox = box
    return box


def get_outbox(channel: Any) -> Optional[IntentOutbox]:
    """Return the outbox attached via ``attach_outbox``, if any."""
    return getattr(channel, "_intent_outbox", None)
