"""Rate limiting for action endpoints — protect heavy-lifting apps under load.

Server-driven UI multiplies POST traffic (every click is an action). Without
limits, a single client or bot can exhaust workers. This module provides:

  1. In-memory token bucket (single process / dev / sticky workers)
  2. RateLimiter protocol for Redis/multi-worker backends
  3. Registry before-hook…"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from ux_channel.protocol.types import Intent, Result

logger = logging.getLogger("ux_channel.security.ratelimit")


class RateLimiter(Protocol):
    """Backend-agnostic rate limit check. Return True if allowed."""

    def allow(self, key: str, *, cost: float = 1.0) -> bool:
        ...


@dataclass
class _Bucket:
    tokens: float
    updated: float


class MemoryRateLimiter:
    """
    Per-key token bucket in process memory.

    NOT shared across Gunicorn/Uvicorn workers — use RedisRateLimiter-shaped
    backends for multi-worker production (implement RateLimiter protocol).

    Thread-safe for threaded servers; asyncio single-thread also fine.

    Holds at most ``max_keys`` keys. A new key is refused only when every key
    held was used within the time a bucket takes to refill.
    """

    def __init__(
        self,
        *,
        rate_per_minute: float = 120.0,
        burst: float = 30.0,
        max_keys: int = 50_000,
    ):
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be positive")
        self.rate_per_sec = rate_per_minute / 60.0
        self.burst = float(burst)
        self.max_keys = max_keys
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()  # least recently used first
        self._lock = threading.Lock()

    def allow(self, key: str, *, cost: float = 1.0) -> bool:
        now = time.monotonic()
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                self._drop_refilled(now)
                if len(self._buckets) >= self.max_keys:
                    return False
                b = _Bucket(tokens=self.burst, updated=now)
                self._buckets[key] = b
            self._buckets.move_to_end(key)
            b.tokens = self._refilled(b, now)
            b.updated = now
            if b.tokens >= cost:
                b.tokens -= cost
                return True
            return False

    def _refilled(self, b: _Bucket, now: float) -> float:
        elapsed = max(0.0, now - b.updated)
        return min(self.burst, b.tokens + elapsed * self.rate_per_sec)

    def _drop_refilled(self, now: float) -> None:
        """Forget up to two idle keys: a full bucket is the same as a new one.

        Two per new key, never a scan, so a flood of new keys stays cheap and
        the table still shrinks after one.
        """
        for _ in range(2):
            if not self._buckets:
                return
            oldest = next(iter(self._buckets))
            if self._refilled(self._buckets[oldest], now) < self.burst:
                return
            del self._buckets[oldest]


def rate_limit_hook(
    limiter: RateLimiter,
    *,
    key_fn: Optional[Callable[[Intent, dict[str, Any]], str]] = None,
) -> Callable[[Intent, dict[str, Any]], Optional[Result]]:
    """
    Build a registry before-hook that returns 429-style Result when limited.

    Default key is action name only — pass key_fn that includes user id / IP
    for real production (inject via args from a host wrapper).
    """

    def _key(intent: Intent, args: dict[str, Any]) -> str:
        if key_fn:
            return key_fn(intent, args)
        return f"action:{intent.action}"

    def hook(intent: Intent, args: dict[str, Any]) -> Optional[Result]:
        if limiter.allow(_key(intent, args)):
            return None
        return Result.failure(
            "rate_limited",
            "Too many requests — slow down and retry",
            retryable=True,  # type: ignore[call-arg]
        )

    # Result.failure doesn't take retryable on ErrorObject easily - fix via ops
    # Actually ErrorObject has retryable - need to fix failure() or set after
    def _retry_after_s() -> float:
        # Prefer 1 token refill interval when MemoryRateLimiter; else 5s default
        rps = getattr(limiter, "rate_per_sec", None)
        if isinstance(rps, (int, float)) and rps > 0:
            return max(1.0, round(1.0 / float(rps), 3))
        return 5.0

    def hook_fixed(intent: Intent, args: dict[str, Any]) -> Optional[Result]:
        key = _key(intent, args)
        try:
            allowed = limiter.allow(key)
        except Exception:
            # Not let through: without the shared count nothing limits the caller.
            logger.exception("rate limiter failed; refusing action=%s", intent.action)
            return Result.failure("unavailable", "rate limiter unavailable", retryable=True)
        if allowed:
            return None
        try:
            from ux_channel.security.security_events import emit_security

            emit_security(
                "rate_limited",
                action=getattr(intent, "action", "") or "",
                reason="rate limit",
                client=str(_key(intent, args)),
            )
        except Exception:
            pass
        ra = _retry_after_s()
        r = Result.failure(
            "rate_limited",
            "Too many requests — slow down and retry",
            retry_after=ra,
        )
        if r.error:
            r.error.retryable = True
        return r

    return hook_fixed


def client_ip_from_scope(scope: Any, trusted_proxy: bool = False) -> str:
    """
    Client IP of an ASGI scope, for host-layer rate limits.

    The peer address of the connection. Only with ``trusted_proxy`` do
    X-Forwarded-For (first hop) and X-Real-IP count: without a known proxy in
    front that sets them, a client can send any address it likes.
    """
    if trusted_proxy:
        headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers") or ()}
        forwarded = headers.get(b"x-forwarded-for") or headers.get(b"x-real-ip") or ""
        first = forwarded.split(",")[0].strip()
        # Some proxies add the port, which changes with every connection.
        if first.startswith("["):  # [2001:db8::1]:5555
            first = first[1:].partition("]")[0]
        elif first.count(":") == 1:  # 192.0.2.1:5555; a bare IPv6 has more
            first = first.partition(":")[0]
        if first:
            return first
    client = scope.get("client")
    return str(client[0]) if client else "unknown"
