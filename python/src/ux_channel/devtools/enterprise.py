"""Enterprise helpers — multi-tenant safety nets for production apps.
WHAT THIS MODULE IS FOR
Patterns that show up in real commerce / admin products:
1. **once=True capabilities** — money moves, refunds, irreversible deletes.
   Boot wires MemoryNonceStore so once-caps work without Redis in single-worker
   dev; multi-worker must use Redis nonce store.
2. **ActionPolicy** — ``once`` / ``roles`` / ``scopes`` / ``audit`` of one action,
   from ``@ch.on(...)`` or ``ch.policies.set(...)``. The registry checks it at
   dispatch, so it holds for every Cap and every transport.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

from ux_channel.protocol.types import Result


@dataclass(frozen=True)
class ActionPolicy:
    """What a call must meet before the action runs, on every dispatch path.

    ``once``: a single-use Cap. ``roles``: any one of them. ``scopes``: all of
    them, held by the authenticated principal, never read from the Cap.
    ``audit``: record each call whose handler returned in the audit log.
    """

    once: bool = False
    roles: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()
    audit: bool = False

    def __post_init__(self) -> None:
        for name in ("roles", "scopes"):
            value = getattr(self, name)
            # tuple("admin") would be five one-letter roles.
            names = () if isinstance(value, str) else tuple(value)
            if isinstance(value, str) or not all(isinstance(n, str) and n.strip() for n in names):
                raise TypeError(f"{name} must be a sequence of non-blank strings, got {value!r}")
            object.__setattr__(self, name, names)


@dataclass
class AuditEvent:
    ts: float
    action: str
    actor: Any
    detail: dict[str, Any] = field(default_factory=dict)


class AuditLog:
    """In-process audit ring (swap for SIEM in production)."""

    def __init__(self, *, retain: int = 5000):
        self.retain = retain
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def emit(self, action: str, *, actor: Any = None, **detail: Any) -> AuditEvent:
        ev = AuditEvent(ts=time.time(), action=action, actor=actor, detail=dict(detail))
        with self._lock:
            self._events.append(ev)
            if len(self._events) > self.retain:
                self._events = self._events[-self.retain :]
        return ev

    def list(self, *, limit: int = 100, action: str | None = None) -> list[AuditEvent]:
        with self._lock:
            items = list(self._events)
        if action:
            items = [e for e in items if e.action == action]
        return items[-limit:]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


def paginate(
    items: Sequence[Any],
    *,
    page: int = 1,
    per_page: int = 20,
) -> dict[str, Any]:
    """Stable list pagination for region loaders."""
    page = max(1, int(page or 1))
    per_page = max(1, min(200, int(per_page or 20)))
    total = len(items)
    pages = max(1, (total + per_page - 1) // per_page)
    if page > pages:
        page = pages
    start = (page - 1) * per_page
    slice_ = list(items[start : start + per_page])
    return {
        "items": slice_,
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": pages,
        "has_prev": page > 1,
        "has_next": page < pages,
    }


def roles_of(principal: Any, ctx: Any = None) -> set[str]:
    """Roles from principal claims/scopes only (never ctx.scope)."""
    found: set[str] = set()
    if principal is None and ctx is not None:
        principal = getattr(ctx, "principal", None)
    if principal is None:
        return found
    if isinstance(principal, Mapping):
        r = principal.get("roles") or principal.get("role") or ()
    else:
        r = getattr(principal, "roles", None) or getattr(principal, "role", None)
        if not r and hasattr(principal, "claims"):
            r = (principal.claims or {}).get("roles") or (principal.claims or {}).get("role")
        if not r and hasattr(principal, "scopes"):
            r = principal.scopes
        r = r or ()
    if isinstance(r, str):
        found.add(r)
    else:
        found.update(map(str, r or ()))
    return found


class PolicyRegistry:
    """The policies of one ActionRegistry, checked where its actions run."""

    def __init__(self, registry: Any) -> None:
        self._registry = registry
        self._policies: dict[str, ActionPolicy] = {}

    def set(self, action: str, policy: ActionPolicy) -> None:
        """Add ``policy`` to a registered action, next to the one it was registered with."""
        if not isinstance(policy, ActionPolicy):
            raise TypeError(f"policy must be an ActionPolicy, got {type(policy).__name__}")
        if self._registry.get(action) is None:
            raise ValueError(f"no action {action!r} to put a policy on: register it first")
        self._policies[action] = policy

    def get(self, action: str) -> tuple[ActionPolicy, ...]:
        """Every policy on ``action``; a caller must meet all of them."""
        both = self._registry.action_meta(action).get("policy"), self._policies.get(action)
        return tuple(p for p in both if p is not None)

    def refusal(
        self, action: str, principal: Any, claims: Optional[Mapping[str, Any]]
    ) -> Optional[Result]:
        """Why this caller, with these verified Cap claims, may not run ``action``."""
        for policy in self.get(action):
            if policy.once and not (claims and claims.get("once")):
                return Result.failure("unauthorized", "action needs a single-use (once) capability")
            if (policy.roles or policy.scopes) and principal is None:
                return Result.failure("unauthorized", "Please sign in")
            if policy.roles and roles_of(principal).isdisjoint(policy.roles):
                return Result.failure("forbidden", "insufficient role")
            for scope in policy.scopes:
                if not principal.has_scope(scope):
                    return Result.failure("forbidden", f"missing scope: {scope}")
        return None


def attach_enterprise(channel: Any) -> None:
    """Attach audit, policy, paginate; ensure nonce store for once-caps."""
    from ux_channel.host.idempotency import MemoryIdempotencyStore
    from ux_channel.host.nonce import MemoryNonceStore

    reg = channel.registry
    if getattr(reg, "nonce_store", None) is None:
        reg.nonce_store = MemoryNonceStore()
    if getattr(reg, "idempotency_store", None) is None:
        reg.idempotency_store = MemoryIdempotencyStore()

    channel.policies = reg.policies

    def audit(action: str, *, actor: Any = None, **detail: Any) -> AuditEvent:
        return channel.audit_log.emit(action, actor=actor, **detail)

    channel.audit = audit
    channel.paginate = paginate
