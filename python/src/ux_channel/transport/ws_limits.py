"""
WebSocket connection / message rate limits (Wave 1).

In-process by default; Redis-backed when redis_url is set.
"""

from __future__ import annotations

from typing import Any, Optional, Tuple

from ux_channel.security.ratelimit import MemoryRateLimiter


class WsRateLimiter:
    """
    Limits per key and minute, for connections and for messages.

    In process: token buckets, which forget idle keys. In Redis: fixed windows.
    """

    _wraps = "_redis"  # None: it counts in memory

    def __init__(
        self,
        *,
        max_connect_per_minute: int = 60,
        max_messages_per_minute: int = 600,
        redis_url: Optional[str] = None,
        prefix: str = "uidch:wsrl:",
    ) -> None:
        self.max_connect = max(1, int(max_connect_per_minute))
        self.max_messages = max(1, int(max_messages_per_minute))
        self.prefix = prefix
        self._redis = None
        if redis_url:
            # No silent fallback: an in-memory limiter per worker would let
            # N workers each grant the full limit.
            from ux_channel.redis_extra import _client

            self._redis = _client(redis_url)
        self._connect = MemoryRateLimiter(
            rate_per_minute=self.max_connect, burst=self.max_connect
        )
        self._msgs = MemoryRateLimiter(
            rate_per_minute=self.max_messages, burst=self.max_messages
        )

    def allow_connect(self, key: str) -> Tuple[bool, str]:
        key = key or "unknown"
        if self._redis is not None:
            return self._redis_allow(f"c:{key}", self.max_connect)
        if self._connect.allow(key):
            return True, "ok"
        return False, "ws connect rate limit"

    def allow_message(self, key: str) -> Tuple[bool, str]:
        key = key or "unknown"
        if self._redis is not None:
            return self._redis_allow(f"m:{key}", self.max_messages)
        if self._msgs.allow(key):
            return True, "ok"
        return False, "ws message rate limit"

    def _redis_allow(self, key: str, limit: int) -> Tuple[bool, str]:
        import time as _t

        window = int(_t.time() // 60)
        rkey = f"{self.prefix}{key}:{window}"
        redis = self._redis
        if redis is None:
            return True, "ok"
        # One transaction: a key never stays without an expiry.
        n, _ = redis.pipeline().incr(rkey).expire(rkey, 120).execute()
        if n > limit:
            return False, "ws rate limit"
        return True, "ok"


def ws_limiter_from_config(config: Any, *, redis_url: Optional[str] = None) -> WsRateLimiter:
    from ux_channel.host.factory import redis_prefix

    return WsRateLimiter(
        max_connect_per_minute=int(getattr(config, "ws_connect_per_minute", 60) or 60),
        max_messages_per_minute=int(getattr(config, "ws_messages_per_minute", 600) or 600),
        redis_url=redis_url,
        # Channels may share a Redis: count per mount path, across that path's workers.
        prefix=f"{redis_prefix(config)}:wsrl:{getattr(config, 'path', '')}:",
    )
