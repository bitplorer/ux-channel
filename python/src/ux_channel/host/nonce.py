"""
Nonce / one-shot capability store.

Protocol, memory and StateStore implementations; Redis in ux_channel.redis_extra.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Protocol

from ux_channel.host.idempotency import MemoryIdempotencyStore


class NonceStore(Protocol):
    def use_once(self, key: str, *, ttl_s: float = 3600) -> bool:
        """Return True if key was unused and is now consumed; False if replay."""
        ...


class MemoryNonceStore:
    """
    Process-local one-shot store. Not multi-worker safe.

    Eviction only removes **expired** keys. If the store is full of live keys,
    use_once returns False (fail closed) rather than dropping active nonces
    (which would allow once-cap replay).

    Expired keys are dropped lazily: a hit on an expired key is deleted
    immediately; a bounded sweep runs only when the map is at capacity.
    """

    _SWEEP = 256

    def __init__(self, *, max_keys: int = 100_000):
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()
        self.max_keys = max_keys

    def use_once(self, key: str, *, ttl_s: float = 3600) -> bool:
        now = time.monotonic()
        with self._lock:
            exp = self._seen.get(key)
            if exp is not None:
                if exp >= now:
                    return False
                del self._seen[key]
            if len(self._seen) >= self.max_keys:
                self._sweep_expired(now)
                if len(self._seen) >= self.max_keys:
                    return False
            self._seen[key] = now + ttl_s
            return True

    def _sweep_expired(self, now: float) -> None:
        dead: list[str] = []
        for i, (k, exp) in enumerate(self._seen.items()):
            if exp < now:
                dead.append(k)
            if i >= self._SWEEP and dead:
                break
        for k in dead:
            self._seen.pop(k, None)


class StateNonceStore:
    """One-shot store over a shared StateStore (File sqlite / Redis).

    Workers that share the store see each other's keys, also after a restart.
    Like ``RedisNonceStore``, a store that fails refuses.
    """

    # "/" never appears in a session or shared key, so none can reach a record.
    PREFIX = "nonce/"

    def __init__(self, store: Any) -> None:
        self._store = store

    def use_once(self, key: str, *, ttl_s: float = 3600) -> bool:
        try:
            return self._store.set_if_absent(self.PREFIX + key, 1, ttl_s=ttl_s)
        except Exception:
            logging.getLogger("ux_channel.nonce").exception("nonce store failed")
            return False


def is_shared(store: Any) -> bool:
    """False for no store and for one that lives in this process only."""
    return store is not None and not isinstance(store, (MemoryNonceStore, MemoryIdempotencyStore))


def require_shared_stores(config: Any, nonce_store: Any, idempotency_store: Any) -> None:
    """``ValueError`` in production unless both stores are shared by all workers.

    Otherwise another worker, or this one after a restart, accepts a used
    once-Cap and runs an idempotency key again. ``allow_memory_stores`` accepts
    that for a single worker and logs it.
    """
    if getattr(config, "environment", None) != "production":
        return
    stores = {"nonce_store": nonce_store, "idempotency_store": idempotency_store}
    missing = [name for name, store in stores.items() if not is_shared(store)]
    if missing and config.allow_memory_stores:
        logging.getLogger("ux_channel.host.nonce").warning(
            "allow_memory_stores=True: this process alone keeps its %s. A second worker "
            "or a restart runs an idempotency_key again, and accepts a used once-Cap or "
            "confirmation again unless a shared ch.state records it",
            " and ".join(missing),
        )
    elif missing:
        redis = {"nonce_store": "RedisNonceStore", "idempotency_store": "RedisIdempotencyStore"}
        raise ValueError(
            "production needs durable stores that every worker shares; "
            f"missing: {', '.join(missing)}. Set REDIS_URL and start with Channel.boot or "
            "create_channel (without auto_redis=False), or pass "
            + ", ".join(f"{name}={redis[name]}(url)" for name in missing)
            + " from ux_channel.redis_extra. A state store that workers share can replace "
            "RedisNonceStore: nonce_store=StateNonceStore(state) from ux_channel.host.nonce. "
            "For a single worker only: ChannelConfig(..., allow_memory_stores=True)"
        )
