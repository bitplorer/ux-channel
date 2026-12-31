"""ActionRegistry — Intent → handler → Result.

    Intent → cap + hooks → handler (sync or async) → Result

``dispatch`` refuses ``async def``. ``async_dispatch`` runs both.
``dispatch_async`` is an alias of ``async_dispatch``.
"""


from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import functools
import hashlib
import inspect
import json
import logging
import math
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterator, Mapping, Optional, Sequence, TYPE_CHECKING

from ux_channel.protocol.capability import CapError, CapExpired, CapService
from ux_channel.host.arguments import fit
from ux_channel.host.context import (
    NOT_GIVEN,
    ActionContext,
    AuthResolver,
    Principal,
    ClientOps,
    VerifiedContext,
    _bind_identity,
    _client_ops,
    _client_var,
    _identity,
    _principal_override,
    _request_var,
    _verified,
    action_signature,
    cap_subject,
    check_signature,
    current_verified,
    server_params,
)
from ux_channel.protocol.navigate_markers import Navigate
from ux_channel.protocol.errors import ActionError
from ux_channel.protocol.ops import toast
from ux_channel.host.hooks import AfterHook, BeforeHook, HookList

def _call_encode_result(*args, **kwargs):
    from ux_channel.protocol.encode import encode_result as _enc

    return _enc(*args, **kwargs)



def _trace_api():
    """Lazy L5 tooling — keep host registry free of eager devtools import."""
    from ux_channel.devtools import trace as _trace

    return _trace

from ux_channel.host.idempotency import GUESTS, IdempotencyCapacityError, IdempotencyStore

try:
    from redis.exceptions import RedisError as _RedisStoreError
except ImportError:  # pragma: no cover - redis extra is optional

    class _RedisStoreError(Exception):
        """Stand-in when the redis package is not installed."""
from ux_channel.security.ratelimit import (
    RateLimiter,
    client_ip_from_scope,
    visitor_key,
)
from ux_channel.security.limits import (
    log_text,
    DEFAULT_MAX_HTML_BYTES,
    DEFAULT_MAX_OPS,
    DEFAULT_MAX_RESULT_BYTES,
    LimitExceeded,
    enforce_result_limits,
)
from ux_channel.host.nonce import NonceStore
from ux_channel.host.off_loop import Later, join_through_cancel, may_wait, off_loop
from ux_channel.host.turns import Turn, Turns, TurnTimeout, held
from ux_channel.host.uploads import UploadPlaces, Uploads, close_files, files_in, is_file
from ux_channel.security.security import filter_outbound_ops, validate_action_name


class AsyncDispatchRequired(TypeError):
    """Raised when sync dispatch meets an async handler or hook."""


class AuthResolverFailed(RuntimeError):
    """auth_resolver raised — fail closed (not anonymous)."""


def _sec(kind: str, **kw) -> None:
    try:
        from ux_channel.security.security_events import emit_security
        emit_security(kind, **kw)
    except Exception:
        logger.debug("security_events emit failed kind=%s", kind, exc_info=True)


def _hook_failed(intent: Intent, hook: Any) -> None:
    """Log the error of an after-hook. The action has run, so the Result stays and the other hooks run."""
    logger.exception(
        "after_hook_failed action=%s hook=%r",
        log_text(intent.action),
        getattr(hook, "__name__", type(hook).__name__),
    )


def _stopped(meta: Mapping[str, Any]) -> Result:
    """The answer of an action that a time limit ended. Not ``retryable``: part of the work may be done."""
    return Result.failure(
        "timeout",
        "This took too long and was stopped. Part of it may be done, so check before you try again.",
        retryable=False,
        **{k: v for k, v in meta.items() if v is not None},
    )


def _cancelled(intent: Intent) -> Result:
    """What the after-hooks see of an action that was cancelled. The caller gets the cancel."""
    return Result.failure(
        "cancelled",
        "the action was cancelled before it ended",
        action=intent.action,
        request_id=intent.request_id,
    )


def _log_unseen(task: "asyncio.Task[Result]") -> None:
    """The error of a dispatch whose caller is gone."""
    if not task.cancelled() and task.exception() is not None:
        logger.error("a dispatch failed after its caller was cancelled", exc_info=task.exception())


def _status(end: Any) -> str:
    """How a handler ended, for the audit record: what it returned, or raised."""
    while isinstance(end, Later):  # its painting comes after it
        end = end._value
    if isinstance(end, asyncio.CancelledError):
        return "cancelled"
    failed = isinstance(end, BaseException) or (isinstance(end, Result) and not end.ok)
    return "failed" if failed else "ok"


async def _recorded(work: Awaitable[Any], ran: list[str]) -> Any:
    """Await an async handler and append to ``ran`` how it ended."""
    try:
        value = await work
    except BaseException as exc:
        ran.append(_status(exc))
        raise
    ran.append(_status(value))
    return value


def _refusal_snapshot(result: Result) -> Optional[Result]:
    """Shallow copy of a failed Result that an after-hook cannot reach.

    Shallow, not deep: a failure may carry values deepcopy rejects (an
    exception, a lock), and a crash here would skip the hooks that free slots.
    """
    if result.ok:
        return None
    return copy.replace(
        result,
        ops=list(result.ops),
        meta=dict(result.meta),
        error=copy.copy(result.error),
    )

from ux_channel.protocol.json_codec import JsonLimitError, check_json_limits
from ux_channel.protocol.types import ErrorObject, Intent, Result, map_ops, plain_id

if TYPE_CHECKING:
    from ux_channel.devtools.enterprise import ActionPolicy
    from ux_channel.host.config import ChannelConfig
    from ux_channel.transport.ws_limits import WsRateLimiter

ActionHandler = Callable[..., Any]
logger = logging.getLogger("ux_channel.host.registry")
SYNC_LOCK_TIMEOUT_S = 30.0
COMPONENT_WAIT_S = 10.0  # well under the 30 s after which the browser gives up
COMPONENT_MOST_WAITING = 8  # calls of one visitor in one line
NOT_SHOWN = "Done, but this page could not be updated. Reload it."


def _bound_origin_host(request: Any) -> str | None:
    """``Host`` header of the request bound for this dispatch, if any."""
    headers = getattr(request, "headers", None)
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return None
    host = getter("host")
    if host is None or host == "":
        return None
    return str(host)


class SyncLockTimeout(TimeoutError):
    """Another call still has the turn, so the action has not started. The text is for the visitor."""


def _turn_key(handler: ActionHandler) -> tuple[Any, ...]:
    """Which calls run one after the other: those with the same key. ``()`` is none.

    A handler can name its component: ``handler._ux_owner = (component, per_visitor)``. Then all actions
    of the component, sync and async, are one line, ``per_visitor`` for each visitor. The visitor is the
    subject under which the session state is stored. A call without one can write no such state, so
    there is nothing to protect. Any other sync handler: its instance, or the function itself.
    """
    component, per_visitor = getattr(handler, "_ux_owner", (None, False))
    if component is None:
        if inspect.iscoroutinefunction(handler):
            return ()
        instance = getattr(handler, "__self__", None)
        return (id(handler if instance is None else instance),)
    if not per_visitor:
        return (id(component),)
    subject = getattr(current_verified(), "subject", None)
    return (id(component), subject) if subject else ()


def _with_client_ops(result: Result) -> Result:
    """Append the ``st.client`` ops this dispatch queued and nothing took."""
    pending = _client_ops.get()
    if pending and result.ok:
        result.ops = list(result.ops or []) + pending
        pending.clear()
    return result


@dataclass
class _IdemSlot:
    """The idempotency reservation one dispatch holds."""

    key: str
    fingerprint: str
    token: str
    done: Optional[bool] = None  # what its Result says; None: it has none yet


def _may_run_again(slot: Optional[_IdemSlot], ran: list[str]) -> bool:
    """Whether to give the key back: no if the handler succeeded, whatever failed after it."""
    if slot is None:
        return False
    return ran[:1] != ["ok"] if slot.done is None else not slot.done


# Claims that change with every token of one signed-in user.
_PER_TOKEN_CLAIMS = frozenset({"iat", "exp", "nbf", "jti"})


class _CapRefused(ActionError):
    """A Cap this dispatch refused itself, before its action."""


def _done_not_shown(code: str, meta: Mapping[str, Any], ops: Sequence[Any] = ()) -> Result:
    """The answer when the action has run and succeeded, but its page cannot be painted.

    Never a failure: the visitor would do the work a second time. ``code`` is why, for callers
    that show no notice. The notice is first, as nothing after a ``navigate`` is applied.
    """
    meta = {k: v for k, v in meta.items() if v is not None}
    return Result(ops=[toast(NOT_SHOWN, level="warning"), *ops], meta={**meta, "not_shown": code})


def _painted(later: Later) -> Any:
    """The painting after an action. ``_encode`` makes its error "done, but not shown"."""
    try:
        return later()
    except Exception:  # noqa: BLE001
        logger.exception("painting failed")
        return Result.failure("render_error", "painting failed", refresh_errors=[])


def _without_paints(op: dict[str, Any]) -> Optional[dict[str, Any]]:
    return None if "html" in op or "props" in op else op


def _only_leaving(op: dict[str, Any]) -> Optional[dict[str, Any]]:
    return op if op.get("op") in ("navigate", "reload", "push_url") or op.get("ops") else None


def _expired(result: Result) -> bool:
    return result.error is not None and result.error.code == "cap_expired"


def _not_renewable(result: Result) -> Result:
    """``cap_expired`` makes the page repeat the call. Only the dispatch that refused the
    Cap may say it: from a handler or a hook it is about the Cap of another call."""
    if _expired(result):
        result.error = ErrorObject("unauthorized", result.error.message)
    return result


_SIGN_IN_CHANGED = "Your sign-in changed since this page was loaded. Load the page again."
_OF_ANOTHER_SUBJECT = (
    "subject bind mismatch",  # also cek-host's own text
    "capability principal mismatch",
    "capability subject requires an authenticated principal",
)


def _cap_refusal(exc: CapError) -> ActionError:
    """The answer to a refused Cap. The action has not run in this call.

    ``cap_expired`` lets the page get a new Cap. ``once`` tells it that an earlier
    call may have used the old one.
    """
    if isinstance(exc, CapExpired):
        return _CapRefused("cap_expired", str(exc), details={"once": bool(exc.claims.get("once"))})
    why = str(exc)
    # A visitor sees this one: the page is from before they signed in or out. The log keeps ``why``.
    return _CapRefused("unauthorized", _SIGN_IN_CHANGED if why in _OF_ANOTHER_SUBJECT else why)


def _digest(value: Any) -> str:
    def plain(v: Any) -> Any:  # a set's order differs between workers
        if is_file(v):  # what is in it: another file can have the same name and size
            v.file.seek(0)  # a before-hook may have read it
            content = hashlib.file_digest(v.file, "sha256").hexdigest()
            v.file.seek(0)
            return [v.filename, content]
        return sorted(v, key=str) if isinstance(v, (set, frozenset)) else str(v)

    try:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=plain)
    except TypeError:  # keys of mixed types; only a Python caller sends them
        raw = ascii(value)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cap_key(cap: str) -> str:
    """The idempotency key of a form post: a second click sends the same Cap again."""
    return f"cap:{_digest(cap)}"


def _checked_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    """The given metadata without its None values; refuses a policy it cannot check."""
    from ux_channel.devtools.enterprise import ActionPolicy

    policy = meta.get("policy")
    if policy is not None and not isinstance(policy, ActionPolicy):
        raise TypeError(f"policy must be an ActionPolicy, got {type(policy).__name__}")
    uploads = meta.get("uploads")
    if uploads is not None and not isinstance(uploads, Uploads):
        raise TypeError(f"uploads must be an Uploads, got {type(uploads).__name__}")
    return {k: v for k, v in meta.items() if v is not None}


def _check_upload_parameter(meta: Mapping[str, Any], signature: Any) -> None:
    """``TypeError`` if nothing in the handler would get the files."""
    rule = meta.get("uploads")
    if rule is None or signature is None:
        return
    parameters = signature[1].parameters
    if rule.field not in parameters and not any(p.kind is p.VAR_KEYWORD for p in parameters.values()):
        raise TypeError(f"uploads: the handler has no parameter {rule.field!r}")


# What a registry without a config runs with; a config has a value for each.
_WITHOUT_CONFIG: dict[str, Any] = {
    "require_cap": True,
    "max_html_bytes": DEFAULT_MAX_HTML_BYTES,
    "max_ops": DEFAULT_MAX_OPS,
    "max_result_bytes": DEFAULT_MAX_RESULT_BYTES,
    "action_timeout_s": 0.0,
    "require_principal": False,
    "max_uploads": 8,
    "max_uploads_per_visitor": 2,
    "upload_min_bytes_per_s": 32_000,
}


def _policy_before(intent: Intent, args: Any = None) -> Optional[Result]:
    """The process-wide policy engine, once rules are registered."""
    from ux_channel.security.policy import get_policy

    eng = get_policy()
    if eng is None:
        return None
    ok, reason = eng.check_action(intent, _identity(_principal_override))  # bound by the dispatch
    if ok:
        return None
    _sec("policy_deny", action=getattr(intent, "action", ""), reason=reason)
    return Result.failure("forbidden", reason or "policy denied")


class ActionRegistry:
    """
    Named action table + capability service + hook pipeline.

    Parameters (via ``__init__`` / ``from_config``)
    ----------------------------------------------
    secret:
        HMAC material for capabilities.
    config:
        The ``ChannelConfig``, once and for all: a registry without one takes that
        of its first ``Channel`` or mount, but not after it answered a call or
        signed a Cap. Another config, or an argument that says otherwise,
        raises ``ValueError``.
    require_cap:
        Production True — reject missing/invalid caps.
    nonce_store / idempotency_store:
        Replay protection for once-caps (classic ``CapService`` / ``cek=off``)
        and client idempotency keys. On ``cek=require`` the Host consumes once
        and records it in ``nonce_store`` when workers share that store. A
        production config refuses a missing or in-process store.
    auth_resolver:
        Optional request → Principal.
    action_timeout_s:
        Seconds until an async action is stopped (0 = none). A sync one runs to its end;
        ``ctx.check_deadline()`` in it raises when the time is up.

    Public methods
    --------------
    action / register:
        Register handlers; pass ``idempotent=True`` for safe auto-retry.
    dispatch / async_dispatch:
        Run one Intent to a Result.
    sign:
        Mint capability tokens for ``ch.control``.
    is_idempotent / action_meta:
        Query registration metadata (batch retry, diagnostics).
    """

    def __init__(
        self,
        secret: str,
        *,
        renderer: Any = None,
        require_cap: Optional[bool] = None,
        max_cap_age: Optional[int] = None,
        max_html_bytes: Optional[int] = None,
        max_ops: Optional[int] = None,
        max_result_bytes: Optional[int] = None,
        verify_form_in_cap: bool = False,
        action_timeout_s: Optional[float] = None,
        config: Optional["ChannelConfig"] = None,
        nonce_store: Optional[NonceStore] = None,
        idempotency_store: Optional[IdempotencyStore] = None,
        auth_resolver: Optional[AuthResolver] = None,
        require_principal: Optional[bool] = None,
        previous_secrets: Optional[Sequence[str]] = None,
    ):
        from ux_channel.devtools.enterprise import AuditLog, PolicyRegistry

        if max_cap_age is not None and max_cap_age < 1:
            raise ValueError("max_cap_age must be at least 1; leave it out for the default")
        self._nonce_store = nonce_store
        self.idempotency_store = idempotency_store
        self.form_page: Any = None  # `ch.form_page`
        # The one Redis URL of all stores, and what its keys start with; connect_stores sets both.
        self.redis_url: Optional[str] = None
        self.redis_prefix = "uidch"
        self._stores_connected = False
        self._config: Optional["ChannelConfig"] = None
        self._answered = False  # a call, or signed a Cap
        self.start_checked = False  # by ``check_start``
        given = {
            "secret": secret,
            "require_cap": require_cap,
            "max_cap_age": max_cap_age,
            "max_html_bytes": max_html_bytes,
            "max_ops": max_ops,
            "max_result_bytes": max_result_bytes,
            "action_timeout_s": action_timeout_s,
            "require_principal": require_principal,
            "previous_secrets": None if previous_secrets is None else tuple(previous_secrets),
        }
        self._given = {name: value for name, value in given.items() if value is not None}
        for name, value in _WITHOUT_CONFIG.items():
            setattr(self, name, self._given.get(name, value))
        self._actions: dict[str, ActionHandler] = {}
        self._signatures: dict[str, Any] = {}  # name -> check_signature(handler)
        self._action_meta: dict[str, dict[str, Any]] = {}
        self.policies = PolicyRegistry(self)
        self.audit_log = AuditLog()
        self._caps = CapService(
            secret,
            max_age=3600 if max_cap_age is None else max_cap_age,
            previous_secrets=previous_secrets,
            nonce_store=nonce_store,
        )
        if renderer is None:
            from ux_channel.render.renderers import ChainRenderer, StringRenderer

            renderer = ChainRenderer(StringRenderer())
        self._renderer = renderer
        self.verify_form_in_cap = verify_form_in_cap
        self.hooks = HookList()
        self.auth_resolver = auth_resolver
        # The budget of a visitor for an action; connect_stores builds it.
        self.action_limiter: Optional[RateLimiter] = None
        # The calls that may run at once; None without max_in_flight.
        self._bulkhead: Any = None
        self._upload_places = UploadPlaces()
        self._running: set[asyncio.Task[Result]] = set()  # each async dispatch, also when its request is gone
        self._dispatches = 0  # sync ones too, from any thread
        self._dispatches_lock = threading.Lock()
        # /ws connect and message limits; mount_channel builds it from the config.
        self.ws_limiter: Optional["WsRateLimiter"] = None
        # Room routes (/rtc, /whip, /whep, /sfu/token); mounting sets it, so a headless
        # Channel does not load the WebRTC module.
        self.rtc_limiter: Optional[RateLimiter] = None
        # Rooms of this Channel; ``get_rtc_store(registry)`` builds it on first use.
        self.rtc_store: Any = None
        # Pushes of this Channel; ``registry_push_bus(registry)`` builds it on first use.
        self.push_bus: Any = None
        # Apps with this registry between startup and shutdown; the last one closes it.
        self.running_apps = 0
        self.channel: Any = None  # its first Channel
        # MCP sessions of this Channel; mount_channel sets it with the MCP routes.
        self.mcp_sessions: Any = None
        self.kept: dict[str, tuple[Any, bool]] = {}  # name -> store of an add-on, and if workers share it
        from ux_channel.devtools.ticket_revoke import TicketRevocationList

        # Revoked tickets, in this process until connect_stores (Redis) or
        # Channel (shared state store) gives the list a shared store.
        self.revocations = TicketRevocationList()
        # A call waits this long for its turn, then SyncLockTimeout: in general, and for a component's action.
        self.sync_lock_timeout_s = SYNC_LOCK_TIMEOUT_S
        self.component_wait_s = COMPONENT_WAIT_S
        self._turns = Turns()
        self._waiting: dict[str, object] = {}  # once-Caps (jti) of the calls that wait for a turn or run
        # optional request stashed by host for auth_resolver
        if config is not None:
            from ux_channel.host.factory import connect_stores

            connect_stores(self, config)

    def keep(self, name: str, store: Any, *, shared: bool) -> Any:
        """Close ``store`` when the app stops, and return it. For what an add-on opens.

        ``shared`` says if all workers see the same data. If not, ``ch.doctor()`` names it. ``store.close()``
        runs in a thread, after the Channel's own stores, and again after each further start of the app.
        """
        if name in self.kept:
            raise ValueError(f"{name!r} is kept already")
        if inspect.iscoroutinefunction(getattr(store, "close", None)):
            raise TypeError(f"{name}: close() runs in a thread, so it cannot be async")
        self.kept[name] = store, shared
        return store

    @property
    def config(self) -> Optional["ChannelConfig"]:
        """The one config of this registry; ``connect_stores`` settles it."""
        return self._config

    def refuse_other_config(self, config: Any) -> None:
        """``ValueError`` if ``config`` cannot be, or is not, the one of this registry."""
        if config is None or config is self._config:
            return

        def values(of: Any) -> dict[str, Any]:  # a list says the same as a tuple
            return {n: tuple(v) if isinstance(v, list) else v for n, v in vars(of).items()}

        theirs = values(config)
        if self._config is not None:
            mine = values(self._config)
            other = [n for n in {**mine, **theirs} if mine.get(n) != theirs.get(n) and n != "redis_url"]
            url = theirs.get("redis_url")
            if url is not None and (url or None) != self.redis_url:  # None names nothing, "" says no Redis
                other.append("redis_url")
            if other:
                raise ValueError(
                    f"{', '.join(other)}: this registry already has a config that says otherwise. "
                    "A registry has one config: give each mount the same, or none"
                )
        elif self._answered or self._stores_connected:
            raise ValueError(
                "this registry was already used without a config, so it cannot take one now. "
                "Give the config to ActionRegistry, or to its first Channel or mount"
            )
        else:
            said = {n: getattr(self, n) for n in _WITHOUT_CONFIG}
            said = {n: v for n, v in said.items() if n in self._given or v != _WITHOUT_CONFIG[n]}
            said = {**self._given, **said}
            other = [n for n, v in said.items() if v != theirs[n]]
            if other:
                raise ValueError(
                    f"{', '.join(other)}: config= says otherwise; set it on the ChannelConfig"
                )

    def _take_config(self, config: Any) -> None:
        """Run by ``config`` from now on. What can refuse it comes first, the Cap host last of it."""
        caps = CapService(
            config.secret,
            max_age=config.max_cap_age,
            previous_secrets=config.previous_secrets,
            nonce_store=self._nonce_store,
        )
        from ux_channel.cek.config import parse_cek
        from ux_channel.devtools.observability import observability_after_hook
        from ux_channel.devtools.trace import TraceConfig

        trace = config.trace_enabled and TraceConfig(
            enabled=True,
            retain=int(config.trace_retain),
            capture_payloads=bool(config.trace_capture_payloads),
            sample_rate=float(config.trace_sample_rate),
        )
        if parse_cek(config.cek) != "off":
            from ux_channel.cek.host_adapter import apply_host_adapter

            apply_host_adapter(self, config)
        if not self.uses_cap_host():
            self._caps = caps
        self._config = config
        settings = vars(config)
        vars(self).update({name: settings[name] for name in _WITHOUT_CONFIG})
        # First: a hook of the app that answers must not skip a deny.
        self.hooks.before.insert(0, _policy_before)
        if trace:
            _trace_api().get_tracer().configure(trace)
        if config.log_actions:
            self.after(
                observability_after_hook(  # type: ignore[arg-type]
                    self,
                    log_slow_ms=config.log_slow_ms,
                    log_all=config.environment == "development",
                )
            )

    def uses_cap_host(self) -> bool:
        """True if the Cap Host mints and checks the Caps (``cek="require"``), False for ``CapService``."""
        return type(self._caps).__name__ == "CekHostCapService"

    @property
    def nonce_store(self) -> Optional[NonceStore]:
        return self._nonce_store

    @nonce_store.setter
    def nonce_store(self, store: Optional[NonceStore]) -> None:
        self._nonce_store = store
        if self.uses_cap_host():
            self._caps.use_nonce_store(store)
        else:
            self._caps.nonce_store = store

    @property
    def once_jti_enforced(self) -> bool:
        """Host consumes once on require; Channel nonce_store on classic off."""
        if self.uses_cap_host():
            return True
        return self._nonce_store is not None

    @classmethod
    def from_config(
        cls,
        config: "ChannelConfig",
        *,
        renderer: Any = None,
        nonce_store: Optional[NonceStore] = None,
        idempotency_store: Optional[IdempotencyStore] = None,
        auth_resolver: Optional[AuthResolver] = None,
    ) -> "ActionRegistry":
        return cls(
            config.secret,
            renderer=renderer,
            config=config,
            nonce_store=nonce_store,
            idempotency_store=idempotency_store,
            auth_resolver=auth_resolver,
        )

    def action(
        self,
        name: str | None = None,
        *,
        idempotent: bool = False,
        policy: Optional["ActionPolicy"] = None,
        uploads: Optional[Uploads] = None,
        replace: bool = False,
    ) -> Callable[[ActionHandler], ActionHandler]:
        """
        Register an action.

        ``idempotent=True`` means the handler is safe to auto-retry (batch /
        client). Mutations that are not safe under replay must leave this False
        (default). Once-caps remain single-use regardless.

        ``policy`` (``ActionPolicy``) is checked on every dispatch.

        ``uploads`` (``Uploads``) lets it take files. An action without it refuses them.

        ``replace=True`` takes over a name that is already registered.
        """

        def decorator(fn: ActionHandler) -> ActionHandler:
            key = name if name is not None else fn.__name__
            put = self.replace if replace else self.register
            put(key, fn, idempotent=idempotent, policy=policy, uploads=uploads)
            return fn

        return decorator

    def register(
        self,
        name: str,
        fn: ActionHandler,
        *,
        idempotent: bool = False,
        **extra_meta: Any,
    ) -> None:
        name = validate_action_name(name)
        checked = check_signature(fn)
        if name in self._actions:
            raise ValueError(f"action already registered: {name}")
        meta = {"idempotent": bool(idempotent) or bool(getattr(fn, "idempotent", False))}
        meta.update(_checked_meta(extra_meta))
        _check_upload_parameter(meta, checked)
        # Before the handler: a live registry never runs it without its policy.
        self._action_meta[name] = meta
        self._signatures[name] = checked
        self._actions[name] = fn
        try:
            setattr(fn, "idempotent", meta["idempotent"])
        except (AttributeError, TypeError):
            pass

    def replace(
        self,
        name: str,
        fn: ActionHandler,
        *,
        idempotent: bool | None = None,
        **extra_meta: Any,
    ) -> None:
        name = validate_action_name(name)
        checked = check_signature(fn)
        prev = dict(self._action_meta.get(name, {}))
        prev.pop("uploads", None)  # it names a parameter of the handler that goes
        flag = (
            bool(idempotent)
            if idempotent is not None
            else bool(prev.get("idempotent") or getattr(fn, "idempotent", False))
        )
        prev["idempotent"] = flag
        prev.update(_checked_meta(extra_meta))
        _check_upload_parameter(prev, checked)
        self._action_meta[name] = prev
        self._signatures[name] = checked
        self._actions[name] = fn
        try:
            setattr(fn, "idempotent", flag)
        except (AttributeError, TypeError):
            pass

    def update_action_meta(self, name: str, **extra: Any) -> None:
        """Merge optional AX/region metadata onto an existing action."""
        name = validate_action_name(name)
        cur = dict(self._action_meta.get(name, {}))
        cur.update(_checked_meta(extra))
        self._action_meta[name] = cur

    def unregister(self, name: str) -> None:
        self._actions.pop(name, None)
        self._signatures.pop(name, None)
        self._action_meta.pop(name, None)

    def is_idempotent(self, name: str) -> bool:
        """True if action was registered with idempotent=True."""
        return bool(self._action_meta.get(name, {}).get("idempotent"))

    def action_meta(self, name: str) -> dict[str, Any]:
        return dict(self._action_meta.get(name) or {})

    def names(self) -> list[str]:
        return sorted(self._actions)

    def get(self, name: str) -> Optional[ActionHandler]:
        return self._actions.get(name)

    def before(self, fn: BeforeHook) -> BeforeHook:
        return self.hooks.add_before(fn)

    def after(self, fn: AfterHook) -> AfterHook:
        return self.hooks.add_after(fn)

    def needs_cap(self, action: str) -> bool:
        """Whether dispatch refuses ``action`` without a Cap."""
        return self.require_cap or any(p.once for p in self.policies.get(action))

    def mint(
        self,
        action: str,
        args: Optional[Mapping[str, Any]] = None,
        *,
        sub: Optional[str] = None,
        scopes: Optional[Sequence[str]] = None,
        once: bool = False,
        jti: Optional[str] = None,
        not_after: Optional[float] = None,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> str:
        """Sign a capability. ``extra`` is signed but opaque: no Cap check reads it.

        The Cap of an action whose policy says ``once`` is always single-use.
        """
        action = validate_action_name(action)
        self._answered = True
        if action not in self._actions:
            # Cap can be minted before handler registration in some boot orders;
            # still warn — unsigned-name typos ship dead controls to the browser.
            logger.warning(
                "sign_unknown_action action=%s (no handler registered yet)",
                action,
            )
        return self._caps.mint(
            action,
            args,
            extra=extra,
            sub=sub,
            scopes=scopes,
            once=once or any(p.once for p in self.policies.get(action)),
            jti=jti,
            not_after=not_after,
        )

    def mint_loose(self, action: str, **claims: Any) -> str:
        return self.mint(action, {}, **claims)

    @contextmanager
    def _dispatching(
        self, principal: Optional[Principal], request: Any, client: Optional[str]
    ) -> Iterator[ClientOps]:
        """One dispatch, and who it is for. All of it ends here, before the host sends the answer.

        A server can start the next request from inside the task that sends an
        answer, with a copy of its context (uvicorn does), so nothing may stay bound.
        """
        if not self.start_checked:  # no start ran, as for an app mounted inside another one
            from ux_channel.devtools.doctor import check_start

            check_start(self)
        self._answered = True
        own = principal is request is client is NOT_GIVEN
        principal, request, client = (
            None if v is NOT_GIVEN else v for v in (principal, request, client)
        )
        ops = ClientOps()
        ops.parent = _client_ops.get()
        bound = [(_client_ops, _client_ops.set(ops))]
        if principal is not None or request is not None:
            # A request of its own also replaces the principal of the dispatch around this one.
            bound.append((_principal_override, _bind_identity(_principal_override, principal)))
        if request is not None:
            bound.append((_request_var, _bind_identity(_request_var, request)))
            if client is None:
                client = client_ip_from_scope(getattr(request, "scope", None) or {})
        if client is None and not own:
            client = _identity(_client_var) or "unknown"
        # None: the app's own call, which has no limit.
        bound.append((_client_var, _bind_identity(_client_var, client)))
        with self._dispatches_lock:
            self._dispatches += 1
        try:
            yield ops
        finally:
            try:
                if ops.on_end is not None:
                    ops.on_end()
            except Exception:  # the action may have run: its Result still stands
                logger.exception("on_end of a dispatch failed")
            finally:
                with self._dispatches_lock:
                    self._dispatches -= 1
                # A task the action spawned keeps this list; closed, it drops.
                ops.close()
                for var, token in bound:
                    var.reset(token)

    def dispatch(
        self,
        intent: Intent | Mapping[str, Any],
        *,
        principal: Optional[Principal] = NOT_GIVEN,
        request: Any = NOT_GIVEN,
        client: Optional[str] = NOT_GIVEN,
    ) -> Result:
        """Run an Intent. ``request`` is what ``auth_resolver`` reads, if there is no ``principal``.

        The rate limit counts per principal, else per client address: ``client``,
        else the peer address of ``request`` (an ASGI request, with its ``scope``).
        A call given none of the three is the app's own and has no limit, also when
        an action or a hook makes it. ``None`` counts as given: a client nobody knows.
        """
        with self._dispatching(principal, request, client) as ops:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                ops.result = self._with_new_cap(self._dispatch_sync(intent), ops)
                return ops.result
            raise RuntimeError(
                "ActionRegistry.dispatch() called from a running event loop; "
                "use await registry.async_dispatch(intent) instead"
            )

    async def async_dispatch(
        self,
        intent: Intent | Mapping[str, Any],
        *,
        principal: Optional[Principal] = NOT_GIVEN,
        request: Any = NOT_GIVEN,
        client: Optional[str] = NOT_GIVEN,
        upload: Any = None,
    ) -> Result:
        """Awaitable dispatch. Same law as dispatch. Runs sync and async handlers.

        It runs in a task of its own. When the caller is cancelled, the action gets that
        cancel once, and the caller does not wait for its end: a sync handler, a store and
        the after-hooks finish in the background.

        The files of the intent are closed at its end, unless an action made this call.
        ``upload`` is for the ``/upload`` route.
        """
        whole = self._dispatch_whole(intent, principal, request, client, upload)
        around = _client_ops.get()
        if around is not None and not around.closed:
            return await whole  # part of the dispatch around it
        task = asyncio.create_task(whole)
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.cancel()
            task.add_done_callback(_log_unseen)
            raise
        return task.result()

    async def _dispatch_whole(
        self, intent: Intent | Mapping[str, Any], principal: Any, request: Any, client: Any, upload: Any = None
    ) -> Result:
        with self._dispatching(principal, request, client) as ops:
            try:
                ops.result = self._with_new_cap(await self._async_dispatch(intent, upload), ops)
            finally:
                if ops.parent is None and isinstance(intent, Intent):
                    close_files(files_in(intent.form))
            return ops.result

    def actions_running(self) -> int:
        """How many calls of this registry run in this process now, also those whose request has ended.

        A call counts until its handler and its after-hooks have ended. One that an action makes counts too.
        """
        return self._dispatches

    async def join_actions(self, timeout: float) -> None:
        """Wait for the actions of this loop that still run, at most ``timeout`` seconds."""
        loop = asyncio.get_running_loop()
        tasks = [task for task in list(self._running) if task.get_loop() is loop]
        late = (await asyncio.wait(tasks, timeout=timeout))[1] if tasks else ()
        if late:
            logger.warning("shutdown does not wait any longer for %d running action(s)", len(late))

    dispatch_async = async_dispatch

    def _with_new_cap(self, result: Result, ops: ClientOps) -> Result:
        """``result``; refused values that used up a once-Cap bring a new one, for the corrected call.
        No other failure can be sent again then.

        After the hooks, so no log or trace has it.
        """
        result.meta.pop("once_cap", None)  # of a dispatch inside the action, for another control
        if ops.next_cap and result.error is not None:
            if result.error.code == "validation":
                result.meta["once_cap"] = ops.next_cap
            if result.error.retryable:  # the same call would be refused for its Cap
                result.error.retryable = False
        return result

    def _over_budget(self, intent: Intent, principal: Optional[Principal]) -> Optional[Result]:
        """Count the call for its visitor; the refusal if it is one too many."""
        client = _identity(_client_var)
        if self.action_limiter is None or client is None:
            return None
        visitor = visitor_key(principal, client)
        try:
            wait = self.action_limiter.wait(f"{visitor}:{intent.action}")
        except Exception:
            # Not let through: without the shared count nothing limits the caller.
            logger.exception("rate limiter failed; refusing action=%s", log_text(intent.action))
            return Result.failure("unavailable", "rate limiter unavailable", retryable=True)
        if not wait:
            return None
        _sec("rate_limited", action=intent.action, reason="rate limit", client=visitor)
        return Result.failure(
            "rate_limited",
            "Too many requests — slow down and retry",
            retryable=True,
            retry_after=math.ceil(wait),
        )

    def _resolve_principal(self) -> Optional[Principal]:
        override = _identity(_principal_override)
        if override is not None:
            return override
        return self._ask_resolver()

    def _ask_resolver(self) -> Optional[Principal]:
        if not self.auth_resolver:
            return None
        try:
            return self.auth_resolver(_identity(_request_var))
        except Exception as exc:
            logger.exception("auth_resolver failed")
            _sec(
                "auth_resolver_failed",
                action="",
                reason=type(exc).__name__,
            )
            # The caller sees this text: what the resolver said is for the log.
            raise AuthResolverFailed("auth_resolver failed") from exc

    def _still_the_same(self, principal: Optional[Principal]) -> Optional[Principal]:
        """The caller of an upload, asked for again: its bytes can take minutes.

        The one of now, so a role that is gone does not count. Refuses anybody else.
        """
        from ux_channel.host.regions import _principal_scope

        def who(caller: Optional[Principal]) -> dict[str, Any]:
            return {k: v for k, v in _principal_scope(caller).items() if k != "roles"}

        try:
            now = self._ask_resolver()
        except AuthResolverFailed as exc:
            raise ActionError("unauthorized", str(exc)) from exc
        if getattr(principal, "guest", False) and getattr(now, "guest", False):
            return principal  # a resolver may give a guest without a cookie a new id each time
        if who(now) != who(principal):
            raise ActionError("unauthorized", _SIGN_IN_CHANGED)
        return now

    def uploads_of(self, action: str) -> Optional[Uploads]:
        """The files that the action takes, if it takes any."""
        return self._action_meta.get(action, {}).get("uploads")

    def _check_files(self, intent: Intent, args: dict[str, Any], upload: Any) -> None:
        """Refuse what the action does not take, and put the files of a form in ``args``.

        Those of an ``upload`` come later. It gets the field and the names to show.
        """
        rule = self.uploads_of(intent.action)
        field = rule and rule.field
        if (rule is None and upload is not None) or files_in({k: v for k, v in args.items() if k != field}):
            raise ActionError("bad_request", "this action takes no file here")
        if rule is None:
            return
        sent = args.pop(rule.field, [])
        sent = sent if isinstance(sent, list) else [sent]
        if upload is not None:
            if sent:
                raise ActionError("bad_request", f"{rule.field} is for the uploaded files")
            if intent.idempotency_key:
                raise ActionError("bad_request", "an upload takes no idempotency_key; use a Cap for one use")
            upload.field, upload.names = rule.field, rule.check(upload.announced)
            return
        if rule.field in intent.args or not all(map(is_file, sent)):
            raise ActionError("validation", "Invalid input", fields={rule.field: ["must be a file"]})
        sent = [file for file in sent if file.filename or file.size]  # an empty field is one without a name
        names = rule.check((file.filename, file.size or 0) for file in sent)
        # Without its headers: the type there is what the visitor says.
        args[rule.field] = [type(f)(f.file, size=f.size, filename=name) for f, name in zip(sent, names)]

    def _prepare(
        self, intent: Intent | Mapping[str, Any], upload: Any = None
    ) -> tuple[
        Intent,
        dict[str, Any],
        Optional[Result],
        Optional[Principal],
        Optional[dict],
    ]:
        if not isinstance(intent, Intent):
            try:
                intent = Intent.from_dict(intent)
            except (ValueError, TypeError, KeyError) as exc:
                # malformed Intent — return structured failure (never raise to hosts)
                bad = Intent(action="?", args={})
                return (
                    bad,
                    {},
                    Result.failure("bad_request", f"invalid intent: {exc}"),
                    None,
                    None,
                )

        # The caller writes both, and every after-hook gets them: logs, stores, Redis.
        cut, most = _trace_api()._cut, _trace_api().MAX_NAME
        intent.request_id = plain_id(intent.request_id) or "req_" + _trace_api().new_trace_id()[3:]

        try:
            validate_action_name(intent.action)
        except ValueError as exc:
            intent.action = cut(intent.action, most)
            return (
                intent,
                {},
                Result.failure("bad_request", str(exc), action=intent.action, request_id=intent.request_id),
                None,
                None,
            )

        try:
            check_json_limits(intent.args or {})
            if intent.form:
                check_json_limits(intent.form)
        except JsonLimitError as exc:
            return (
                intent,
                {},
                Result.failure("bad_request", str(exc), action=intent.action, request_id=intent.request_id),
                None,
                None,
            )

        tr = _trace_api().get_tracer()
        tr.emit(
            _trace_api().FrameKind.INTENT_IN,
            f"intent {intent.action}",
            request_id=intent.request_id,
            action=intent.action,
            detail={
                "args": intent.args,
                "form_keys": list((intent.form or {}).keys()),
                "has_cap": bool(intent.cap),
                "target": intent.target,
                "idempotency_key": intent.idempotency_key,
            },
        )

        meta_base = {"action": intent.action, "request_id": intent.request_id}

        handler = self._actions.get(intent.action)
        if handler is None:
            return intent, {}, self._unknown_action(intent), None, None

        args = dict(intent.args)
        if intent.form:
            for k, v in intent.form.items():
                args.setdefault(k, v)

        try:
            principal = self._resolve_principal()
        except AuthResolverFailed as exc:
            return (
                intent,
                args,
                Result.failure(
                    "unauthorized",
                    str(exc),
                    **{k: v for k, v in meta_base.items() if v is not None},
                ),
                None,
                None,
            )
        # The principal comes only from dispatch(principal=) or auth_resolver.
        # Intent args are client data: no id, role or scope in them is identity.
        if principal is None and (
            args.get("roles") is not None or args.get("role") is not None
        ):
            # Emit so operators can see probes.
            _sec(
                "role_claim_ignored",
                action=intent.action,
                reason="roles in Intent.args are ignored; use auth_resolver / principal=",
            )
        if self.require_principal and principal is None:
            return (
                intent,
                args,
                Result.failure(
                    "unauthorized",
                    "authentication required — resolve principal or disable require_principal",
                    **{k: v for k, v in meta_base.items() if v is not None},
                ),
                None,
                None,
            )

        cap_data: Optional[dict] = None
        cap_present = bool(intent.cap)
        # present-cap-must-verify: a provided cap is never silently ignored,
        # even when require_cap=False (open action).
        if self.require_cap or cap_present:
            if not intent.cap:
                _sec("cap_fail", action=intent.action, reason="missing capability")
                tr.emit(
                    _trace_api().FrameKind.CAP_FAIL,
                    "missing capability",
                    request_id=intent.request_id,
                    action=intent.action,
                    ok=False,
                )
                return (
                    intent,
                    args,
                    Result.failure(
                        "unauthorized",
                        "missing capability — use ch.control(action).as_dict() "
                        "on the control (Channel.help('ux-dom-control'))",
                        **{k: v for k, v in meta_base.items() if v is not None},
                    ),
                    principal,
                    None,
                )
            verify_args = args if self.verify_form_in_cap else dict(intent.args)
            try:
                if self.verify_form_in_cap and (upload is not None or files_in(args)):
                    raise CapError(
                        "a Cap cannot cover an uploaded file (verify_form_in_cap=True): send the "
                        "file to a route of its own, or set verify_form_in_cap=False and check "
                        "the form fields in the handler"
                    )
                verify_kw: dict[str, Any] = {
                    "expected_sub": self._cap_expected_sub(principal),
                    # Consumed right before the handler. Burning the nonce here
                    # makes the retry of a refused call look like a replay.
                    "consume_once": False,
                }
                if not self.uses_cap_host():
                    verify_kw["nonce_store"] = self.nonce_store
                elif intent.idempotency_key or may_wait(self._once_store()):
                    # A retry brings back its spent once-Cap. It gets the stored
                    # Result, or is refused when the Cap is consumed. And this may
                    # run on an event loop, which must not wait for the store.
                    verify_kw["check_once"] = False
                late: Optional[CapExpired] = None
                try:
                    cap_data = self._caps.verify(
                        intent.cap,
                        intent.action,
                        verify_args,
                        **verify_kw,
                    )
                except CapExpired as exc:
                    cap_data, late = exc.claims, exc
                page = (cap_data.get("extra") or {}).get("page")
                intent.page = page if isinstance(page, str) else None
                # A subject-bound Cap runs only for the authenticated principal
                # it names (cek-host claims "subject", classic CapService "sub").
                subject = cap_subject(cap_data)
                if subject is not None:
                    if principal is None:
                        raise CapError("capability subject requires an authenticated principal")
                    # A blank subject names nobody, so no principal matches it.
                    if not subject.strip() or principal.id != subject:
                        raise CapError("subject bind mismatch")
                if late is not None:
                    raise late
                tr.emit(
                    _trace_api().FrameKind.CAP_OK,
                    "capability verified",
                    request_id=intent.request_id,
                    action=intent.action,
                    detail={"sub": subject, "once": cap_data.get("once")},
                )
            except CapError as exc:
                _sec("cap_fail", action=getattr(intent, "action", ""), reason=str(exc))
                tr.emit(
                    _trace_api().FrameKind.CAP_FAIL,
                    str(exc),
                    request_id=intent.request_id,
                    action=intent.action,
                    ok=False,
                )
                refused = _cap_refusal(exc)
                return (
                    intent,
                    args,
                    Result.failure(
                        refused.code,
                        refused.message,
                        details=refused.details,
                        **{k: v for k, v in meta_base.items() if v is not None},
                    ),
                    principal,
                    None,
                )

        if (
            cap_data
            and cap_data.get("once")
            and not self.uses_cap_host()
        ):
            jti = str(cap_data.get("jti") or "").strip()
            nonce = self.nonce_store
            if nonce is None:
                nonce = getattr(self._caps, "nonce_store", None)
            if not jti:
                return (
                    intent,
                    args,
                    Result.failure(
                        "unauthorized",
                        "once capability missing jti",
                        **{k: v for k, v in meta_base.items() if v is not None},
                    ),
                    principal,
                    None,
                )
            if nonce is None:
                return (
                    intent,
                    args,
                    Result.failure(
                        "unauthorized",
                        "once capability requires nonce_store "
                        "(configure MemoryNonceStore or RedisNonceStore)",
                        **{k: v for k, v in meta_base.items() if v is not None},
                    ),
                    principal,
                    None,
                )

        refusal = self._policy_refusal(intent, principal, cap_data)
        if refusal is not None:
            return intent, args, refusal, principal, None

        try:
            self._check_files(intent, args, upload)
        except ActionError as exc:
            return intent, args, _call_encode_result(exc, renderer=self._renderer, meta=meta_base), principal, None

        # before-hooks run in _dispatch_sync / _async_dispatch (sync vs await)
        return intent, args, None, principal, cap_data

    def _unknown_action(self, intent: Intent) -> Result:
        _trace_api().get_tracer().emit(
            _trace_api().FrameKind.HANDLER_ERROR,
            f"unknown action: {intent.action}",
            request_id=intent.request_id,
            action=intent.action,
            ok=False,
        )
        return Result.failure(
            "not_found",
            f"unknown action: {intent.action}",
            action=intent.action,
            request_id=intent.request_id,
        )

    def _finalize(
        self,
        intent: Intent,
        result: Result,
        t0: float,
        slot: Optional[_IdemSlot] = None,
        handler_ran: bool = False,
    ) -> Result:
        tid = self._stamp_meta(intent, result, t0)
        renewable = _expired(result) and not handler_ran  # before a hook can change it
        cancelled = None  # raised once the other hooks have run and the Result is stored
        for hook in self.hooks.after:
            refusal = _refusal_snapshot(result)
            try:
                out = hook(intent, result)
            except (Exception, asyncio.CancelledError) as exc:
                out = _hook_failed(intent, hook)
                if isinstance(exc, asyncio.CancelledError):
                    cancelled = exc
            if inspect.isawaitable(out):
                close = getattr(out, "close", None)
                if callable(close):
                    close()
                raise AsyncDispatchRequired(
                    "async after-hook requires await registry.async_dispatch "
                    f"({getattr(hook, '__name__', type(hook).__name__)})"
                )
            result = self._after_hook_result(intent, hook, result, out, refusal)
        if not renewable:
            result = _not_renewable(result)
        result = self._seal(intent, result, tid, slot, handler_ran)
        if cancelled is not None:
            raise cancelled
        return result

    async def _finish(
        self,
        intent: Intent,
        result: Result,
        t0: float,
        slot: Optional[_IdemSlot] = None,
        handler_ran: bool = False,
        refused: bool = False,
    ) -> Result:
        """``_finalize`` for ``async_dispatch``. Call it through ``_finalize_async``."""
        tid = self._stamp_meta(intent, result, t0)
        renewable = _expired(result) and not handler_ran  # before a hook can change it
        cancelled = None  # raised once the other hooks have run and the Result is stored
        for hook in self.hooks.after:
            refusal = _refusal_snapshot(result)
            # ``_ux_store``: what our own hooks write to.
            try:
                out = await off_loop([getattr(hook, "_ux_store", None)], hook, intent, result, refused=refused)
                if inspect.isawaitable(out):
                    out = await out
            except (Exception, asyncio.CancelledError) as exc:
                out = _hook_failed(intent, hook)
                if isinstance(exc, asyncio.CancelledError):
                    cancelled = exc
            result = self._after_hook_result(intent, hook, result, out, refusal)
        if not renewable:
            result = _not_renewable(result)
        over = self._over_limits(intent, result, handler_ran)
        if over is None and slot and handler_ran:
            await off_loop([self.idempotency_store], self._idem_store, intent, result, slot, handler_ran)
        if cancelled is not None:
            raise cancelled
        return self._outbound(intent, result, tid) if over is None else over

    def _stamp_meta(self, intent: Intent, result: Result, t0: float) -> Any:
        result.meta.setdefault("action", intent.action)
        if intent.request_id:
            result.meta.setdefault("request_id", intent.request_id)
        result.meta["duration_ms"] = round((time.perf_counter() - t0) * 1000, 3)
        from ux_channel._version import __version__ as _ver
        result.meta.setdefault("runtime", _ver)
        return result.meta.get("trace_id")

    def _after_hook_result(
        self,
        intent: Intent,
        hook: AfterHook,
        result: Result,
        out: Any,
        refusal: Optional[Result],
    ) -> Result:
        """The hook's Result, unless it is not a Result or it flips a failure to ok.

        ``refusal`` is the failure as it was before this hook. A hook may
        decorate it but cannot turn it into ok=True: once refused, a request
        stays refused through the rest of the chain.
        """
        # After-hooks must return a Result. None / wrong type used to
        # replace the real Result and crash in enforce_result_limits
        # ("NoneType has no attribute ops"). Keep prior Result instead.
        if out is not None and not isinstance(out, Result):
            logger.warning(
                "after_hook_ignored action=%s hook=%s returned %s (expected Result)",
                log_text(intent.action),
                getattr(hook, "__name__", repr(hook)),
                type(out).__name__,
            )
            out = None
        if out is None:
            out = result
        if refusal is not None and out.ok:
            hook_name = getattr(hook, "__name__", repr(hook))
            logger.warning(
                "after_hook_refusal_kept action=%s hook=%s turned %s into ok",
                log_text(intent.action),
                hook_name,
                refusal.error.code if refusal.error else "a failure",
            )
            _sec(
                "after_hook_refusal_kept",
                action=intent.action,
                reason=f"after-hook {hook_name} cannot turn a failed Result into ok",
            )
            return refusal
        return out

    def _seal(
        self,
        intent: Intent,
        result: Result,
        tid: Any,
        slot: Optional[_IdemSlot],
        handler_ran: bool,
    ) -> Result:
        """Limits, idempotency store, outbound op filter and trace, after the hooks."""
        refusal = self._over_limits(intent, result, handler_ran)
        if refusal is not None:
            return refusal
        self._idem_store(intent, result, slot, handler_ran)
        return self._outbound(intent, result, tid)

    def _enforce_limits(self, result: Result) -> None:
        enforce_result_limits(
            result,
            max_html_bytes=self.max_html_bytes,
            max_ops=self.max_ops,
            max_result_bytes=self.max_result_bytes,
        )

    def _leave_out(self, result: Result, code: str) -> None:
        """Take out of a Result what cannot be sent: the paints, else all but the ops that leave the page."""
        for keep in (_without_paints, _only_leaving):
            try:
                less = _done_not_shown(code, result.meta, map_ops(result.ops, keep))
                self._enforce_limits(less)
                break
            except Exception:  # noqa: BLE001 - too large, or nobody could check it
                continue
        else:
            known = ("action", "request_id", "duration_ms", "runtime", "trace_id")
            less = _done_not_shown(code, {k: result.meta[k] for k in known if k in result.meta})
        result.ops, result.meta = less.ops, less.meta

    def _over_limits(self, intent: Intent, result: Result, handler_ran: bool) -> Optional[Result]:
        """The refusal of a Result that cannot be sent. After an action that succeeded there is none."""
        done = handler_ran and result.ok
        try:
            self._enforce_limits(result)
        except LimitExceeded as exc:
            logger.error("payload_too_large action=%s err=%s", log_text(intent.action), exc)
            _trace_api().get_tracer().emit(
                _trace_api().FrameKind.LIMIT,
                f"payload_too_large: {exc}",
                request_id=intent.request_id,
                action=intent.action,
                ok=done,
            )
            if done:
                self._leave_out(result, "payload_too_large")
                return None
            from ux_channel.protocol.error_map import ensure_error_meta

            return ensure_error_meta(
                Result.failure(
                    "payload_too_large",
                    "response too large",
                    action=intent.action,
                    request_id=intent.request_id,
                )
            )
        except Exception as exc:  # noqa: BLE001 - no ops, or no JSON: nobody could check them
            logger.error("bad_ops action=%s err=%s", log_text(intent.action), exc)
            if done:
                self._leave_out(result, "encode_error")
                return None
            from ux_channel.protocol.error_map import ensure_error_meta

            return ensure_error_meta(
                Result.failure("internal", "internal error", action=intent.action, request_id=intent.request_id)
            )
        return None

    def _idem_store(
        self, intent: Intent, result: Result, slot: Optional[_IdemSlot], handler_ran: bool
    ) -> None:
        # Store only a Result the handler produced. A replay hit is already
        # stored; a refusal or before-hook short-circuit never ran it. The flag
        # is a dispatch local, so an after-hook cannot change it.
        if slot and result.ok and handler_ran:
            for _ in range(2):  # once more, for a connection that broke meanwhile
                try:
                    self.idempotency_store.set(
                        slot.key,
                        {"fingerprint": slot.fingerprint, "result": result.to_dict()},
                        ttl_s=3600,
                        token=slot.token,
                    )
                    break
                except Exception:
                    logger.exception("idempotency store failed after action=%s ran", intent.action)

    def _outbound(self, intent: Intent, result: Result, tid: Any) -> Result:
        # Href check and strict morph/swap/toast strip. Same function as
        # PushBus.publish, including ops nested in seq / timer.set / invoke.
        hosts = ()
        cfg = getattr(self, "config", None)
        if cfg is not None:
            hosts = tuple(getattr(cfg, "navigate_allowed_hosts", ()) or ())
        policy = "strict"
        if cfg is not None:
            raw_policy = getattr(cfg, "morph_html_policy", None)
            if raw_policy is None:
                policy = "strict"
            elif raw_policy not in ("off", "strict"):
                raise ValueError('morph_html_policy must be "off" or "strict"')
            else:
                policy = str(raw_policy)
        result.ops = filter_outbound_ops(
            result.ops,
            policy=policy,
            allowed_hosts=hosts,
            origin_host=_bound_origin_host(_identity(_request_var)),
        )

        tr = _trace_api().get_tracer()
        if tr.enabled:
            tr.record_result_ops(
                result,
                request_id=intent.request_id,
                action=intent.action,
                trace_id=tid if isinstance(tid, str) else None,
            )
            tr.emit(
                _trace_api().FrameKind.RESULT_OUT,
                f"result ok={result.ok} ops={len(result.ops)}",
                request_id=intent.request_id,
                action=intent.action,
                duration_ms=result.meta.get("duration_ms"),
                ok=result.ok,
                detail={
                    "error": result.error.to_dict() if result.error else None,
                    "op_kinds": [o.get("op") for o in result.ops if isinstance(o, dict)],
                },
                trace_id=tid if isinstance(tid, str) else None,
            )
        from ux_channel.protocol.error_map import ensure_error_meta

        return ensure_error_meta(result)

    def _encode(
        self, value: Any, intent: Intent, meta: dict[str, Any], slot: Optional[_IdemSlot], ran: list[str]
    ) -> Result:
        """Encode what the handler returned, and keep the claim unless it says that it failed.

        Whatever goes wrong from here on, a repeat must not run the work again, and the
        answer says that the work is done.
        """
        if slot:
            slot.done = True
        meta = {k: v for k, v in meta.items() if v is not None}
        try:
            result = _call_encode_result(
                value, renderer=self._renderer, default_target=intent.target, meta=meta
            )
        except Exception:  # noqa: BLE001
            logger.exception("encode_error action=%s", log_text(intent.action))
            if ran[:1] != ["ok"] or (isinstance(value, Mapping) and not value.get("ok", True)):
                return Result.failure("encode_error", "internal error", **meta)
            return _done_not_shown("encode_error", meta)
        if result.error is not None and result.error.code == "render_error" and "refresh_errors" in result.meta:
            # Of ``refresh``, after the work. Without the list it is the action's own failure.
            logger.error("render_error action=%s err=%s", log_text(intent.action), log_text(result.error.message, 500))
            result = _done_not_shown("render_error", result.meta, result.ops)
        if slot:
            slot.done = result.ok
        if ran:  # a mapping can say so too, which ``_status`` does not read
            ran[0] = "ok" if result.ok else "failed"
        return result

    def _build_ctx(
        self,
        intent: Intent,
        principal: Optional[Principal],
        t0: float,
        cap_data: Optional[Mapping[str, Any]] = None,
    ) -> ActionContext:
        ctx = ActionContext(
            request_id=intent.request_id or "",
            action=intent.action,
            principal=principal,
            idempotency_key=intent.idempotency_key,
            request=_identity(_request_var),
            verified=VerifiedContext.from_claims(cap_data) if cap_data else None,
        )
        self._start_clock(ctx)
        return ctx

    def _start_clock(self, ctx: ActionContext) -> None:
        """The time limit of the action starts now. Again after a wait for its turn, which does not count."""
        if self.action_timeout_s and self.action_timeout_s > 0:
            ctx.deadline_monotonic = time.monotonic() + self.action_timeout_s

    def _bind_args(
        self,
        handler: ActionHandler,
        args: Mapping[str, Any],
        ctx: Optional[ActionContext] = None,
    ) -> dict[str, Any]:
        checked = self._signatures.get(ctx.action) if ctx is not None else None
        if checked and checked[0] is handler:  # it can be replaced during a dispatch
            _, sig, server = checked
        else:
            sig = action_signature(handler)
            server = server_params(sig)
        if (ctx is None or ctx.principal is None) and any(
            kind is Principal and sig.parameters[name].default is inspect.Parameter.empty
            for name, kind in server.items()
        ):
            # Before any argument: a guest does not learn which ones there are.
            raise ActionError("unauthorized", "Please sign in")
        accepts_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        bound: dict[str, Any] = {}
        for name, param in sig.parameters.items():
            if name in server:
                # Never bound from args: a client-sent "principal" is not one.
                # A RegionContext is made further in, by RegionBook.command.
                value = {ActionContext: ctx, Principal: ctx and ctx.principal}.get(server[name])
                if value is not None:
                    bound[name] = value
                continue
            if name in args:
                bound[name] = args[name]
            elif param.default is not inspect.Parameter.empty:
                continue
            elif param.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                continue
            else:
                raise ActionError("bad_request", f"invalid action arguments: missing required argument: {name}")
        if not accepts_var_kw and (unknown := args.keys() - sig.parameters.keys()):
            logger.debug("action %s has no parameter for %.500a", ctx and ctx.action, list(unknown))
        if accepts_var_kw:
            for k, v in args.items():
                if k not in server and k not in ("ctx", "principal"):
                    bound.setdefault(k, v)
            # region wrappers expect principal in kwargs
            if ctx is not None and ctx.principal is not None:
                bound["principal"] = ctx.principal
        try:
            sig.bind_partial(**bound)  # a RegionContext is still missing
        except TypeError as exc:
            raise ActionError("bad_request", f"invalid action arguments: {exc}") from exc
        unfit: dict[str, list[str]] = {}
        for name, param in sig.parameters.items():
            if name in server or name not in bound or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            ann = param.annotation if param.default is not None else Optional[param.annotation]
            try:
                bound[name] = fit(bound[name], ann)
            except ValueError as exc:
                unfit[name] = [str(exc)]
        if unfit:
            raise ActionError("validation", "Invalid input", fields=unfit)
        owner, precheck = getattr(handler, "_precheck", (None, None))  # pydantic_action
        if owner is handler:
            precheck(bound)
        return bound

    def _run_before_hooks_sync(
        self,
        intent: Intent,
        args: dict[str, Any],
        principal: Optional[Principal],
        cap_data: Optional[dict],
    ) -> Optional[Result]:
        tr = _trace_api().get_tracer()
        for hook in self.hooks.before:
            early = hook(intent, args)
            if inspect.isawaitable(early):
                close = getattr(early, "close", None)
                if callable(close):
                    close()
                raise AsyncDispatchRequired(
                    "async before-hook requires await registry.async_dispatch "
                    f"({getattr(hook, '__name__', type(hook).__name__)})"
                )
            if early is not None:
                if not isinstance(early, Result):
                    raise TypeError(
                        f"before-hook must return Result or None, got {type(early).__name__}"
                    )
                tr.emit(
                    _trace_api().FrameKind.HOOK_SHORT,
                    f"before-hook short-circuit {type(hook).__name__}",
                    request_id=intent.request_id,
                    action=intent.action,
                    ok=getattr(early, "ok", None),
                )
                return early
        return None

    async def _run_before_hooks_async(
        self,
        intent: Intent,
        args: dict[str, Any],
        principal: Optional[Principal],
        cap_data: Optional[dict],
    ) -> Optional[Result]:
        tr = _trace_api().get_tracer()
        for hook in self.hooks.before:
            early = hook(intent, args)
            if inspect.isawaitable(early):
                early = await early
            if early is not None:
                if not isinstance(early, Result):
                    raise TypeError(
                        f"before-hook must return Result or None, got {type(early).__name__}"
                    )
                tr.emit(
                    _trace_api().FrameKind.HOOK_SHORT,
                    f"before-hook short-circuit {type(hook).__name__}",
                    request_id=intent.request_id,
                    action=intent.action,
                    ok=getattr(early, "ok", None),
                )
                return early
        return None


    def _audited(self, action: str) -> bool:
        return any(p.audit for p in self.policies.get(action))

    def _audit(self, action: str, principal: Optional[Principal], status: str) -> None:
        """Record a call whose handler started, and how it ended.

        Dispatch does this last, after the Result is stored and the slot is
        released, so a slow sink cannot make a retry run the action again.
        """
        from ux_channel.host.regions import _principal_scope

        def detail() -> dict[str, Any]:
            scope = _principal_scope(principal)
            return {"status": status, "tenant_id": scope.get("tenant_id"), "roles": scope.get("roles")}

        # The action ran, so its outcome stands. A cancel of the caller is
        # delivered at an await, never here, so this one is the sink's own.
        with contextlib.suppress(Exception, asyncio.CancelledError):
            # The id may name one sign-in of a user: the record is about the user.
            actor = getattr(principal, "id", None)
            claims = getattr(principal, "claims", None) or {}
            self.emit_audit(action, claims.get("user_id") or actor, detail)

    def emit_audit(self, action: str, actor: Any, detail: Callable[[], Mapping[str, Any]]) -> Any:
        """Write one record to ``audit_log``; report one that is lost, and raise."""
        try:
            out = self.audit_log.emit(action, actor=actor, **detail())
            if inspect.isawaitable(out):
                if inspect.iscoroutine(out):
                    out.close()
                raise TypeError("emit() returned an awaitable, which nothing awaits")
            return out
        except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
            logger.exception("audit_failed action=%s actor=%s", log_text(action), log_text(actor))
            _sec("audit_failed", action=action, principal=actor, reason=type(exc).__name__)
            raise

    def _call_sync_handler(
        self,
        handler: ActionHandler,
        bound: dict[str, Any],
        ran: list[str],
        claim: Callable[[], None],
    ) -> Any:
        """Run a sync handler to its end; never drop awaitables silently."""
        # In a copy: the next call in this thread can be of another visitor.
        value = contextvars.copy_context().run(self._run_sync_handler, handler, bound, ran, claim)
        if inspect.isawaitable(value):
            raise AsyncDispatchRequired(
                "handler returned an awaitable; use await registry.async_dispatch(...) "
                "(sync dispatch does not run an event loop)"
            )
        return value

    async def _await_with_timeout(self, value: Any) -> Any:
        if self.action_timeout_s and self.action_timeout_s > 0:
            return await asyncio.wait_for(value, timeout=self.action_timeout_s)
        return await value

    def _policy_refusal(
        self, intent: Intent, principal: Optional[Principal], cap_data: Optional[dict]
    ) -> Optional[Result]:
        refusal = self.policies.refusal(intent.action, principal, cap_data)
        if refusal is not None:
            _sec("policy_deny", action=intent.action, reason=refusal.error.message)
        return refusal

    def _cap_expected_sub(self, principal: Optional[Principal]) -> Optional[str]:
        """Caller id the verifier checks a Cap subject against.

        The cek-runtime Host checks the subject of every subject-bound Cap, so
        it always gets the caller. Classic CapService gets it only on
        ``bind_cap_to_principal``, which then also refuses a Cap with no
        subject; ``_prepare`` checks a classic Cap's subject either way.
        """
        if principal is None:
            return None
        if self.uses_cap_host() or getattr(
            self.config, "bind_cap_to_principal", False
        ):
            return principal.id
        return None

    def _once_store(self) -> Any:
        """What ``_consume_presented_once`` writes to; None is the memory of the Host."""
        return getattr(self._caps, "_once", None) if self.uses_cap_host() else self.nonce_store

    def _consume_presented_once(
        self,
        intent: Intent,
        args: dict[str, Any],
        principal: Optional[Principal],
        cap_data: Optional[dict],
    ) -> None:
        """Burn a once-cap, or raise. Call only when nothing but the action itself can refuse."""
        if not cap_data or not cap_data.get("once") or not intent.cap:
            return
        verify_args = args if self.verify_form_in_cap else dict(intent.args)
        try:
            verify_kw: dict[str, Any] = {
                "expected_sub": self._cap_expected_sub(principal),
                "consume_once": True,
            }
            if not self.uses_cap_host():
                verify_kw["nonce_store"] = self.nonce_store
            claims = self._caps.verify(intent.cap, intent.action, verify_args, **verify_kw)
        except CapError as exc:
            _sec("cap_fail", action=intent.action, reason=str(exc))
            raise _cap_refusal(exc) from exc
        # Signed now: the handler may change the args. It ends when the old one would, so
        # refusals in a row never make it last longer.
        same = {k: claims.get(k) for k in ("sub", "scopes", "extra", "not_after")}
        _client_ops.get().next_cap = self.mint(intent.action, verify_args, once=True, **same)

    def _idem_release(self, slot: _IdemSlot) -> None:
        """Release only the reservation this dispatch holds."""
        try:
            self.idempotency_store.release(slot.key, slot.token)
        except _RedisStoreError:
            logger.exception("idempotency release failed")

    def _idem_begin(
        self,
        intent: Intent,
        principal: Optional[Principal],
        cap_data: Optional[dict],
    ) -> tuple[Optional[Result], Optional[_IdemSlot]]:
        """Reserve an idempotency slot before the handler.

        Returns ``(stop_result, slot)``. The slot stays a local of
        this dispatch. It is not stored in a context var, so a nested
        dispatch of the same key cannot release the parent slot.

        The slot belongs to one caller and one action, so nobody else can
        read it or learn that it exists. The caller is the principal, by its
        id and ``*_id`` claims (its tenant). Without one it is whoever holds
        this very Cap. A stored Result is replayed only to the same request
        with the same claims, so a tenant claim of another name is a conflict.
        """
        store = self.idempotency_store
        if not intent.idempotency_key or store is None:
            return None, None
        by_cap = bool(intent.cap) and intent.idempotency_key == cap_key(intent.cap)
        if by_cap and not (cap_data or {}).get("once"):
            return None, None  # each click on a reusable Cap is a call of its own
        from ux_channel.devtools.enterprise import roles_of
        from ux_channel.host.regions import _principal_scope

        caller = _principal_scope(principal)
        caller.pop("roles", None)  # in the fingerprint: a role change is no new caller
        key = _digest([caller or intent.cap, intent.action, intent.idempotency_key])
        known = caller and not getattr(principal, "guest", False)
        key = f"{_digest(caller) if known else GUESTS}:{key}"
        claims = getattr(principal, "claims", None) or {}
        cap = cap_data or {}
        fingerprint = _digest(
            [
                intent.args,
                intent.form,
                intent.target,
                sorted(roles_of(principal)),
                sorted(map(str, getattr(principal, "scopes", ()))),
                # roles_of already has the roles, in a fixed order
                {k: v for k, v in claims.items() if k != "roles" and k not in _PER_TOKEN_CLAIMS},
                cap.get("extra"),
                sorted(map(str, cap.get("scopes") or ())),
            ]
        )
        meta = {
            k: v
            for k, v in {"action": intent.action, "request_id": intent.request_id}.items()
            if v is not None
        }
        try:
            claimed = store.claim(key)
        except IdempotencyCapacityError as exc:
            return (
                Result.failure(
                    "unavailable",
                    exc.reason,
                    retryable=True,
                    **meta,
                ),
                None,
            )
        except _RedisStoreError:
            logger.exception("idempotency store failed")
            return (
                Result.failure(
                    "unavailable",
                    "idempotency store failed",
                    retryable=True,
                    **meta,
                ),
                None,
            )
        status, body, token = claimed
        if status == "hit":
            if body["fingerprint"] != fingerprint:
                return (
                    Result.failure(
                        "conflict",
                        "this was sent before and went through; the new values were not used"
                        if by_cap
                        else "idempotency key was used for a different request",
                        **meta,
                    ),
                    None,
                )
            _trace_api().get_tracer().emit(
                _trace_api().FrameKind.CUSTOM,
                "idempotency hit",
                request_id=intent.request_id,
                action=intent.action,
                ok=True,
            )
            return Result.from_dict(body["result"]), None
        if status == "pending":
            return (
                Result.failure(
                    "unavailable",
                    "still working; if this lasts, the action may have run"
                    if by_cap
                    else "idempotency key in progress; if this lasts, the action may have run",
                    retryable=True,
                    **meta,
                ),
                None,
            )
        return None, _IdemSlot(key, fingerprint, token)

    def _admit_after_hooks(
        self,
        intent: Intent,
        args: dict[str, Any],
        principal: Optional[Principal],
        cap_data: Optional[dict],
        early: Optional[Result],
    ) -> tuple[Optional[Result], Optional[_IdemSlot]]:
        """Before-hooks, then policy, then idempotency reserve.

        The arguments come next, and a once-Cap is spent last, right before the
        handler: a refused call can be corrected and sent again.
        """
        if early is not None:
            if early.ok:  # the hook answered in place of the action
                try:
                    self._consume_presented_once(intent, args, principal, cap_data)
                except ActionError as exc:
                    meta = {"action": intent.action, "request_id": intent.request_id}
                    return _call_encode_result(exc, renderer=self._renderer, meta=meta), None
            return _not_renewable(early), None
        # Again: a before-hook may have waited while the action got a stricter policy.
        refusal = self._policy_refusal(intent, principal, cap_data)
        if refusal is not None:
            return refusal, None
        return self._idem_begin(intent, principal, cap_data)

    def _wait_alone(self, cap_data: Optional[dict]) -> Optional[str]:
        """Note that a call with this once-Cap goes to wait for its turn.

        Raises for a second one: only one of them can run. The caller takes the
        returned key out of ``_waiting`` when its call ends.
        """
        if not cap_data or not cap_data.get("once"):
            return None
        mine, jti = object(), str(cap_data["jti"])
        if self._waiting.setdefault(jti, mine) is not mine:
            raise ActionError("unavailable", "a call with this capability is in progress", retryable=True)
        return jti

    def _join_turn(self, handler: ActionHandler, principal: Optional[Principal], action: str) -> tuple[Optional[Turn], float]:
        """A place in the handler's line, None if it needs none, and how long to wait there."""
        if not (key := _turn_key(handler)):
            return None, 0.0
        if not hasattr(handler, "_ux_owner"):
            return self._turns.join(key, action), float(self.sync_lock_timeout_s)
        # A call without a client is the app's own, as for the rate limit.
        client = _identity(_client_var)
        who = None if client is None else visitor_key(principal, client)
        most = None if client is None else COMPONENT_MOST_WAITING
        try:
            return self._turns.join(key, action, who, most), float(self.component_wait_s)
        except TurnTimeout:
            raise self._busy(handler, action, "too many wait") from None

    def _busy(self, handler: ActionHandler, action: str, why: str) -> SyncLockTimeout:
        """The error of a call that did not get its turn. The log names both sides of two components that wait for each other."""
        key = _turn_key(handler)
        logger.warning(
            "action_busy action=%s why=%s running=%s called_from=%s",
            log_text(action), why, log_text(self._turns.runs(key)) or "-", log_text(",".join(t.action for t in held())) or "-",
        )
        if not hasattr(handler, "_ux_owner"):
            return SyncLockTimeout(f"sync handler lock timed out: {why}")
        mine = len(key) > 1
        return SyncLockTimeout(
            "Still busy with your last click. Try again." if mine else "Others are using this right now. Try again."
        )

    def _take_turn(self, handler: ActionHandler, principal: Optional[Principal], action: str) -> Optional[Turn]:
        turn, limit_s = self._join_turn(handler, principal, action)
        if turn is not None:
            try:
                self._turns.wait(turn, limit_s)
            except TurnTimeout:
                raise self._busy(handler, action, f"waited {limit_s:g}s") from None
        return turn

    async def _take_turn_async(self, handler: ActionHandler, principal: Optional[Principal], action: str) -> Optional[Turn]:
        turn, limit_s = self._join_turn(handler, principal, action)
        if turn is not None:
            try:
                await self._turns.wait_async(turn, limit_s)
            except TurnTimeout:
                raise self._busy(handler, action, f"waited {limit_s:g}s") from None
        return turn

    def _run_sync_handler(
        self,
        handler: ActionHandler,
        bound: dict[str, Any],
        ran: list[str],
        claim: Callable[[], None],
    ) -> Any:
        """Run one sync handler. Its call has the turn already.

        ``claim`` spends a once-Cap or raises. A call that never gets its turn never
        started, and keeps its Cap.

        Appends to ``ran`` how the handler ended, also when dispatch has given
        up on it: a call that ran late still gets its audit record. The painting
        of ``RegionBook.command`` comes after that, so its error is not the handler's.
        """
        whole, body = getattr(handler, "_ux_body", (None, None))
        claim()
        try:
            value = (body if whole is handler else handler)(**bound)
        except BaseException as exc:
            ran.append(_status(exc))
            raise
        if not inspect.isawaitable(value):
            ran.append(_status(value))
        return _painted(value) if isinstance(value, Later) else value

    def _dispatch_sync(self, intent_in: Intent | Mapping[str, Any]) -> Result:
        t0 = time.perf_counter()
        intent, args, early, principal, _cap = self._prepare(intent_in)
        if early is not None:
            return self._finalize(intent, early, t0)

        # An auth_resolver principal must be visible to auth wraps / RegionBook
        # (they read ContextVar; principal= on dispatch already set it).
        resolver_token = None
        verified_token = None
        slot: Optional[_IdemSlot] = None
        waiting: Optional[str] = None
        ran: list[str] = []
        bulkhead: Any = None  # while this call has a slot in it
        if principal is not None and _identity(_principal_override) is None:
            resolver_token = _bind_identity(_principal_override, principal)
        try:
            if self._bulkhead is not None:
                early = self._bulkhead.refuse(intent)
                bulkhead = self._bulkhead if early is None else None
            early = early or self._over_budget(intent, principal) or self._run_before_hooks_sync(
                intent, args, principal, _cap
            )
            # Before its policy is checked: a new handler never runs on the old policy.
            handler = self._actions.get(intent.action)
            audited = self._audited(intent.action)
            if handler is None and early is None:
                return self._finalize(intent, self._unknown_action(intent), t0)
            stop, slot = self._admit_after_hooks(
                intent, args, principal, _cap, early
            )
            if stop is not None:
                return self._finalize(intent, stop, t0, slot=slot)

            meta = {"action": intent.action, "request_id": intent.request_id}
            ctx = self._build_ctx(intent, principal, t0, _cap)
            verified_token = _verified.set((_client_ops.get(), ctx.verified))

            try:
                bound = self._bind_args(handler, args, ctx)
                if inspect.iscoroutinefunction(handler):
                    raise AsyncDispatchRequired(
                        f"action {intent.action!r} is async; use await registry.async_dispatch(...) "
                        "(sync dispatch does not run an event loop)"
                    )
                claim = functools.partial(self._consume_presented_once, intent, args, principal, _cap)
                waiting = self._wait_alone(_cap)
                turn = self._take_turn(handler, principal, intent.action)
                self._start_clock(ctx)
                try:
                    value = self._call_sync_handler(handler, bound, ran, claim)
                finally:
                    self._turns.leave(turn)
                if ctx.remaining_s() == 0:  # it has ended, so the caller gets what really happened
                    logger.warning("action_late action=%s limit_s=%g", log_text(intent.action), self.action_timeout_s)
            except asyncio.CancelledError:
                self._finalize(intent, _cancelled(intent), t0)
                raise
            except ActionError as exc:
                result = _call_encode_result(exc, renderer=self._renderer, meta=meta)
                if not isinstance(exc, _CapRefused):
                    result = _not_renewable(result)
                return self._finalize(intent, result, t0, slot=slot)
            except AsyncDispatchRequired:
                raise
            except SyncLockTimeout as exc:
                return self._finalize(
                    intent,
                    Result.failure(
                        "timeout",
                        str(exc),
                        retryable=True,
                        **{k: v for k, v in meta.items() if v is not None},
                    ),
                    t0,
                )
            except TimeoutError:
                logger.error("action_timeout action=%s", intent.action)
                return self._finalize(intent, _stopped(meta), t0)
            except Exception:  # noqa: BLE001
                logger.exception("action_internal action=%s", intent.action)
                return self._finalize(
                    intent,
                    Result.failure(
                        "internal",
                        "internal error",
                        **{k: v for k, v in meta.items() if v is not None},
                    ),
                    t0,
                )

            return self._finalize(
                intent,
                _with_client_ops(self._encode(value, intent, meta, slot, ran)),
                t0,
                slot=slot,
                handler_ran=True,
            )
        finally:
            if bulkhead is not None:
                bulkhead.release()
            self._waiting.pop(waiting, None)
            if _may_run_again(slot, ran):
                self._idem_release(slot)
            if resolver_token is not None:
                _principal_override.reset(resolver_token)
            if verified_token is not None:
                _verified.reset(verified_token)
            if ran and audited:
                self._audit(meta["action"], principal, ran[0])

    async def _sync_result_after_cancel(
        self,
        work: "asyncio.Future[Any]",
        intent: Intent,
        meta: dict[str, Any],
        slot: Optional[_IdemSlot],
        ran: list[str],
    ) -> Optional[Result]:
        """The Result of a worker that ran on after the cancel; None if it did not succeed."""
        try:
            value = await join_through_cancel(work)
            if inspect.isawaitable(value):
                value = await _recorded(value, ran)
            return self._encode(value, intent, meta, slot, ran)
        except asyncio.CancelledError:
            return None
        except Exception:
            logger.exception("worker after cancel action=%s", intent.action)
            return None

    async def _finalize_async(
        self,
        intent: Intent,
        result: Result,
        t0: float,
        slot: Optional[_IdemSlot] = None,
        handler_ran: bool = False,
        refused: bool = False,
    ) -> Result:
        """Finalize a Result even if this task is cancelled meanwhile.

        After-hooks await between the handler and the idempotency store. A
        cancel there would skip the later hooks and free the slot, and a retry
        would run the handler again. The caller still gets ``CancelledError``.
        """
        fin = asyncio.create_task(self._finish(intent, result, t0, slot, handler_ran, refused))
        try:
            await asyncio.wait({fin})
        except asyncio.CancelledError:
            try:
                await join_through_cancel(fin)
            except Exception:
                logger.exception("finalize after cancel action=%s", log_text(intent.action))
            raise
        return fin.result()

    async def _run_with_timeout(self, handler: ActionHandler, bound: dict[str, Any]) -> Any:
        if self.action_timeout_s and self.action_timeout_s > 0:
            return await asyncio.wait_for(handler(**bound), timeout=self.action_timeout_s)
        return await handler(**bound)

    async def _async_dispatch(self, intent_in: Intent | Mapping[str, Any], upload: Any = None) -> Result:
        t0 = time.perf_counter()
        intent, args, early, principal, _cap = self._prepare(intent_in, upload)
        if early is not None:
            return await self._finalize_async(intent, early, t0, refused=True)

        resolver_token = None
        verified_token = None
        slot: Optional[_IdemSlot] = None
        waiting: Optional[str] = None
        turn: Optional[Turn] = None
        ran: list[str] = []
        bulkhead: Any = None  # while this call has a slot in it
        uploading: Optional[str] = None  # the visitor, while its upload has a place
        if principal is not None and _identity(_principal_override) is None:
            resolver_token = _bind_identity(_principal_override, principal)
        try:
            # Before the budget: it bounds how many calls wait for a slow store.
            if upload is not None:
                visitor = visitor_key(principal, _identity(_client_var))
                early = self._upload_places.take(
                    visitor, most=self.max_uploads, per_visitor=self.max_uploads_per_visitor
                )
                uploading = visitor if early is None else None
            elif self._bulkhead is not None:
                early = self._bulkhead.refuse(intent)
                bulkhead = self._bulkhead if early is None else None
            counted = early is not None or bool(self.hooks.before)
            if early is None and counted:
                early = await off_loop(
                    [self.action_limiter], self._over_budget, intent, principal
                ) or await self._run_before_hooks_async(intent, args, principal, _cap)
            # What ``admit`` calls: a refusal none, and a hook's answer spends the Cap.
            stores = [self._once_store()] if early is not None and early.ok else []
            if early is None:
                stores = [
                    None if counted else self.action_limiter,
                    self.idempotency_store if intent.idempotency_key else None,
                ]
            # Before its policy is checked: a new handler never runs on the old policy.
            handler = self._actions.get(intent.action)
            audited = self._audited(intent.action)
            if handler is None and early is None:
                return await self._finalize_async(
                    intent, self._unknown_action(intent), t0, refused=True
                )

            def admit() -> Optional[Result]:
                nonlocal slot  # known to the finally also when this task is cancelled
                refused = early if counted else self._over_budget(intent, principal)
                stop, slot = self._admit_after_hooks(intent, args, principal, _cap, refused)
                return stop

            stop = await off_loop(stores, admit)
            if stop is not None:
                return await self._finalize_async(
                    intent, stop, t0, slot=slot, refused=not stop.ok
                )

            if upload is not None:
                try:
                    args[upload.field] = await upload.read()
                    if resolver_token is not None or principal is None:  # not given to the dispatch
                        principal = self._still_the_same(principal)
                    if resolver_token is not None:
                        _principal_override.reset(resolver_token)
                        resolver_token = _bind_identity(_principal_override, principal)
                    stop = self._policy_refusal(intent, principal, _cap) or _policy_before(intent)
                except ActionError as exc:
                    stop = _call_encode_result(exc, renderer=self._renderer, meta={"action": intent.action})
                if stop is None and self._bulkhead is not None:
                    # Only now: while its bytes come, an upload does not keep an action waiting.
                    stop = self._bulkhead.refuse(intent)
                    bulkhead = self._bulkhead if stop is None else None
                if stop is not None:
                    return await self._finalize_async(intent, stop, t0, refused=True)

            meta = {"action": intent.action, "request_id": intent.request_id}
            ctx = self._build_ctx(intent, principal, t0, _cap)
            verified_token = _verified.set((_client_ops.get(), ctx.verified))
            work: Optional[asyncio.Task[Any]] = None  # a sync handler or a painting, in its thread

            try:
                bound = self._bind_args(handler, args, ctx)
                claim = functools.partial(self._consume_presented_once, intent, args, principal, _cap)
                tr = _trace_api().get_tracer()
                tr.emit(
                    _trace_api().FrameKind.HANDLER_START,
                    f"handler {intent.action}",
                    request_id=intent.request_id,
                    action=intent.action,
                    detail={
                        "async": inspect.iscoroutinefunction(handler),
                        "arg_keys": [k for k in bound.keys() if k != "ctx"],
                        "principal": principal.id if principal else None,
                    },
                )
                t_handler = time.perf_counter()
                try:
                    if _turn_key(handler):
                        waiting = self._wait_alone(_cap)
                        turn = await self._take_turn_async(handler, principal, intent.action)
                        self._start_clock(ctx)
                    if inspect.iscoroutinefunction(handler):
                        if _cap and _cap.get("once"):
                            await off_loop([self._once_store()], claim)
                        whole, body = getattr(handler, "_ux_body", (None, None))
                        value = await _recorded(
                            self._run_with_timeout(body if whole is handler else handler, bound), ran
                        )
                        if isinstance(value, Later):
                            work = asyncio.create_task(asyncio.to_thread(_painted, value))
                    else:
                        # Preserve ContextVars (principal) across threads
                        # (asyncio.to_thread does not copy context on all Pythons).
                        ctx_run = contextvars.copy_context()
                        work = asyncio.create_task(
                            asyncio.to_thread(
                                ctx_run.run, self._run_sync_handler, handler, bound, ran, claim
                            )
                        )
                    if work is not None:
                        value = await asyncio.shield(work)
                        work = None
                        if not hasattr(handler, "_ux_owner"):
                            self._turns.leave(turn)
                        if inspect.isawaitable(value):
                            value = await _recorded(value, ran)
                finally:
                    # After a cancel its thread can still run, and return more to run. That ends first.
                    if work is None or not isinstance(sys.exception(), asyncio.CancelledError):
                        self._turns.leave(turn)
                tr.emit(
                    _trace_api().FrameKind.HANDLER_END,
                    f"handler done {intent.action}",
                    request_id=intent.request_id,
                    action=intent.action,
                    duration_ms=round((time.perf_counter() - t_handler) * 1000, 3),
                    ok=True,
                    detail={"return_type": type(value).__name__},
                )
            except asyncio.CancelledError:
                # Its thread keeps running after this task is cancelled. Wait
                # for it before the finally releases the slot, and store a success.
                # The after-hooks run either way: part of the work may be done.
                result = work and await self._sync_result_after_cancel(work, intent, meta, slot, ran)
                await self._finalize_async(
                    intent, result or _cancelled(intent), t0, slot, handler_ran=result is not None
                )
                raise
            except ActionError as exc:
                result = _call_encode_result(exc, renderer=self._renderer, meta=meta)
                if not isinstance(exc, _CapRefused):
                    result = _not_renewable(result)
                return await self._finalize_async(
                    intent, result, t0, slot=slot
                )
            except SyncLockTimeout as exc:
                return await self._finalize_async(
                    intent,
                    Result.failure(
                        "timeout",
                        str(exc),
                        retryable=True,
                        **{k: v for k, v in meta.items() if v is not None},
                    ),
                    t0,
                )
            except TimeoutError:
                logger.error("action_timeout action=%s", intent.action)
                return await self._finalize_async(intent, _stopped(meta), t0)
            except Exception:  # noqa: BLE001
                logger.exception("action_internal action=%s", intent.action)
                return await self._finalize_async(
                    intent,
                    Result.failure(
                        "internal",
                        "internal error",
                        **{k: v for k, v in meta.items() if v is not None},
                    ),
                    t0,
                )

            result = _with_client_ops(self._encode(value, intent, meta, slot, ran))
            return await self._finalize_async(intent, result, t0, slot, handler_ran=True)
        finally:
            try:
                if _may_run_again(slot, ran):
                    await off_loop([self.idempotency_store], self._idem_release, slot)
            finally:  # also when that was cancelled
                if upload is not None:
                    close_files(upload.files)
                if uploading is not None:
                    self._upload_places.leave(uploading)
                if bulkhead is not None:
                    bulkhead.release()
                self._turns.leave(turn)
                self._waiting.pop(waiting, None)
                if resolver_token is not None:
                    _principal_override.reset(resolver_token)
                if verified_token is not None:
                    _verified.reset(verified_token)
                if ran and audited:
                    # In a thread: a slow sink does not hold the event loop. Shielded:
                    # a cancel of the caller does not drop the record.
                    await asyncio.shield(
                        asyncio.create_task(asyncio.to_thread(self._audit, meta["action"], principal, ran[0]))
                    )


__all__ = ["ActionRegistry", "Navigate", "ActionHandler"]
