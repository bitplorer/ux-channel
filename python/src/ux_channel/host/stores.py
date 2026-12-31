"""
State / draft stores — ephemeral UI memory, not your database.

First principles
----------------
``ch.draft`` holds UI values, **one for every visitor** (a counter, a board).
Those of one visitor (a wizard step, a typed form) go into ``state(ch).session``.
Business truth lives in your DB; regions ``load`` it when painting.

Under concurrency use atomic APIs::

    ch.draft.change(key, lambda v: (v or 0) + 1)
    with ch.draft.edit(key) as slot: ...

Bare get+set races. See python/docs/start/COURSE.md and draft RMW notes in SECURITY_AUDIT.

Values: what comes back is equal to what went in, but a tuple comes back as a
list. A write of anything else raises ``TypeError`` (``dump_value``).

Expiry: ``set`` and ``change`` take ``ttl_s=`` and write value and expiry
together. Any write without it clears a key's expiry (as Redis ``SET`` does).
An expired key reads as missing and is deleted by a sweep, so per-visitor
session values (``ssr_state``) cannot pile up for visitors who never come back.
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, runtime_checkable

Mutator = Callable[[Any], Any]
# Seconds until the key ends, or a function of the new value; None = never.
TtlFor = float | Callable[[Any], float] | None

# Sweep expired keys once this many expiring writes have run (or half the
# expiring keys, when that is more): amortized O(1) per write.
_SWEEP_EVERY = 256


# Used Caps, used nonces and revoked tickets: a reset of the app's state keeps every
# key under it. "/" never appears in a session or shared key, so none can reach one.
SECURITY_PREFIX = "sec/"

_SCALARS = frozenset({str, int, float, bool, type(None)})


def dump_value(key: str, value: Any) -> str:
    """``value`` as the JSON text that a store keeps, ``json.loads`` reads it.

    ``TypeError`` if what comes back would not be equal to ``value``. A tuple is
    the exception: it comes back as a list.
    """
    try:
        text = json.dumps(value, allow_nan=False, separators=(",", ":"))
        todo = [value]
        for v in todo:  # grows while it runs; json.dumps has refused a value that holds itself
            if isinstance(v, dict):
                "".join(v)  # raises for a key that is not text; json.dumps writes 1 as "1"
                v = v.values()
            elif not isinstance(v, (list, tuple)):
                continue
            if not _SCALARS.issuperset(map(type, v)):
                todo += [x for x in v if type(x) not in _SCALARS]
        return text
    except (TypeError, ValueError, RecursionError) as exc:
        slot = key.rpartition("/")[2]  # what is before it names the visitor, and this gets logged
        # from None: json's notes on its error hold dict keys, which can name a visitor too.
        raise TypeError(
            f"state {slot!r} cannot keep this value: {exc}. Store text, numbers, True, False, "
            "None, lists, and dicts whose keys are text"
        ) from None


class StateConflict(RuntimeError):
    """CAS commit failed — another writer changed the key during ``edit``."""


@runtime_checkable
class StateStore(Protocol):
    """Minimal durable-enough state port for channel regions / drafts.

    What ``get`` gives back is equal to what was written, but a tuple comes back as
    a list. A write that cannot keep this raises and writes nothing. A store of your
    own keeps the rule with ``dump_value``.
    """

    def get(self, key: str, default: Any = None) -> Any: ...

    def set(self, key: str, value: Any, *, ttl_s: float | None = None) -> None: ...

    def delete(self, key: str) -> None: ...

    def change(self, key: str, mutator: Mutator, *, default: Any = None, ttl_s: TtlFor = None) -> Any:
        """Atomic transform under the store lock: ``new = mutator(current_or_default)``.

        ``ttl_s`` is written with the value; it may be a function of ``new``.
        """
        ...

    def merge(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        """Atomic dict merge; return new mapping."""
        ...

    def edit(self, key: str, *, default: Any = None) -> "EditSlot":
        """Context manager: mutate ``slot.value``, CAS-commit on exit."""
        ...

    # --- aliases (stable) -------------------------------------------------
    def update(self, key: str, mutator: Mutator, *, default: Any = None) -> Any:
        """Alias of ``change``."""
        ...

    def patch(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        """Alias of ``merge``."""
        ...

    def incr(self, key: str, delta: float = 1, *, default: float = 0) -> float:
        """Sugar: ``change(key, lambda n: n + delta)`` for numeric counters."""
        ...


@dataclass
class EditSlot:
    """
    Mutable view from ``edit(key)``.

    Sync::

        with store.edit("n", default=0) as slot:
            slot.value += 1

    Async (same CAS commit; works under asyncio handlers)::

        async with store.edit("n", default=0) as slot:
            slot.value += 1

    On successful exit, ``slot.value`` is CAS-written. If another writer
    changed the key since enter, raises ``StateConflict`` (retry the block).
    """

    key: str
    value: Any
    _store: Any = field(repr=False)
    _version: int = field(repr=False)
    _default: Any = field(repr=False, default=None)
    _committed: bool = field(default=False, repr=False)

    def __enter__(self) -> "EditSlot":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            return None  # discard on error
        self._commit()
        return None

    async def __aenter__(self) -> "EditSlot":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            return None
        # Prefer async CAS when the store provides it (Redis); else sync.
        commit = getattr(self._store, "_acas_set", None)
        if commit is not None:
            await commit(self.key, self._version, self.value)
        else:
            self._commit()
        self._committed = True
        return None

    def _commit(self) -> None:
        self._store._cas_set(self.key, self._version, self.value)
        self._committed = True


class MemoryStateStore:
    """
    Process-local state (dev / single worker).

    Not shared across workers — use RedisStateStore or your DB in multi-worker prod.
    """

    _in_memory = True

    def __init__(self) -> None:
        self._data: dict[str, str] = {}  # JSON text
        self._ver: dict[str, int] = {}
        # One sequence for the store, never reset: a key deleted and set again
        # gets a version no ``edit`` slot has seen (no ABA).
        self._seq = 0
        self._lock = threading.RLock()
        self._exp: dict[str, float] = {}  # key -> monotonic deadline
        self._expires = 0

    def _live(self, key: str) -> bool:
        """Is *key* stored and unexpired? Drops it when expired. Call under the lock."""
        deadline = self._exp.get(key)
        if deadline is not None and deadline <= time.monotonic():
            self._drop(key)
            return False
        return key in self._data

    def _drop(self, key: str) -> None:
        """Forget *key* entirely (value, version, expiry). Call under the lock.

        Safe for ``edit``: versions come from the store-wide sequence, so a
        later write never reuses a version a stale slot holds.
        """
        self._data.pop(key, None)
        self._ver.pop(key, None)
        self._exp.pop(key, None)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            if not self._live(key):
                return copy.deepcopy(default)
            return json.loads(self._data[key])

    def set(self, key: str, value: Any, *, ttl_s: float | None = None) -> None:
        payload = dump_value(key, value)
        with self._lock:
            self._put(key, payload, ttl_s)

    def _put(self, key: str, payload: str, ttl_s: float | None = None) -> None:
        """Every write lands here: value, new version and expiry. Call under the lock."""
        now = time.monotonic()
        deadline = None if ttl_s is None else now + float(ttl_s)
        self._data[key] = payload
        self._seq += 1
        self._ver[key] = self._seq
        if deadline is None:
            self._exp.pop(key, None)
            return
        self._exp[key] = deadline
        self._expires += 1
        if self._expires >= max(_SWEEP_EVERY, len(self._exp) // 2):
            self._expires = 0
            for k in [k for k, d in self._exp.items() if d <= now]:
                self._drop(k)

    def delete(self, key: str) -> None:
        with self._lock:
            self._drop(key)

    def _snapshot(self, key: str, default: Any) -> tuple[Any, int]:
        with self._lock:
            if self._live(key):
                return json.loads(self._data[key]), self._ver.get(key, 0)
            return copy.deepcopy(default), self._ver.get(key, 0)

    def _cas_set(self, key: str, expected_ver: int, value: Any) -> None:
        payload = dump_value(key, value)
        with self._lock:
            cur = self._ver.get(key, 0)
            if cur != expected_ver:
                raise StateConflict(
                    f"state key {key!r} changed during edit "
                    f"(expected ver={expected_ver}, now={cur}); retry the with-block"
                )
            self._put(key, payload)

    def edit(self, key: str, *, default: Any = None) -> EditSlot:
        """
        Feels like get/set, but commits atomically::

            with ch.draft.edit("n", default=0) as slot:
                slot.value += 1

            async with ch.draft.edit("n", default=0) as slot:
                slot.value += 1

            with ch.draft.edit("board", default={}) as slot:
                slot.value["title"] = title

        Lock is **not** held during the block (safe for short pure logic).
        On concurrent writers, raises ``StateConflict`` — retry the block.
        """
        value, ver = self._snapshot(key, default)
        return EditSlot(key=key, value=value, _store=self, _version=ver, _default=default)

    def edit_retry(
        self,
        key: str,
        fn: Mutator,
        *,
        default: Any = None,
        retries: int = 32,
    ) -> Any:
        """
        Apply ``fn(current) -> new`` with CAS retries.

        Prefer ``change`` (holds lock) for pure transforms, or this when you
        want edit-style CAS with automatic retry under contention.
        """
        last: Exception | None = None
        for _ in range(max(1, int(retries))):
            try:
                with self.edit(key, default=default) as slot:
                    slot.value = fn(slot.value)
                return json.loads(dump_value(key, slot.value))
            except StateConflict as exc:
                last = exc
                continue
        raise StateConflict(
            f"edit_retry exhausted for {key!r} after {retries} attempts"
        ) from last

    def change(self, key: str, mutator: Mutator, *, default: Any = None, ttl_s: TtlFor = None) -> Any:
        """Hold lock for entire ``mutator(current)`` → store (best for pure transforms)."""
        with self._lock:
            if self._live(key):
                current = json.loads(self._data[key])
            else:
                current = copy.deepcopy(default)
            new = mutator(current)
            payload = dump_value(key, new)
            self._put(key, payload, ttl_s(new) if callable(ttl_s) else ttl_s)
        return json.loads(payload)

    def merge(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        def _mut(base: Any) -> Any:
            if base is None:
                base = {}
            if not isinstance(base, dict):
                raise TypeError(f"StateStore.merge expects dict at {key!r}")
            return {**base, **dict(updates)}

        return self.change(key, _mut, default=default if default is not None else {})

    def update(self, key: str, mutator: Mutator, *, default: Any = None) -> Any:
        return self.change(key, mutator, default=default)

    def patch(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        return self.merge(key, updates, default=default)

    def incr(self, key: str, delta: float = 1, *, default: float = 0) -> float:
        """Optional sugar for counters — equivalent to change(+delta)."""

        def _mut(cur: Any) -> Any:
            base = default if cur is None else cur
            try:
                if isinstance(base, int) and isinstance(delta, int) and not isinstance(delta, bool):
                    return int(base) + int(delta)
                return float(base) + float(delta)
            except (TypeError, ValueError) as exc:
                raise TypeError(
                    f"StateStore.incr expects numeric at {key!r}, got {type(base).__name__}"
                ) from exc

        return self.change(key, _mut, default=default)  # type: ignore[return-value]

    def clear(self) -> None:
        """Delete the app's state. The security records (`SECURITY_PREFIX`) stay."""
        with self._lock:
            for key in [k for k in self._data if not k.startswith(SECURITY_PREFIX)]:
                self._drop(key)

    def keys(self) -> list[str]:
        with self._lock:
            return [k for k in list(self._data) if self._live(k)]


class FileStateStore:
    """Sqlite StateStore for multi-process serve-dev (no Redis).

    JSON values, not pickle. Compose serve-dev prepares the path and exports
    ``UXCOMPOSE_STATE_STORE``. ``Channel.boot`` opens this store when
    that env is set and no Redis store is attached. The order is ``state=`` >
    Redis (``redis_url=`` > ``config.redis_url`` > env
    ``REDIS_URL``) > File > Memory; see python/docs/state/STATE.md.
    Reuses ``EditSlot`` /
    ``StateConflict`` from this module.

    ``change`` uses ``BEGIN IMMEDIATE`` so two processes cannot lose
    increments. CAS (``edit``) checks and writes in one such transaction.
    Versions come from the ``kv_seq`` row, shared by every key.

    A power cut (not a crash of the process) can undo the last writes, except the
    records of used Caps and nonces and of revoked tickets.

    The file is closed while the process forks, and opened again by the next call. A
    forked copy of a connection holds no file lock, so whoever closes the file next
    deletes the log that the copy still writes to. A new connection in the child does
    not help: SQLite's list of the locks this process holds is copied too.

    ``":memory:"`` has no file and stays open: a forked child gets a copy of the
    values, and from then on each process has its own.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # A later chdir must not lead to another file.
        self._file = ":memory:" if str(self.path) == ":memory:" else str(self.path.absolute())
        self._lock = threading.RLock()
        self._reopen = False  # closed for a fork, the next use opens it
        self._open()
        if hasattr(os, "register_at_fork"):
            ref = weakref.ref(self)  # the hooks stay for ever, the store must not
            os.register_at_fork(
                before=lambda: (store := ref()) and store._before_fork(),
                after_in_parent=lambda: (store := ref()) and store._after_fork(),
                after_in_child=lambda: (store := ref()) and store._after_fork(child=True),
            )

    def _before_fork(self) -> None:
        self._lock.acquire()  # waits for a write of another thread
        if self._reopen or self._conn is None or self._file == ":memory:":
            return
        # A fork inside a ``change`` of this very thread cannot close its transaction.
        if not self._conn.in_transaction:
            self._conn.execute("PRAGMA busy_timeout=0")  # a fork must not wait for other processes
            self.close()
            self._reopen = True

    def _after_fork(self, *, child: bool = False) -> None:
        if child:
            self._lock = threading.RLock()  # the copy may have waiters that do not exist here
        else:
            self._lock.release()

    @property
    def _conn(self) -> Any:
        """The connection, None after ``close``. Use it with the lock held."""
        if self._reopen:
            self._reopen = False
            try:
                self._open()
            except BaseException:
                self._reopen = True  # the next call tries again
                raise
        return self._connection

    @_conn.setter
    def _conn(self, conn: Any) -> None:
        self._connection = conn

    def _open(self) -> None:
        self._conn = sqlite3.connect(
            self._file,
            timeout=8.0,
            check_same_thread=False,
            isolation_level=None,
        )
        # A failed open must not hold the file (Windows keeps it locked).
        try:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError as exc:
                # Another process is switching this new file to WAL. SQLite skips
                # the busy handler for our read-to-write upgrade, so wait for its
                # write lock (timeout= applies here) and the file is WAL already.
                if exc.sqlite_errorcode & 0xFF != sqlite3.SQLITE_BUSY:
                    raise
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute("ROLLBACK")
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=8000")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS kv ("
                " k TEXT PRIMARY KEY NOT NULL,"
                " v TEXT NOT NULL,"
                " ver INTEGER NOT NULL"
                ")"
            )
            # Wall-clock expiry (NULL = never), shared by every process. Older
            # files gain the column on open. Check and ALTER under one write lock:
            # two processes opening an old file at once must not both ALTER.
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cols = {r[1] for r in self._conn.execute("PRAGMA table_info(kv)")}
                if "exp" not in cols:
                    self._conn.execute("ALTER TABLE kv ADD COLUMN exp REAL")
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("CREATE INDEX IF NOT EXISTS kv_exp ON kv(exp)")
            self._expires = 0
            # The never-reset version sequence (see MemoryStateStore), seeded
            # above any version an older file already holds.
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS kv_seq ("
                " id INTEGER PRIMARY KEY CHECK (id = 1),"
                " n INTEGER NOT NULL"
                ")"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO kv_seq(id, n)"
                " SELECT 1, COALESCE(MAX(ver), 0) FROM kv"
            )
            # Reseed on every open: a sequence row rolled back behind kv (restored
            # file, older writer) must not hand out a version a stale slot holds.
            self._conn.execute(
                "UPDATE kv_seq SET n = MAX(n, (SELECT COALESCE(MAX(ver), 0) FROM kv))"
            )
        except BaseException:
            self._conn.close()
            raise

    @contextmanager
    def _tx(self, key: str) -> Iterator[None]:
        """One write transaction for ``key``; ``BEGIN IMMEDIATE`` serializes processes.

        A wait for the disk under the write lock keeps other processes from ever
        getting it, so only a security record waits: a power cut must not undo it.
        """
        with self._lock:
            if self._conn.in_transaction:
                raise RuntimeError(f"no write of {key!r} inside change(): do it before or after")
            # A setting of the connection, fixed inside a transaction: so set before each one.
            level = "FULL" if key.startswith(SECURITY_PREFIX) else "NORMAL"
            self._conn.execute(f"PRAGMA synchronous={level}")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                # Inside the try: a failed COMMIT (disk full, busy) must roll
                # back too, or every later BEGIN fails on this connection.
                self._conn.execute("COMMIT")
            except BaseException:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise

    def _put(self, key: str, payload: str, ttl_s: float | None = None) -> None:
        """Write ``payload`` and its expiry at the next version. Call inside ``_tx``."""
        now = time.time()
        exp = None if ttl_s is None else now + float(ttl_s)
        # No RETURNING: it needs SQLite 3.35+, and Python may link an older one.
        self._conn.execute("UPDATE kv_seq SET n = n + 1")
        ver = self._conn.execute("SELECT n FROM kv_seq").fetchone()[0]
        self._conn.execute(
            "INSERT INTO kv(k, v, ver, exp) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v, ver = excluded.ver, exp = excluded.exp",
            (key, payload, ver, exp),
        )
        if exp is None:
            return
        self._expires += 1
        if self._expires >= _SWEEP_EVERY:
            self._expires = 0
            self._conn.execute("DELETE FROM kv WHERE exp IS NOT NULL AND exp <= ?", (now,))

    def set_if_absent(self, key: str, value: Any, *, ttl_s: float) -> bool:
        """Write *key* expiring in ``ttl_s`` only if it is missing or expired.

        One write transaction, so of two processes racing exactly one gets
        True. Once-Cap use is recorded this way.
        """
        payload = dump_value(key, value)
        with self._tx(key):
            row = self._conn.execute(
                "SELECT 1 FROM kv WHERE k = ? AND (exp IS NULL OR exp > ?)",
                (key, time.time()),
            ).fetchone()
            if row is not None:
                return False
            self._put(key, payload, ttl_s)
        return True

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT v FROM kv WHERE k = ? AND (exp IS NULL OR exp > ?)",
                (key, time.time()),
            ).fetchone()
        if row is None:
            return copy.deepcopy(default)
        return json.loads(row[0])

    def set(self, key: str, value: Any, *, ttl_s: float | None = None) -> None:
        payload = dump_value(key, value)
        with self._tx(key):
            self._put(key, payload, ttl_s)

    def delete(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM kv WHERE k = ?", (key,))

    def _snapshot(self, key: str, default: Any) -> tuple[Any, int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT v, ver, exp FROM kv WHERE k = ?", (key,)
            ).fetchone()
        if row is None:
            return copy.deepcopy(default), 0
        if row[2] is not None and row[2] <= time.time():
            # Expired: reads as missing, but keep its version so CAS still holds.
            return copy.deepcopy(default), int(row[1])
        return json.loads(row[0]), int(row[1])

    def _cas_set(self, key: str, expected_ver: int, value: Any) -> None:
        payload = dump_value(key, value)
        with self._tx(key):
            row = self._conn.execute(
                "SELECT ver FROM kv WHERE k = ?", (key,)
            ).fetchone()
            now = int(row[0]) if row else 0
            if now != expected_ver:
                raise StateConflict(
                    f"state key {key!r} changed during edit "
                    f"(expected ver={expected_ver}, now={now}); retry the with-block"
                )
            self._put(key, payload)

    def edit(self, key: str, *, default: Any = None) -> EditSlot:
        value, ver = self._snapshot(key, default)
        return EditSlot(
            key=key, value=value, _store=self, _version=ver, _default=default
        )

    def edit_retry(
        self,
        key: str,
        fn: Mutator,
        *,
        default: Any = None,
        retries: int = 32,
    ) -> Any:
        last: Exception | None = None
        for _ in range(max(1, int(retries))):
            try:
                with self.edit(key, default=default) as slot:
                    slot.value = fn(slot.value)
                return json.loads(dump_value(key, slot.value))
            except StateConflict as exc:
                last = exc
                continue
        raise StateConflict(
            f"edit_retry exhausted for {key!r} after {retries} attempts"
        ) from last

    def change(self, key: str, mutator: Mutator, *, default: Any = None, ttl_s: TtlFor = None) -> Any:
        """Hold a sqlite write lock for ``mutator(current)`` → store.

        ``BEGIN IMMEDIATE`` serializes writers across processes (serve-dev
        ui + channel). Thread ``RLock`` serializes in-process. Redis uses
        WATCH/MULTI for the same job.
        """
        with self._tx(key):
            row = self._conn.execute(
                "SELECT v FROM kv WHERE k = ? AND (exp IS NULL OR exp > ?)",
                (key, time.time()),
            ).fetchone()
            if row is None:
                current = copy.deepcopy(default)
            else:
                current = json.loads(row[0])
            new = mutator(current)
            payload = dump_value(key, new)
            self._put(key, payload, ttl_s(new) if callable(ttl_s) else ttl_s)
        return json.loads(payload)

    def merge(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        def _mut(base: Any) -> Any:
            if base is None:
                base = {}
            if not isinstance(base, dict):
                raise TypeError(f"StateStore.merge expects dict at {key!r}")
            return {**base, **dict(updates)}

        return self.change(key, _mut, default=default if default is not None else {})

    def update(self, key: str, mutator: Mutator, *, default: Any = None) -> Any:
        return self.change(key, mutator, default=default)

    def patch(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        return self.merge(key, updates, default=default)

    def incr(self, key: str, delta: float = 1, *, default: float = 0) -> float:
        def _mut(cur: Any) -> Any:
            base = default if cur is None else cur
            try:
                if (
                    isinstance(base, int)
                    and isinstance(delta, int)
                    and not isinstance(delta, bool)
                ):
                    return int(base) + int(delta)
                return float(base) + float(delta)
            except (TypeError, ValueError) as exc:
                raise TypeError(
                    f"StateStore.incr expects numeric at {key!r}, got {type(base).__name__}"
                ) from exc

        return self.change(key, _mut, default=default)  # type: ignore[return-value]

    def clear(self) -> None:
        """Delete the app's state. The security records (`SECURITY_PREFIX`) stay."""
        with self._lock:
            self._conn.execute("DELETE FROM kv WHERE k NOT GLOB ?", (SECURITY_PREFIX + "*",))

    def keys(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT k FROM kv WHERE exp IS NULL OR exp > ?", (time.time(),)
            ).fetchall()
        return [str(r[0]) for r in rows]

    def close(self) -> None:
        """Release the sqlite connection. Safe to call more than once."""
        with self._lock:
            if self._reopen:  # closed already, for a fork
                self._reopen, self._conn = False, None
            conn = self._conn
            if conn is None:
                return
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass
            self._conn = None


class NullStateStore:
    """Explicit no-op store (tests that must not persist)."""

    def get(self, key: str, default: Any = None) -> Any:
        return copy.deepcopy(default)

    def set(self, key: str, value: Any, *, ttl_s: float | None = None) -> None:
        return None

    def delete(self, key: str) -> None:
        return None

    def change(self, key: str, mutator: Mutator, *, default: Any = None, ttl_s: TtlFor = None) -> Any:
        return mutator(copy.deepcopy(default))

    def merge(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        base = copy.deepcopy(default) if default is not None else {}
        if not isinstance(base, dict):
            base = {}
        return {**base, **dict(updates)}

    def edit(self, key: str, *, default: Any = None) -> EditSlot:
        # commits into nowhere — still yields a slot for API parity
        class _Null:
            def _cas_set(self, k, ver, value):
                return None

        return EditSlot(key=key, value=copy.deepcopy(default), _store=_Null(), _version=0)

    def update(self, key: str, mutator: Mutator, *, default: Any = None) -> Any:
        return self.change(key, mutator, default=default)

    def patch(self, key: str, updates: Mapping[str, Any], *, default: Any = None) -> Any:
        return self.merge(key, updates, default=default)

    def incr(self, key: str, delta: float = 1, *, default: float = 0) -> float:
        return self.change(key, lambda n: (n if n is not None else default) + delta, default=default)  # type: ignore[return-value, operator]
