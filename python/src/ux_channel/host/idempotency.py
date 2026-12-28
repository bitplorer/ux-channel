"""Idempotency store for safe action retries."""
from __future__ import annotations
import threading
import time
import uuid
from typing import Any, Optional, Protocol

# In-flight reservation. Not a stored Result. ``get`` hides it.
_PENDING: dict[str, Any] = {"__ux_idem_pending__": True}


class IdempotencyCapacityError(RuntimeError):
    """Raised when a new key cannot be stored without dropping a live one."""

    def __init__(self, max_keys: int, *, one_caller: bool = False) -> None:
        self.reason = (
            "too many idempotency keys for one caller" if one_caller else "idempotency store is full"
        )
        super().__init__(f"{self.reason} (max {max_keys} keys)")
        self.max_keys = max_keys


# The caller part of the key of every call without a principal or by a ``guest``.
GUESTS = "guests"


def caller_limit(key: str, max_keys: int, max_per_caller: Optional[int]) -> int:
    """How many keys the caller of ``key`` may hold.

    A tenth of the store by default. Guests cannot be told apart, so together
    they get half: they can block each other, not the signed-in callers.
    """
    if key.startswith(GUESTS + ":"):
        return max(1, max_keys // 2)
    return max_per_caller or max(1, max_keys // 10)


class IdempotencyStore(Protocol):
    """See ``MemoryIdempotencyStore`` for what each method must do.

    The registry hashes the client's key together with the caller and the
    action, so a store never sees the raw key. A key is ``caller:rest``; a store
    must not let one caller fill it, see ``caller_limit``.
    """

    def claim(
        self, key: str, *, ttl_s: float = 3600
    ) -> tuple[str, Optional[dict[str, Any]], Optional[str]]: ...
    def release(self, key: str, token: str | None = None) -> None: ...
    def set(
        self,
        key: str,
        result: dict[str, Any],
        *,
        ttl_s: float = 3600,
        token: str | None = None,
    ) -> None: ...


class MemoryIdempotencyStore:
    _in_memory = True

    def __init__(self, *, max_keys: int = 50_000, max_per_caller: Optional[int] = None):
        # (expiry, body or _PENDING, claim token or "")
        self._data: dict[str, tuple[float, dict[str, Any], str]] = {}
        self._lock = threading.Lock()
        self.max_keys = max_keys
        self.max_per_caller = max_per_caller

    def _check_room(self, key: str, held: int) -> None:
        if len(self._data) >= self.max_keys:
            raise IdempotencyCapacityError(self.max_keys)
        limit = caller_limit(key, self.max_keys, self.max_per_caller)
        if held >= limit:
            raise IdempotencyCapacityError(limit, one_caller=True)

    def _evict_expired(self, now: float, key: str) -> int:
        """Drop expired entries; return how many the caller of ``key`` still holds."""
        caller = key.partition(":")[0] + ":"
        dead, held = [], 0
        for k, item in self._data.items():
            if item[0] <= now:
                dead.append(k)
            elif k.startswith(caller):
                held += 1
        for k in dead:
            del self._data[k]
        return held

    def _live(self, key: str, now: float) -> Optional[dict[str, Any]]:
        item = self._data.get(key)
        if not item:
            return None
        exp, body = item[0], item[1]
        if exp <= now:
            self._data.pop(key, None)
            return None
        return body

    def get(self, key: str) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            body = self._live(key, now)
            if body is None or body is _PENDING:
                return None
            return body

    def claim(
        self, key: str, *, ttl_s: float = 3600
    ) -> tuple[str, Optional[dict[str, Any]], Optional[str]]:
        """Reserve ``key`` before the handler runs.

        Returns ``("hit", result, None)`` when a finished result is stored,
        ``("pending", None, None)`` when another call is in flight,
        or ``("reserved", None, token)`` when this call holds a new slot.
        The token is the only thing that may release the slot. A nested
        dispatch of the same key does not receive it.
        Raises ``IdempotencyCapacityError`` instead of dropping the save.
        """
        now = time.monotonic()
        with self._lock:
            held = self._evict_expired(now, key)
            body = self._live(key, now)
            if body is _PENDING:
                return "pending", None, None
            if body is not None:
                return "hit", body, None
            self._check_room(key, held)
            token = uuid.uuid4().hex
            self._data[key] = (now + ttl_s, _PENDING, token)
            return "reserved", None, token

    def release(self, key: str, token: str | None = None) -> None:
        """Drop this call's in-flight reservation.

        A missing or different token does not touch the slot, so a nested
        dispatch cannot release the reservation its parent still owns.
        """
        if not token:
            return
        with self._lock:
            item = self._data.get(key)
            if not item or item[1] is not _PENDING:
                return
            owner = item[2] if len(item) > 2 else ""
            if owner != token:
                return
            self._data.pop(key, None)

    def set(
        self,
        key: str,
        result: dict[str, Any],
        *,
        ttl_s: float = 3600,
        token: str | None = None,
    ) -> None:
        """Store ``result`` for ``key``.

        A pending claim is overwritten only when ``token`` is the token
        ``claim`` returned for that slot. A different token, or a direct
        ``set`` with no token, leaves the pending claim in place and raises.
        A token does not replace a finished result. ``set`` without a token
        still inserts a missing key and refreshes a finished one.
        """
        now = time.monotonic()
        with self._lock:
            held = self._evict_expired(now, key)
            item = self._data.get(key)
            if item is not None and item[1] is _PENDING:
                owner = item[2] if len(item) > 2 else ""
                if not token or owner != token:
                    raise RuntimeError("idempotency set does not own the pending claim")
                self._data[key] = (now + ttl_s, result, "")
                return
            if token:
                # Not our pending claim anymore. Do not insert or clobber.
                if item is not None:
                    return
                raise RuntimeError("idempotency set lost its pending claim")
            if item is not None:
                self._data[key] = (now + ttl_s, result, "")
                return
            self._check_room(key, held)
            self._data[key] = (now + ttl_s, result, "")
