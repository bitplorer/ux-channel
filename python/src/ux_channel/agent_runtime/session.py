"""
AgentSession — scoped identity + budgets for agent/MCP callers.
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ux_channel.agent_runtime.policy import AgentPolicy
from ux_channel.host.context import Principal


class CallCounter:
    """Counts per key in this process; a key starts again ``ttl_s`` after its first count."""

    _in_memory = True

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict[str, tuple[int, float]] = {}
        self._purge_at = 1000

    def count(self, key: str, ttl_s: float) -> int:
        now = time.monotonic()
        with self._lock:
            n, end = self._counts.get(key, (0, 0.0))
            if now >= end:
                n, end = 0, now + ttl_s
            if len(self._counts) >= self._purge_at:  # not for each new key: it reads all of them
                self._counts = {k: v for k, v in self._counts.items() if now < v[1]}
                self._purge_at = 1000 + 2 * len(self._counts)
            self._counts[key] = n + 1, end
            return n + 1


@dataclass
class CallBudget:
    """Where the calls of one caller are counted, and for how long."""

    count: Callable[[str, float], int] = field(default_factory=lambda: CallCounter().count)
    key: str = "calls"
    ttl_s: float = math.inf


@dataclass
class AgentSession:
    """
    One agent conversation / MCP client connection.

    Production: create per user+agent with tight policy; never share sessions
    across tenants.
    """

    agent_id: str
    policy: AgentPolicy
    session_id: str = field(default_factory=lambda: "ags_" + uuid.uuid4().hex[:16])
    principal: Optional[Principal] = None
    created_at: float = field(default_factory=time.time)
    call_count: int = 0
    budget: CallBudget = field(default_factory=CallBudget)
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.principal is None:
            scopes = self.policy.agent_scopes
            self.principal = Principal(id=f"agent:{self.agent_id}", scopes=scopes)

    def take_call(self) -> Optional[str]:
        """Count one call before it runs; the error code when it is over budget."""
        to = self.budget
        if to.count(f"{to.key}:minute", 60) > self.policy.max_calls_per_minute:
            return "agent_budget_rate"
        self.call_count = to.count(to.key, to.ttl_s)
        if self.call_count > self.policy.max_calls_per_session:
            return "agent_budget_session"
        return None
