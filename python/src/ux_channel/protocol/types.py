"""Protocol types: Intent (request) and Result (response).
ux-channel's wire language is deliberately small and versioned:
  Intent  — client names an action + args + capability
  Result  — server returns ordered apply ops (+ error/meta)
These types are the **contract** shared by Python encode/dispatch, host
adapters, tests, and the browser runtime (ux-channel.js). Keeping them
dependency-free…"""

from __future__ import annotations

import functools
import inspect
import logging
import re
import types
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, MutableMapping, Optional, Sequence

# Major protocol version embedded in every Intent/Result.
# Additive op types do not bump this; breaking wire changes must.
PROTOCOL_VERSION = "1"

logger = logging.getLogger(__name__)


_FUNCTIONS = (
    types.FunctionType, types.MethodType, types.BuiltinFunctionType, types.MethodDescriptorType,
    functools.partial, type(functools.cache(len)),
)


def no_function(value: Any, what: str) -> Any:
    """*value*, or TypeError if it is a function or a class: its text would go to the visitor.

    Anything else that has a text of its own stays allowed, such as a number, a tag or a translation.
    """
    if isinstance(value, _FUNCTIONS) or inspect.isclass(value):
        kind = "class" if inspect.isclass(value) else "function"
        raise TypeError(f"{what} cannot be a {kind}, got {getattr(value, '__name__', type(value).__name__)}")
    return value


def _strip_none(data: Mapping[str, Any]) -> dict[str, Any]:
    """Omit null optional fields for compact JSON (matches python/docs/core/RESULT.md)."""
    return {k: v for k, v in data.items() if v is not None}


_KINDS = {
    str: "a string", bool: "true or false", int: "a whole number", float: "a number",
    list: "a list", Mapping: "an object",
}


def typed(data: Mapping[str, Any], kind: Any, *names: str, default: Any = None) -> Any:
    """The first of *names* that *data* has, else *default*. Null counts as left out.

    An empty or zero value of another type does not: it is a ``ValueError``, whose text
    never holds the value.
    """
    for name in names:
        value = data.get(name)
        if value is None:
            continue
        right = isinstance(value, (int, float) if kind is float else kind)
        if not right or (isinstance(value, bool) and kind is not bool):
            raise ValueError(f"{name} must be {_KINDS[kind]}")
        return value
    return default


def plain_id(value: Any) -> Optional[str]:
    """A caller's ``request_id``, or None if it is anything but the plain characters of an id.

    It goes to logs, stores, traces and hooks. Refused whole: a cut token would no longer look like one.
    """
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) else None


def _ops_list(ops: Any) -> list[Any]:
    """Only a list or a tuple: a generator would be empty for whoever reads it second."""
    if not isinstance(ops, (list, tuple)):
        raise TypeError(f"ops must be a list or a tuple, got {type(ops).__name__}")
    return ops if isinstance(ops, list) else list(ops)


def _sent(value: Any) -> Any:
    """A name as it is sent: ``str()`` of an enum member gives another text than JSON does."""
    if isinstance(value, Enum):
        value = value.value
    return str.__str__(value) if isinstance(value, str) else value


def _own_op(op: Any) -> dict[str, Any]:
    """The op as a dict of our own. An object may have a ``to_dict``."""
    if not isinstance(op, Mapping) and callable(getattr(op, "to_dict", None)):
        try:
            op = op.to_dict()
        except Exception:
            logger.exception("op to_dict failed")
            return {"op": "noop", "meta": {"dropped": "to_dict"}}
    if not isinstance(op, Mapping):
        raise TypeError(f"an op must be a mapping, got {type(op).__name__}")
    own = {_sent(key): value for key, value in op.items()}
    if "op" in own:
        own["op"] = _sent(own["op"])
    return own


def map_ops(
    ops: Any, each: Callable[[dict[str, Any]], Optional[dict[str, Any]]] = lambda op: op
) -> list[dict[str, Any]]:
    """``each`` on a copy of every op, also on those inside a ``seq``, a timer or another op.

    ``each`` returns the op to keep, or None to drop it with all that is inside. Every
    check goes through here, so that none sees less than what is sent.
    """
    kept = []
    for item in _ops_list(ops):
        op = each(_own_op(item))
        if op is None:
            continue
        if op.get("ops") is not None:
            op["ops"] = map_ops(op["ops"], each)
        kept.append(op)
    return kept


@dataclass
class ErrorObject:
    """
    Structured action failure carried alongside optional UI ops.

    Designed so validation can both set ``ok=false`` and morph the form
    highlighting errors — not just return HTTP 400 with no UI.
    """

    code: str
    message: str
    fields: Optional[dict[str, list[str]]] = None
    retryable: Optional[bool] = None
    details: Any = None

    def __post_init__(self) -> None:
        no_function(self.code, "the code of an error")
        no_function(self.message, "the message of an error")

    def to_dict(self) -> dict[str, Any]:
        return _strip_none(
            {
                "code": self.code,
                "message": self.message,
                "fields": self.fields,
                "retryable": self.retryable,
                "details": self.details,
            }
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ErrorObject":
        return cls(
            code=str(data["code"]),
            message=str(data["message"]),
            fields=data.get("fields"),
            retryable=data.get("retryable"),
            details=data.get("details"),
        )


@dataclass
class Intent:
    """
    Client → server invocation of a named action.

    Fields map 1:1 to python/docs/core/RESULT.md / JSON Schema. ``form`` holds progressive
    enhance / FormData fields; they fill missing ``args`` keys at dispatch
    without being required in the capability args hash (by default).
    """

    action: str
    args: dict[str, Any] = field(default_factory=dict)
    cap: Optional[str] = None
    target: Optional[str] = None
    request_id: Optional[str] = None
    form: Optional[dict[str, Any]] = None
    accept_stream: bool = False
    idempotency_key: Optional[str] = None
    meta: Optional[dict] = None
    # The page in the signed extra of its Cap. Set by the dispatch, never read from the client.
    page: Optional[str] = field(default=None, init=False, repr=False, compare=False)
    v: str = PROTOCOL_VERSION  # protocol version — NOT a region id

    def to_dict(self) -> dict[str, Any]:
        return _strip_none(
            {
                "v": self.v,
                "action": self.action,
                "args": self.args or None,
                "cap": self.cap,
                "target": self.target,
                "request_id": self.request_id,
                "form": self.form,
                "accept_stream": self.accept_stream or None,
                "idempotency_key": self.idempotency_key,
                "meta": self.meta,
            }
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Intent":
        if not isinstance(data, Mapping):
            raise ValueError("an intent must be an object")
        ver = str(data.get("v", PROTOCOL_VERSION))
        if ver.split(".")[0] != PROTOCOL_VERSION:
            raise ValueError("unsupported protocol version in v")
        if "action" not in data:
            raise ValueError("intent.action is required")
        return cls(
            v=PROTOCOL_VERSION,
            action=str(data["action"]),
            args=dict(typed(data, Mapping, "args", default={})),
            cap=typed(data, str, "cap"),
            target=data.get("target"),
            request_id=plain_id(data.get("request_id")),
            form=dict(typed(data, Mapping, "form", default={})) or None,
            accept_stream=bool(data.get("accept_stream", False)),
            idempotency_key=typed(data, str, "idempotency_key"),
            meta=data.get("meta"),
        )


@dataclass
class Result:
    """
    Server → client apply payload (the unit of UI truth after an action).

    First principles
    ----------------
    The browser never trusts free-form server HTML outside **ops**. A Result
    says: apply these instructions in order; if ``ok`` is false, still apply
    ops (e.g. re-morph a form) and surface ``error``.

    Fields
    ------
    ops:
        Ordered apply instructions (morph, toast, bridge.*, …).
    ok:
        False when the action failed; HTTP status maps from ``error.code``.
    error:
        ``ErrorObject`` with stable ``code`` (see ``error_map``).
    meta:
        Diagnostics and protocol extras (``request_id``, ``retry_after``,
        ``error_kind``, ``refresh_errors``, …). Never put secrets here.

    Constructors
    ------------
    ``Result.success(...)`` — success
    ``Result.failure(...)`` — failure

    Empty ``ops`` with ``ok=True`` is a valid no-op success.
    """

    ops: list[dict[str, Any]] = field(default_factory=list)
    ok: bool = True
    error: Optional[ErrorObject] = None
    meta: dict[str, Any] = field(default_factory=dict)
    v: str = PROTOCOL_VERSION  # protocol version — NOT a region id

    @classmethod
    def success(
        cls, *ops: Mapping[str, Any] | Sequence[Mapping[str, Any]], **meta: Any
    ) -> "Result":
        """
        Build a successful Result from one or more op dicts.

        Also accepts a nested sequence of ops for helpers that return list[Op]::

            Result.success(*mount_ops(...), toast(\"ok\"))
        """
        flat: list[dict[str, Any]] = []
        for item in ops:
            if isinstance(item, Mapping) and "op" in item:
                flat.append(dict(item))
            elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
                for sub in item:
                    flat.append(dict(sub))
            else:
                raise TypeError(f"expected op mapping, got {type(item)!r}")
        return cls(ok=True, ops=flat, meta=dict(meta) if meta else {})

    @classmethod
    def failure(
        cls,
        code: str,
        message: str,
        *ops: Mapping[str, Any],
        **meta: Any,
    ) -> "Result":
        """
        Build ok=false Result; ops may still update UI (e.g. re-render form).

        Keyword ``fields`` / ``retryable`` / ``details`` go into ErrorObject; remaining kwargs
        become Result.meta (typed as **Any so call sites stay mypy-clean).
        """
        fields = meta.pop("fields", None)
        retryable = meta.pop("retryable", None)
        details = meta.pop("details", None)
        return cls(
            ok=False,
            error=ErrorObject(
                code=code, message=message, fields=fields, retryable=retryable, details=details
            ),
            ops=[dict(o) for o in ops],
            meta=dict(meta) if meta else {},
        )

    def to_dict(self) -> dict[str, Any]:
        body: MutableMapping[str, Any] = {
            "v": self.v,
            "ok": self.ok,
            "ops": self.ops,
        }
        if self.error is not None:
            body["error"] = self.error.to_dict()
        if self.meta:
            body["meta"] = self.meta
        return dict(body)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Result":
        err = data.get("error")
        ver = str(data.get("v", PROTOCOL_VERSION))
        if ver.split(".")[0] != PROTOCOL_VERSION:
            raise ValueError(f"unsupported protocol v={ver!r}")
        return cls(
            v=PROTOCOL_VERSION,
            ok=bool(data.get("ok", True)),
            ops=map_ops(data.get("ops") or []),
            error=ErrorObject.from_dict(err) if err else None,
            meta=dict(data.get("meta") or {}),
        )


# Prefer Result.success(...) in typed call sites.
