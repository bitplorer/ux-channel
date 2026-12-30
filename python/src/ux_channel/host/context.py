"""
ActionContext — request-scoped context for handlers.

Injected optionally when action signature accepts ``ctx: ActionContext``.
Carries principal, deadlines, request_id, tracer correlation, and what the
Cap Host verified (``ctx.verified``).
"""

from __future__ import annotations

import copy
import functools
import inspect
import time
from annotationlib import Format, ForwardRef
from contextvars import ContextVar, Token
from dataclasses import InitVar, dataclass, field, fields, is_dataclass
from types import MappingProxyType, get_original_bases
from typing import Annotated, Any, Callable, Literal, Mapping, Optional, Union, get_args, get_origin, get_type_hints

from ux_channel.host.uploads import is_file


@dataclass
class Principal:
    """Authenticated subject. ``sub`` is an alias of ``id`` (JWT-style).

    ``guest``: an id the app gave to a visitor who is not signed in. Anyone can
    get many of them, so the rate limit counts a guest by address, and all guests
    share one part of the idempotency store.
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


def action_signature(fn: Any) -> inspect.Signature:
    """The signature of a handler, with every string annotation resolved to its type.

    Raises ``TypeError`` for one that names nothing: it could be a parameter that
    only the server may fill. ``ctx`` and ``principal`` are that by name.
    """
    inner = inspect.unwrap(fn)
    while isinstance(inner, functools.partial):
        inner = inspect.unwrap(inner.func)
    module = getattr(inner, "__globals__", None)
    if module is None:
        module = getattr(getattr(type(inner), "__call__", None), "__globals__", {})
    sig = inspect.signature(fn, annotation_format=Format.FORWARDREF)
    params = []
    for name, param in sig.parameters.items():
        # A plain type, ``Parameter.empty`` too, is resolved already.
        if name not in ("ctx", "principal") and not isinstance(param.annotation, type):

            def holder() -> None: ...

            holder.__annotations__ = {name: param.annotation}
            try:
                param = param.replace(annotation=get_type_hints(holder, module)[name])
            except Exception as exc:
                raise TypeError(
                    f"action {getattr(fn, '__name__', fn)!r}: the annotation {param.annotation!r} of {name!r} cannot be "
                    f"resolved ({exc}); define the type at module level or import it at runtime"
                ) from exc
        params.append(param)
    return sig.replace(parameters=params)


def _client_fields(cls: type) -> dict[str, Any]:
    """The fields that data from a client can fill in ``cls``: name -> type, a ``ForwardRef`` if unknown."""
    if hasattr(cls, "model_fields") and hasattr(cls, "model_rebuild"):  # pydantic, which is optional
        # Does nothing, unless a type it names was defined after it. Not with the names of this function.
        cls.model_rebuild(raise_errors=False, _types_namespace={})
        # Not a private attribute. ``exclude`` and ``init=False`` do not stop input here.
        types = {name: f.annotation for name, f in cls.model_fields.items()}
        if cls.model_config.get("extra") == "allow":
            types["__pydantic_extra__"] = get_type_hints(cls, format=Format.FORWARDREF).get("__pydantic_extra__")
        return types
    if is_dataclass(cls):
        hints = get_type_hints(cls, format=Format.FORWARDREF)
        return {f.name: hints[f.name] for f in fields(cls) if f.init} | {
            name: h.type for name, h in hints.items() if isinstance(h, InitVar)
        }
    if hasattr(cls, "__required_keys__"):  # a TypedDict; ``is_typeddict`` is False for one of typing_extensions
        # ``extra_items=`` counts for a subclass too, but only the base has it.
        bases = {f"base {i}": base for i, base in enumerate(get_original_bases(cls))}
        extra = {"__extra_items__": getattr(cls, "__extra_items__", None)}
        return get_type_hints(cls, format=Format.FORWARDREF) | bases | extra
    if issubclass(cls, tuple) and hasattr(cls, "_fields"):
        return get_type_hints(cls, format=Format.FORWARDREF)
    return {}


def server_params(sig: inspect.Signature) -> dict[str, Any]:
    """The parameters of an ``action_signature`` that the client never fills: name -> type.

    By name (``ctx``, ``principal``) or by type, alone or in a union. A request
    field with such a name is client data and is ignored. Raises ``TypeError`` when
    a server type is anywhere else in the annotation, as in ``list[Principal]``, or
    in a field of a model, dataclass, ``TypedDict`` or ``NamedTuple`` it names.

    A name that starts with ``_`` is the app's own: its type here is None, it keeps
    its default, and without one it raises ``TypeError``.
    """
    from ux_channel.host.regions import RegionContext

    def server_type(ann: Any) -> Any:
        if isinstance(ann, type):
            return next((t for t in (Principal, ActionContext, RegionContext) if issubclass(ann, t)), None)
        if get_origin(ann) is Union:
            return next((t for t in map(server_type, get_args(ann)) if t), None)
        # ``type Caller = Principal``, ``NewType`` and ``Annotated`` name another type.
        for link in ("__value__", "__supertype__"):
            if hasattr(ann, link):
                return server_type(getattr(ann, link))
        return server_type(get_args(ann)[0]) if get_origin(ann) is Annotated else None

    def refuse_inside(ann: Any) -> None:
        seen: dict[int, Any] = {}  # an alias can name itself
        todo = [(ann, "")]
        while todo:
            ann, field = todo.pop()
            if id(ann) in seen or get_origin(ann) is Literal:
                continue
            seen[id(ann)] = ann
            if isinstance(ann, (str, ForwardRef)):
                text = getattr(ann, "__forward_arg__", ann)
                if not field:
                    raise TypeError(f"the type alias to {text!r} cannot be resolved; write the type, not a string")
                raise TypeError(
                    f"the type {text!r} of the field {field} cannot be resolved; define or import it at module level, "
                    "at runtime and before the action"
                )
            if isinstance(ann, type):
                if server_type(ann):
                    raise TypeError(
                        f"{f'the field {field}' if field else 'it'} has {ann.__name__} in it, which only the server fills; "
                        "take that as a parameter of its own, such as principal: Principal | None = None"
                    )
                todo += [(t, f"{ann.__qualname__}.{name}") for name, t in _client_fields(ann).items()]
                continue
            if isinstance(ann, (list, tuple)):  # the parameters of a Callable
                parts = list(ann)
            else:
                origin, args = get_origin(ann), get_args(ann)
                parts = [origin, *(args[:1] if origin is Annotated else args)]
                parts += [getattr(ann, k, None) for k in ("__value__", "__supertype__", "__bound__", "__default__")]
                parts += getattr(ann, "__constraints__", ())
            todo += [(part, field) for part in parts]

    out = {}
    for name, param in sig.parameters.items():
        kind = {"ctx": ActionContext, "principal": Principal}.get(name)
        try:
            kind = kind or server_type(param.annotation)
            if not kind:
                refuse_inside(param.annotation)
        except Exception as exc:  # any: a ``type`` alias and a class are read only now
            raise TypeError(f"the annotation {param.annotation!r} of {name!r} is refused: {exc}") from exc
        if kind:
            out[name] = kind
        elif name.startswith("_") and param.kind not in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            if param.default is param.empty:
                raise TypeError(f"nothing fills {name!r}: a name that starts with _ is private; rename it or give a default")
            out[name] = None
    return out


def check_signature(fn: Any) -> Optional[tuple[Any, inspect.Signature, dict[str, Any]]]:
    """``fn`` with what the binding needs of it; ``TypeError`` for what it could not tell apart."""
    try:
        sig = action_signature(fn)
        return fn, sig, server_params(sig)
    except ValueError:  # no signature at all, as for some builtins
        return None


# Context keys that name the caller. They are filled from the principal only:
# an Intent arg with one of these names is client data, never identity.
IDENTITY_KEYS = ("user_id", "subject", "sub")


def cap_subject(claims: Mapping[str, Any]) -> Optional[str]:
    """Cap subject from verify output: cek-runtime Host ``subject``, classic ``sub``."""
    subject = claims.get("subject", claims.get("sub"))
    return None if subject is None else str(subject)


def freeze(value: Any) -> Any:
    """A deeply read-only copy: mappings become ``MappingProxyType``, lists tuples, sets frozensets.

    An uploaded file stays itself: one on disk has no copy.
    """
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(v) for v in value)
    return value if is_file(value) else copy.deepcopy(value)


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
    result: Any = None  # of the dispatch, once it has one
    next_cap: Optional[str] = None  # for the call after this one, if it used up a once-Cap
    on_end: Optional[Callable[[], None]] = None  # called once when the dispatch ends, however it ends

    def close(self) -> None:
        self.closed = True
        self.result = self.on_end = self.next_cap = None  # a late task may keep this object
        self.parent = None  # nothing looks past an ended dispatch
        self.clear()


# The registry binds a fresh ClientOps per dispatch, before its hooks, and appends what is left to
# that dispatch's Result, so one visitor's ops never reach another visitor's
# Result. Unbound (None) outside a dispatch: ops queued there are dropped.
_client_ops: ContextVar[Optional[ClientOps]] = ContextVar(
    "ux_channel_client_ops", default=None
)


# Default of ``dispatch(principal=, request=, client=)``: with none of them given
# it is the app's own call. ``None`` is a client nobody knows.
NOT_GIVEN: Any = object()

# Who a call is for, as ``(dispatch, value)``. Read it with ``_identity`` only.
_principal_override: ContextVar[Any] = ContextVar("uid_principal", default=None)
_request_var: ContextVar[Any] = ContextVar("ux_channel_request", default=None)
_client_var: ContextVar[Any] = ContextVar("ux_channel_client", default=None)  # its address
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
