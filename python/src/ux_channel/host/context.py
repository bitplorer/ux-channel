"""
ActionContext — request-scoped context for handlers.

Injected optionally when action signature accepts ``ctx: ActionContext``.
Carries principal, deadlines, request_id, tracer correlation, and what the
Cap Host verified (``ctx.verified``).
"""

from __future__ import annotations

import copy
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional


@dataclass
class Principal:
    """Authenticated subject. ``sub`` is an alias of ``id`` (JWT-style).

    ``guest``: an id the app gave to a visitor who is not signed in. Anyone can
    get many of them, so all guests share one part of the idempotency store.
    """

    id: str
    scopes: tuple[str, ...] = ()
    claims: dict[str, Any] = field(default_factory=dict)
    guest: bool = False

    def __post_init__(self) -> None:
        # A bare string would make has_scope a substring test.
        if isinstance(self.scopes, str):
            self.scopes = (self.scopes,)

    @classmethod
    def of(
        cls,
        id: str | None = None,
        *,
        sub: str | None = None,
        roles: Any = None,
        scopes: tuple[str, ...] = (),
        claims: dict[str, Any] | None = None,
    ) -> "Principal":
        pid = id if id is not None else sub
        if pid is None:
            raise TypeError("Principal.of requires id= or sub=")
        cl = dict(claims or {})
        sc = [scopes] if isinstance(scopes, str) else list(scopes or ())
        if roles is not None:
            role_list = list(roles) if not isinstance(roles, str) else [roles]
            cl.setdefault("roles", role_list)
            sc.extend(role_list)
        return cls(id=str(pid), scopes=tuple(dict.fromkeys(sc)), claims=cl)

    @property
    def sub(self) -> str:
        return self.id

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes or "*" in self.scopes

    def has_role(self, role: str) -> bool:
        roles = self.claims.get("roles") or []
        if isinstance(roles, str):
            roles = [roles]
        return role in roles or role in self.scopes


# Context keys that name the caller. They are filled from the principal only:
# an Intent arg with one of these names is client data, never identity.
IDENTITY_KEYS = ("user_id", "subject", "sub")


def cap_subject(claims: Mapping[str, Any]) -> Optional[str]:
    """Cap subject from verify output: cek-runtime Host ``subject``, classic ``sub``."""
    subject = claims.get("subject", claims.get("sub"))
    return None if subject is None else str(subject)


def freeze(value: Any) -> Any:
    """A deeply read-only copy: mappings become ``MappingProxyType``, lists tuples, sets frozensets."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(v) for v in value)
    return copy.deepcopy(value)


@dataclass(frozen=True)
class VerifiedContext:
    """What the Cap Host verified for this Intent. Deeply read-only.

    Built only from the claims ``verify`` returned (cek-runtime Host, or
    classic ``CapService``), never from Intent args. ``subject`` is the
    subject the Cap is bound to (SPEC/capability.md rule 5), ``None`` when
    the Cap names none. ``claims`` is frozen recursively: mappings are
    ``MappingProxyType``, lists are tuples, sets are frozensets.
    """

    action: str
    subject: Optional[str]
    claims: Mapping[str, Any]

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any]) -> "VerifiedContext":
        frozen = freeze(claims)
        return cls(
            action=str(frozen["action"]),
            subject=cap_subject(frozen),
            claims=frozen,
        )


# The Cap, and the ClientOps of the dispatch that verified it.
_verified: ContextVar[Optional[tuple["ClientOps", Optional[VerifiedContext]]]] = ContextVar(
    "ux_channel_verified", default=None
)


class ClientOps(list):
    """``st.client`` ops queued by one dispatch; closed once its Result is built."""

    closed = False
    parent: Optional["ClientOps"] = None  # of the dispatch around this one

    def close(self) -> None:
        self.closed = True
        self.parent = None  # nothing looks past an ended dispatch
        self.clear()


# The registry binds a fresh ClientOps per dispatch, before its hooks, and appends what is left to
# that dispatch's Result, so one visitor's ops never reach another visitor's
# Result. Unbound (None) outside a dispatch: ops queued there are dropped.
_client_ops: ContextVar[Optional[ClientOps]] = ContextVar(
    "ux_channel_client_ops", default=None
)


# Who a call is for, as ``(dispatch, value)``. Read it with ``_identity`` only.
_principal_override: ContextVar[Any] = ContextVar("uid_principal", default=None)
_request_var: ContextVar[Any] = ContextVar("ux_channel_request", default=None)
# ``reading_as``: a list with its subject, emptied when the block ends.
_reader: ContextVar[Any] = ContextVar("ux_channel_ssr_state_reader", default=None)


def _bind_identity(var: ContextVar[Any], value: Any) -> Token[Any]:
    """Set ``var`` for the dispatch that is running; in a late task, for that task."""
    ops = _client_ops.get()
    return var.set((ops if ops is None or ops.closed else ops.parent, value))


def _identity(var: ContextVar[Any]) -> Any:
    """The value of ``var``, or ``None`` once a dispatch between its binding and here has ended.

    A task that an action started copied the value. The check is here, at the
    read, so no restore of an older value can bring an ended one back.
    """
    bound_in, value = var.get() or (None, None)
    ops = _client_ops.get()
    while ops is not bound_in:
        if ops is None or ops.closed:
            return None
        ops = ops.parent
    return value


def current_verified() -> Optional[VerifiedContext]:
    """The verified Cap of the action running now, or ``None``.

    ``None`` outside a dispatch (a page paint, a push render) and for an
    Intent that carried no Cap. The registry binds it around the handler and
    the Result encode, so a region repainted for the action sees it too. A task
    the action started has a copy of the context; it sees ``None`` once that
    dispatch has ended, and so does another dispatch it makes.
    """
    held = _verified.get()
    if held is None or held[0].closed or held[0] is not _client_ops.get():
        return None
    return held[1]


@dataclass
class ActionContext:
    """
    Per-invocation context available to action handlers.

    Usage::

        @reg.action(\"Orders.place\")
        async def place(ctx: ActionContext, item_id: str):
            if not ctx.principal or not ctx.principal.has_scope(\"orders:write\"):
                raise ActionError(\"forbidden\", \"no scope\")
            ...

    ``principal`` is the authenticated principal (``dispatch(principal=)`` or
    ``auth_resolver``) or ``None``; ``subject`` and ``user_id`` are its id.
    None of them, nor ``meta`` or ``key()``, ever see Intent args: those are
    the handler's own parameters. ``verified`` is the verified Cap, or
    ``None`` when the Intent carried no Cap.
    """

    request_id: str
    action: str
    principal: Optional[Principal] = None
    trace_id: Optional[str] = None
    deadline_monotonic: Optional[float] = None
    idempotency_key: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)
    # Host may stash raw request (framework-specific)
    request: Any = None
    verified: Optional[VerifiedContext] = None

    def remaining_s(self) -> Optional[float]:
        if self.deadline_monotonic is None:
            return None
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def check_deadline(self) -> None:
        rem = self.remaining_s()
        if rem is not None and rem <= 0:
            raise TimeoutError("action deadline exceeded")

    @property
    def user_id(self) -> Optional[str]:
        """Subject id when principal is set (enterprise handlers use ctx.user_id)."""
        if self.principal is not None:
            return str(getattr(self.principal, "id", None) or getattr(self.principal, "sub", "") or "") or None
        return None

    @property
    def subject(self) -> Optional[str]:
        return self.user_id

    def key(self, name: str, default: Any = None) -> Any:
        """Read from meta/request scope if hosts stash keys; else default.

        Region loaders use ``ctx.key("tenant_id", "t1")``. Prefer principal claims,
        then meta, then default.
        """
        if self.principal is not None:
            claims = getattr(self.principal, "claims", None) or {}
            if name in claims:
                return claims[name]
        meta = self.meta or {}
        if name in meta:
            return meta[name]
        # common aliases
        if name == "user_id":
            return self.user_id if self.user_id is not None else default
        return default


AuthResolver = Callable[[Any], Optional[Principal]]
