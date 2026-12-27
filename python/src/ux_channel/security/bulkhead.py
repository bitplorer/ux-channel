"""
Bulkhead / concurrency limiter — protect the channel under sudden load spikes.

WHY
---
Server-driven UI multiplies POSTs (every click is an action). A traffic spike
or client bug can pile up concurrent dispatches and exhaust workers. A bulkhead
caps concurrent action executions and rejects excess with a retryable Result.

USAGE
-----
::

    from ux_channel.security.bulkhead import install_bulkhead
    lim = install_bulkhead(reg, max_in_flight=64)

Or via Channel / factory ``max_in_flight=``.

"""

from __future__ import annotations

import threading
from typing import Any, Optional

from ux_channel.protocol.types import Intent, Result


class ConcurrencyLimiter:
    """Process-local semaphore bulkhead with stats for load testing."""

    def __init__(self, max_in_flight: int = 64):
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be >= 1")
        self.max_in_flight = max_in_flight
        self._sem = threading.BoundedSemaphore(max_in_flight)
        self._lock = threading.Lock()
        self.in_flight = 0
        self.peak_in_flight = 0
        self.accepted = 0
        self.rejected = 0
        self.completed = 0

    def refuse(self, intent: Intent) -> Optional[Result]:
        """None: the call has a slot, to be given back with ``release``. Else its answer."""
        if self.try_acquire():
            return None
        return Result.failure(
            "rate_limited",
            "channel at capacity — retry shortly",
            retryable=True,
            action=intent.action,
            request_id=intent.request_id,
        )

    def try_acquire(self) -> bool:
        if not self._sem.acquire(blocking=False):
            with self._lock:
                self.rejected += 1
            return False
        with self._lock:
            self.in_flight += 1
            self.accepted += 1
            if self.in_flight > self.peak_in_flight:
                self.peak_in_flight = self.in_flight
        return True

    def release(self) -> None:
        with self._lock:
            self.in_flight = max(0, self.in_flight - 1)
            self.completed += 1
        self._sem.release()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_in_flight": self.max_in_flight,
                "in_flight": self.in_flight,
                "peak_in_flight": self.peak_in_flight,
                "accepted": self.accepted,
                "rejected": self.rejected,
                "completed": self.completed,
            }


def install_bulkhead(registry: Any, *, max_in_flight: int = 64) -> ConcurrencyLimiter:
    """Cap the calls ``registry`` runs at once; return the limiter for stats/load tests.

    Dispatch takes the slot and gives it back in its ``finally``, so a hook that
    raises or a cancelled call cannot keep it.
    """
    registry._bulkhead = ConcurrencyLimiter(max_in_flight=max_in_flight)
    return registry._bulkhead
