"""Rate limits: token buckets, in this process or in Redis, and who a call counts for."""

from __future__ import annotations

import hashlib
import ipaddress
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Optional


class RateLimiter:
    """
    A token bucket per key: ``burst`` calls at once, refilled at ``rate_per_minute``.

    A backend implements ``wait``.
    """

    def __init__(self, *, rate_per_minute: float, burst: float):
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be positive")
        if burst < 1:
            raise ValueError("burst must be at least 1: no call would ever fit")
        self.rate_per_sec = rate_per_minute / 60.0
        self.burst = float(burst)

    def wait(self, key: str, *, cost: float = 1.0) -> float:
        """Take ``cost`` and return 0, or take nothing and return the seconds until it fits."""
        raise NotImplementedError

    def allow(self, key: str, *, cost: float = 1.0) -> bool:
        return self.wait(key, cost=cost) == 0


@dataclass
class _Bucket:
    tokens: float
    updated: float


class MemoryRateLimiter(RateLimiter):
    """
    Token buckets in process memory.

    Not shared between workers; ``redis_extra.RedisRateLimiter`` is.

    Thread-safe for threaded servers; asyncio single-thread also fine.

    Holds at most ``max_keys`` keys. A new key is refused only when every key
    held was used within the time a bucket takes to refill.
    """

    _in_memory = True

    def __init__(
        self,
        *,
        rate_per_minute: float,
        burst: float,
        max_keys: int = 50_000,
    ):
        super().__init__(rate_per_minute=rate_per_minute, burst=burst)
        self.max_keys = max_keys
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()  # least recently used first
        self._lock = threading.Lock()

    def wait(self, key: str, *, cost: float = 1.0) -> float:
        now = time.monotonic()
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                self._drop_refilled(now)
                if len(self._buckets) >= self.max_keys:
                    oldest = self._buckets[next(iter(self._buckets))]
                    return (self.burst - self._refilled(oldest, now)) / self.rate_per_sec
                b = _Bucket(tokens=self.burst, updated=now)
                self._buckets[key] = b
            self._buckets.move_to_end(key)
            b.tokens = self._refilled(b, now)
            b.updated = now
            if b.tokens >= cost:
                b.tokens -= cost
                return 0.0
            return (cost - b.tokens) / self.rate_per_sec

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


def action_limiter(config: Any, *, redis_url: Optional[str] = None) -> Optional[RateLimiter]:
    """The budget of one visitor for one action. None when ``rate_limit_per_minute`` is 0."""
    rate = getattr(config, "rate_limit_per_minute", 0)
    if not rate:
        return None
    if redis_url:
        from ux_channel.host.factory import redis_prefix
        from ux_channel.redis_extra import RedisRateLimiter

        # Channels may share a Redis: count per mount path, across that path's workers.
        return RedisRateLimiter(
            redis_url,
            rate_per_minute=rate,
            burst=config.rate_limit_burst,
            prefix=f"{redis_prefix(config)}:rl:{config.path}:",
        )
    return MemoryRateLimiter(rate_per_minute=rate, burst=config.rate_limit_burst)


def rate_limiter(registry: Any, name: str, *, rate_per_minute: float, burst: float) -> RateLimiter:
    """A budget of an add-on, per key: ``limiter.allow(key)`` takes one call, or says False.

    In the Redis of the Channel, where all workers share it, else in this process. ``name`` keeps it
    apart from other budgets. ``allow`` raises when Redis is down: refuse the call then.
    Make it once, at the start: without a Redis, a new one per request limits nothing.
    """
    if ":" in name:  # "a" with the key "b:x" would be "a:b" with the key "x"
        raise ValueError(f"the name of a budget has no ':' in it, not {name!r}")
    if not registry._stores_connected:
        raise RuntimeError("a budget needs the stores of its Channel: mount it first")
    if registry.redis_url:
        from ux_channel.redis_extra import RedisRateLimiter

        # Channels may share a Redis: count per mount path, as action_limiter does.
        prefix = f"{registry.redis_prefix}:limit:{getattr(registry.config, 'path', '')}:{name}:"
        return RedisRateLimiter(registry.redis_url, rate_per_minute=rate_per_minute, burst=burst, prefix=prefix)
    return MemoryRateLimiter(rate_per_minute=rate_per_minute, burst=burst)


def address_limiter(config: Any) -> Optional[MemoryRateLimiter]:
    """The budget of one address for all actions, before the body is read.

    None when ``address_limit_per_minute`` is 0. Per worker: a Redis call here
    would cost more than what it refuses.
    """
    rate = getattr(config, "address_limit_per_minute", 0)
    if not rate:
        return None
    return MemoryRateLimiter(rate_per_minute=rate, burst=config.address_limit_burst)


def visitor_key(principal: Any, address: Optional[str]) -> str:
    """Who a call counts for: the principal, else the client address.

    Never a value the client chooses, nor a ``guest`` id: with a new one per
    call it would have no limit. The id is hashed, so no store or log of a limiter holds it.
    """
    if principal is not None and not getattr(principal, "guest", False):
        return "user:" + hashlib.sha256(str(principal.id).encode("utf-8")).hexdigest()[:32]
    return f"ip:{address or 'unknown'}"


def client_ip_from_scope(scope: Any, trusted_proxy: bool = False) -> str:
    """
    Client address of an ASGI scope, for rate limits. An IPv6 one is its /64
    network: one home or server has at least that many addresses to choose from.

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
            return _network(first)
    client = scope.get("client")
    return _network(str(client[0])) if client else "unknown"


def _network(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address  # a unix socket, a test client
    if ip.version == 4:
        return address
    if ip.ipv4_mapped:  # how a dual-stack socket names an IPv4 client
        return str(ip.ipv4_mapped)
    return f"{ipaddress.IPv6Address(int(ip) >> 64 << 64)}/64"
