"""Channel — the app-facing façade for ux-channel.

  ``shared`` / ``done`` / ``fail`` / ``webrtc`` / …
* Does **not** own HTML trees (ux-dom / templates do).
* Owns registration, capabilities, shared UI state, Results, live plane.

See ``Channel.describe()`` and python/docs/start/API_SURFACE.md."""


from __future__ import annotations

import logging

from dataclasses import asdict, dataclass, field, replace
from functools import cached_property
from typing import Any, Callable, Mapping, Optional, Sequence, Union  # noqa: F401

from ux_channel.host.config import ChannelConfig, environment_or_development
from ux_channel.host.outcomes import resolve_uid
from ux_channel.protocol.navigate_markers import Go
from ux_channel.host.factory import connect_stores, resolve_redis_url, state_file
from ux_channel.render.html import ControlAttrs, attrs_html
from ux_channel.render.html_safe import attr_names, esc
from ux_channel.protocol.ops import (
    Op,
    clear_errors,
    dispatch as op_dispatch,
    focus,
    morph,
    navigate,
    push_url,
    remove,
    scroll,
    set_attr,
    set_text,
    toast,
)
from ux_channel.host.registry import ActionRegistry
from ux_channel.protocol.targets import attributes_in, having
from ux_channel.protocol.types import Result, no_function

Handler = Callable[..., Any]


def sel(uid_id: str) -> str:
    """CSS selector for a stable region: ``[data-channel-id=\"Counter:root\"]``.

    What starts with ``[``, ``#`` or ``.`` is a selector already and stays as it is, so begin an
    id made from data with a word of your own: ``f"Row:{name}"``.
    """
    uid_id = resolve_uid(uid_id)
    if uid_id.startswith("[") or uid_id.startswith("#") or uid_id.startswith("."):
        return uid_id
    return having("data-channel-id", uid_id)


def uid_attr(uid_id: str) -> str:
    """``data-channel-id="…"`` attribute fragment."""
    return f'data-channel-id="{esc(uid_id)}"'


@dataclass
class UiBuilder:
    """
    Fluent Result builder for the morph/toast/focus loop.

    A ``uid_id`` that starts with ``[``, ``#`` or ``.`` is taken as a selector, so begin an id made
    from data with a word of your own: ``f"Row:{name}"``.

    Usage::

        return ch.ui.region("Cart:badge", badge_html()).toast("Added").ok()
        return ch.ui.fail_validation(fields, region="Login:root", html=form_html())
    """

    _ops: list[Op] = field(default_factory=list)
    _ok: bool = True
    _error_code: Optional[str] = None
    _error_message: Optional[str] = None
    _fields: Optional[dict[str, list[str]]] = None
    _meta: dict[str, Any] = field(default_factory=dict)

    def region(self, uid_id: str, html: str, *, mode: str = "idiomorph") -> "UiBuilder":
        self._ops.append(morph(target=sel(uid_id), html=html, morph=mode))
        return self

    def morph_target(self, target: str, html: str, *, mode: str = "idiomorph") -> "UiBuilder":
        self._ops.append(morph(target=target, html=html, morph=mode))
        return self

    def toast(self, message: str, *, level: str = "info") -> "UiBuilder":
        self._ops.append(toast(message, level=level))
        return self

    def focus(self, target: str, *, select: bool = False) -> "UiBuilder":
        self._ops.append(focus(target=target, select=select))
        return self

    def push_url(self, href: str) -> "UiBuilder":
        self._ops.append(push_url(href))
        return self

    def navigate(self, href: str, *, replace: bool = False) -> "UiBuilder":
        self._ops.append(navigate(href, replace=replace))
        return self

    def go(self, href: str) -> "UiBuilder":
        """Full navigation as the only outcome (encode path). Prefer ``ok`` after navigate."""
        self._ops.append(navigate(href))
        return self

    def remove(self, uid_id: str) -> "UiBuilder":
        self._ops.append(remove(target=sel(uid_id)))
        return self

    def set_text(self, uid_id: str, text: str) -> "UiBuilder":
        self._ops.append(set_text(target=sel(uid_id), text=text))
        return self

    def set_attr(self, uid_id: str, **attrs: Any) -> "UiBuilder":
        """Set attributes. ``class_=``, ``for_=`` and ``aria_label=`` are named as in ux-dom."""
        self._ops.append(set_attr(target=sel(uid_id), attrs=attr_names(attrs)))
        return self

    def clear_errors(self, uid_id: Optional[str] = None) -> "UiBuilder":
        self._ops.append(clear_errors(target=sel(uid_id) if uid_id else None))
        return self

    def scroll(self, target: Optional[str] = None, **kwargs: Any) -> "UiBuilder":
        self._ops.append(scroll(target=target, **kwargs))
        return self

    def dispatch_event(self, name: str, **kwargs: Any) -> "UiBuilder":
        self._ops.append(op_dispatch(name, **kwargs))
        return self

    def op(self, *ops: Op | Sequence[Op]) -> "UiBuilder":
        for item in ops:
            if isinstance(item, Mapping) and "op" in item:
                self._ops.append(dict(item))  # type: ignore[arg-type]
            elif isinstance(item, Sequence) and not isinstance(item, (str, bytes)):
                for sub in item:
                    self._ops.append(dict(sub))  # type: ignore[arg-type]
            else:
                self._ops.append(item)  # type: ignore[arg-type]
        return self

    def meta(self, **kwargs: Any) -> "UiBuilder":
        self._meta.update(kwargs)
        return self

    def ok(self, **meta: Any) -> Result:
        m = {**self._meta, **meta}
        return Result.success(*self._ops, **m)

    def fail(
        self,
        code: str,
        message: str,
        *,
        fields: Optional[dict[str, list[str]]] = None,
        retryable: Optional[bool] = None,
        **meta: Any,
    ) -> Result:
        m = {**self._meta, **meta}
        return Result.failure(
            code,
            message,
            *self._ops,
            fields=fields or self._fields,
            retryable=retryable,
            **m,
        )

    def fail_validation(
        self,
        fields: dict[str, list[str]],
        *,
        message: str = "Please fix the highlighted fields",
        region: Optional[str] = None,
        html: Optional[str] = None,
        focus_target: Optional[str] = None,
    ) -> Result:
        """Standard form failure: optional re-morph + focus + error toast."""
        b = UiBuilder(_ops=list(self._ops), _meta=dict(self._meta))
        if region is not None and html is not None:
            b.region(region, html)
        if focus_target:
            b.focus(focus_target, select=True)
        b.toast(message, level="error")
        return b.fail("validation", message, fields=fields)


# Public API architecture overview (keep small — decades of DX)
# Public API: Channel(app) → region → on → control → runtime → shared/done → media → bridge
# Power: webrtc, sign_*, live, outcomes, before/after, multi, diagnose, enterprise
# Demo HTML — ux_channel.render.kit only (not on Channel)
# Layers: webrtc / scaffold / sfu / otel — never grow root exports
CHANNEL_PUBLIC_API = (
    "from_registry",
    "on",
    "region",
    "control",
    "runtime",  # Placement: script URLs + client (no HTML)
    "session",
    "shared",
    "done",
    "fail",
    "mint",  # CapService.mint — Rust-parity (not sign)
    "media",  # Placement bags — not HTML
    "bridge",  # widget mount_spec + ops — not HTML
    "config",
    "path",
)
# Power (not public API): refresh, diagnose, body_attrs, html, live, webrtc, patch, …
# Power layers (not public API): webrtc under ch.media

WEBRTC_PUBLIC_API = (
    "enabled",
    "path",
    "ws_path",
    "sign_ticket",
    "plugin",
    "ice",
    "body_attrs",
    "diagnose",
)


def _ping_redis(redis_url: str) -> None:
    """Production boot: Redis must answer now, not on the first request."""
    import redis

    client = redis.Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        client.ping()
    finally:
        client.close()


def _redis_state(redis_url: str, *, prefix: str, production: bool) -> Any:
    """``RedisStateStore`` on *redis_url*. Production also pings, to fail at boot."""
    try:
        from ux_channel.redis_extra import RedisStateStore

        store = RedisStateStore(redis_url, prefix=f"{prefix}:state:")
        if production:
            _ping_redis(redis_url)
        return store
    except Exception as exc:
        # Type only: the error text can carry the URL and its password.
        raise RuntimeError(f"RedisStateStore attach failed: {type(exc).__name__}") from exc


def _host_of(app: Any) -> str:
    """Which host adapter mounts on ``app``."""
    from starlette.applications import Starlette

    if not isinstance(app, Starlette):
        raise TypeError(
            f"Channel(app) takes a FastAPI or Starlette app, not {type(app).__name__}. "
            "For a registry of your own: Channel.from_registry(registry)"
        )
    try:
        from fastapi import FastAPI
    except ImportError:
        return "starlette"
    return "fastapi" if isinstance(app, FastAPI) else "starlette"


def _settle_config(secret: str | None, config: ChannelConfig | None, state: Any) -> ChannelConfig:
    """The one config, also of a Channel that gets none."""
    if secret is not None and not secret:
        raise ValueError("secret is empty")
    if config is None:
        return ChannelConfig._from_env(environment_or_development(), secret=secret, state=state)
    if secret is not None:
        raise ValueError("secret=: config= has one; set it on the ChannelConfig")
    return config


class Channel:
    """
    Application façade — **one object** for control + trust + regions.

    Public API (learn only these)
    ------------------------
    ::

        ch = Channel(app, config=ChannelConfig.development(...))

        @ch.region
        def badge(ctx):
            return f"<b>{ch.shared.get('n', 0)}</b>"

        @ch.on(refresh=[badge])
        def add():
            ch.shared.incr("n")

        # markup: ch.control(add) + ch.runtime().scripts (Placement)
        # media:  ch.media.plugin(room, sub=…)
        # bridge: ch.bridge.mount_spec + mount_ops / call

    | Call | Why |
    |------|-----|
    | ``Channel(app)`` | registry + mount + this façade |
    | ``region`` / ``on`` | morph slots + actions |
    | ``control`` | signed attrs for buttons/forms |
    | ``runtime`` | Placement — script URLs (no HTML) |
    | ``session`` / ``shared`` | a value per visitor / one for every visitor |
    | ``done`` / ``fail`` / ``refresh`` | Result verbs |
    | ``media`` | mesh/SFU placement bags |
    | ``bridge`` | npm widget mount_spec + ops |

    Power (when you need them)
    --------------------------
    ``mint`` / ``sign_push``, ``live``, ``before``/``after``,
    ``multi``, ``patch``, ``outcomes``, ``diagnose``, ``audit*``, ``policies``.

    Demo only (not production UI kit)
    ---------------------------------
    HTML helpers live in ``ux_channel.render.kit`` only.
    Real apps: **ux-dom** (or Jinja) + ``control`` attrs only.

    Layers
    ------
    L2 core attaches at boot (regions, outcomes, live, document, mint policy).
    L4 planes (``ch.webrtc``, ``ch.media``, ``ch.bridge``) attach on first
    use — same public names. Map: ``python/src/ux_channel/LAYERS.md``.
    FastAPI is an L3 adapter (``asgi/``), not the protocol.
    """

    def __init__(
        self,
        app: Any = None,
        *,
        secret: str | None = None,
        config: ChannelConfig | None = None,
        state: Any = None,
        nonce_store: Any = None,
        idempotency_store: Any = None,
        auth_resolver: Any = None,
        renderer: Any = None,
        hub: Any = None,
        trusted_proxy: bool = False,
        static_path: str | None = None,
    ):
        """
        Registry, stores and façade, mounted on ``app`` if there is one.

        ::

            ch = Channel(app, secret="dev-secret-key-32chars-minimum!!!!")

        ``app`` is a FastAPI or Starlette app. Everything that is a field of
        ``ChannelConfig`` is set there; ``config=`` brings its own secret.
        Without ``config=`` the ``UX_CHANNEL_*`` variables count, as in
        ``ChannelConfig.from_env()``, and without ``UX_CHANNEL_ENV`` it is
        ``development``, with a line in the log.

        ``trusted_proxy=True`` only behind a proxy that rewrites ``X-Forwarded-For``.
        """
        host = _host_of(app) if app is not None else None
        given = {"trusted_proxy": trusted_proxy, "static_path": static_path}
        mount_options = {k: v for k, v in given.items() if v}
        if mount_options and app is None:
            raise TypeError(f"{', '.join(mount_options)}: needs an app to mount on")
        config = _settle_config(secret, config, state)
        file = state_file(config, state)
        if not file and config.redis_url is None and (url := resolve_redis_url(config)):
            config = replace(config, redis_url=url)  # ch.config says what is used

        from ux_channel.bridge.plugins import get_hub, load_builtin_hosts, load_builtin_renderers, set_hub

        hub = hub or get_hub()
        load_builtin_hosts(hub)
        load_builtin_renderers(hub)
        reg = ActionRegistry.from_config(
            config,
            renderer=renderer or hub.chain_renderer(),
            nonce_store=nonce_store,
            idempotency_store=idempotency_store,
            auth_resolver=auth_resolver,
        )
        set_hub(hub)
        if state is None and file:
            from ux_channel.host.stores import FileStateStore

            state = FileStateStore(file)
        elif state is None and reg.redis_url:
            state = _redis_state(
                reg.redis_url, prefix=reg.redis_prefix, production=config.environment == "production"
            )
        self._attach(reg, hub=hub, path=config.path, state=state)
        self._share_once_and_revokes()
        if app is None:  # else the start of the app checks
            from ux_channel.devtools.doctor import check_start

            check_start(reg)
        from ux_channel.devtools.inspect_api import inspect_channel
        from ux_channel.enhance.attach import attach_enhance

        # Always there; inspect_enabled decides about its use.
        self.inspect = lambda region=None, **kw: inspect_channel(self, region, **kw)
        attach_enhance(self)
        if host:  # last: a start that fails adds no routes
            hub.mount(host, app, reg, path=config.path, **mount_options)

    def _share_once_and_revokes(self) -> None:
        """Let a shared state store also keep used once-Caps and revoked tickets.

        Without a shared nonce store, a shared state store (File / Redis)
        records once-Cap use, so a once-Cap is not replayable per worker or
        after a restart (ADR 0006). Memory has no set_if_absent: the Host
        keeps its memory once set.
        """
        from ux_channel.devtools.ticket_revoke import MemoryRevocationStore, StateRevocationStore
        from ux_channel.host.nonce import MemoryNonceStore, StateNonceStore, is_shared
        from ux_channel.host.stores import MemoryStateStore

        reg, shares = self.registry, hasattr(self.state, "set_if_absent")
        host_shares = is_shared(reg.nonce_store)  # the Host has this store already
        # By type: a subclass is the app's own store.
        if shares and type(reg.nonce_store) is MemoryNonceStore:
            reg.nonce_store = StateNonceStore(self.state)
        use_once_store = getattr(reg._caps, "use_once_store", None)
        if use_once_store is not None and not host_shares:
            if shares:
                use_once_store(self.state)
            elif not isinstance(self.state, MemoryStateStore) and reg.config.environment == "production":
                logging.getLogger("ux_channel.boot").warning(
                    "%s has no set_if_absent: once-Caps are recorded per process, "
                    "so each worker accepts a once-Cap again (ADR 0006)",
                    type(self.state).__name__,
                )
        if shares and isinstance(reg.revocations.store, MemoryRevocationStore):
            reg.revocations.store = StateRevocationStore(self.state)

    @classmethod
    def from_registry(
        cls,
        registry: ActionRegistry,
        *,
        config: Any = None,
        hub: Any = None,
        path: str = "/ux-channel",
        state: Any = None,
    ) -> "Channel":
        """The façade of a registry that you made and mount yourself.

        ``ch.state`` is ``state=``, or in memory: no config and no variable chooses it.
        """
        config = connect_stores(registry, config)
        if config is not None and config.state_file:
            raise ValueError("state_file: from_registry does not open it. Pass state=FileStateStore(path) instead")
        ch = cls.__new__(cls)
        ch._attach(registry, hub=hub, path=path, state=state)
        return ch

    def _attach(self, registry: ActionRegistry, *, hub: Any, path: str, state: Any) -> None:
        self.registry = registry
        self.hub = hub
        self.path = path
        if state is not None:
            self.state = state
        else:
            from ux_channel.host.stores import MemoryStateStore

            # Dev-friendly default; production should pass redis-backed store
            self.state = MemoryStateStore()
        # L2 host core — always on. This is the Channel speech surface.
        from ux_channel.host.regions import attach_regions
        from ux_channel.host.outcomes import apply_surface, attach_outcomes
        from ux_channel.host.region_component import attach_region_classes
        from ux_channel.render.html_document import attach_document
        from ux_channel.devtools.enterprise import attach_enterprise
        from ux_channel.host.live import attach_live

        attach_regions(self)
        attach_enterprise(self)
        attach_outcomes(self)
        attach_region_classes(self)
        attach_document(self)
        apply_surface(self)
        attach_live(self)
        self._apply_config()
        # L4 product planes (webrtc / media / bridge) attach on first
        # attribute access via __getattr__ — see _LAZY_PLANES. Public
        # names stay identical; boot no longer imports those packages.

    @property
    def push_bus(self) -> Any:
        """Pushes of this Channel: ``ch.push_bus.publish(topic, result)``."""
        # Local import: transport.push pulls the wire codec.
        from ux_channel.transport.push import registry_push_bus

        return registry_push_bus(self.registry)

    @cached_property
    def csrf_guard(self) -> Any:
        """Refuses (403) a request that another site may have sent, on a route of your own.

        FastAPI: ``dependencies=[Depends(ch.csrf_guard)]``. Starlette: ``ch.csrf_guard(request)``.
        The Origin rule of the config, and ``X-Channel: 1`` or a form from a page of this
        origin. It is no login.
        """
        from ux_channel.asgi.starlette import csrf_guard

        return csrf_guard(self.registry)

    def _apply_config(self) -> None:
        """Audit trail and region package: once per registry, on its first Channel."""
        reg = self.registry
        cfg, first = reg.config, reg.channel
        from ux_channel.devtools.agents_api import agents

        agents(self)
        if getattr(cfg, "audit", False):  # a failure ends the start: nothing runs unrecorded
            if first is None:
                from ux_channel.devtools.audit import attach_audit

                attach_audit(self, redis_url=reg.redis_url)
            else:
                self.audit, self.intent_log = first.audit, first.intent_log
                self.forensics = first.forensics
        from ux_channel.host.region_directory import attach_region_directory, boot_load_regions

        if first is not None:
            self.regions_dir = self.region_tree = first.regions_dir
        try:
            attach_region_directory(self)
            if first is None:
                boot_load_regions(self, cfg)
        except Exception:
            # regions is explicit opt-in — fail closed if strict
            if getattr(cfg, "regions_strict", True):
                raise
            logging.getLogger("ux_channel.boot").exception("regions load failed (regions_strict=False)")
        if first is None:
            reg.channel = self

    @property
    def config(self) -> Any:
        """The one config of this Channel's registry."""
        return self.registry.config

    # Optional L4 façades. Names stay on Channel (PUBLIC_API_FREEZE:
    # media / bridge). Attach is deferred so a headless Channel()
    # does not import WebRTC / widget presets.
    _LAZY_PLANES: dict[str, tuple[str, str]] = {
        "webrtc": ("ux_channel.realtime.webrtc", "attach_webrtc"),
        "media": ("ux_channel.realtime.media", "attach_media"),
        "bridge": ("ux_channel.bridge.bridge_plane", "attach_bridge"),
    }

    def __getattr__(self, name: str) -> Any:
        spec = type(self)._LAZY_PLANES.get(name)
        if spec is None:
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}"
            )
        import importlib

        mod_name, fn_name = spec
        fn = getattr(importlib.import_module(mod_name), fn_name)
        fn(self)
        return object.__getattribute__(self, name)

    @classmethod
    def describe(cls) -> str:
        """One source of truth: control plane data — not HTML, not alias soup."""
        return (
            "uxchannel — one truth\n"
            "=======================\n"
            "Channel owns: actions, caps, regions, Result ops, placement DATA\n"
            "You own: all HTML (ux-dom / templates / React)\n"
            "\n"
            "Public API\n"
            "  Channel(app) → @region → @on → control → runtime → shared/done\n"
            "  media.plugin → Placement (attrs, client, scripts[])\n"
            "  bridge.mount_spec → Placement + mount_ops (widgets only)\n"
            "\n"
            "Never the source of truth\n"
            "  ch.scripts/page/button HTML strings → ux_channel.render.kit only\n"
            "  ch.webrtc → power layer under ch.media (mesh)\n"
            "  ch.bridge.media → removed; use ch.media\n"
            "\n"
            "Tools: Channel.help() · leftover lab uxchannel create-app "
            "(not product; uxcompose create-app) · doctor\n"
        )

    @classmethod
    def public_api_names(cls) -> tuple[str, ...]:
        """Application façade verbs (on/region/control/…).

        Not every name is a bare class attribute — many bind on the
        instance (e.g. ``on``, ``region``, ``runtime``).
        """
        return CHANNEL_PUBLIC_API

    def doctor(self) -> dict[str, Any]:
        """Health check: diagnose + actionable hints."""
        d = self.diagnose()
        hints: list[str] = []
        cfg = self.config
        env = getattr(cfg, "environment", None) if cfg else None
        if env == "production":
            if not getattr(cfg, "require_cap", True):
                hints.append("require_cap=False weakens action integrity")
            if not getattr(cfg, "webrtc_require_ticket", False):
                hints.append("enable webrtc_require_ticket for private media rooms")
        else:
            hints.append("development defaults: fine for local; use production() for deploy")
        rot = d.get("previous_secrets") or {}
        if rot.get("verify") == "unwired":
            hints.append(
                rot.get("note")
                or "cek=require: previous_secrets rotation is not wired "
                "(classic CapService / cek=off only)"
            )
        media = d.get("media") or {}
        mode = media.get("default_mode")
        if mode == "mesh":
            hints.append("media=mesh — set sfu_provider=livekit for multiparty A/V")
        elif mode == "sfu":
            hints.append("media=sfu — ch.media.plugin(); host owns <video> elements")
        regions = d.get("regions") or []
        return {
            "ok": True,
            "environment": env,
            "path": self.path,
            "regions": len(regions) if isinstance(regions, list) else regions,
            "media_mode": mode,
            "public_api": list(CHANNEL_PUBLIC_API),
            "diagnose": d,
            "hints": hints,
            "next": [
                "leftover lab: uxchannel create-app myapp --template minimal "
                "(product: uxcompose create-app)",
                "uxchannel create-app call --template media",
                "print(Channel.help())",
                "uxchannel recipe --tree",
            ],
        }


    @classmethod
    def help(cls, topic: str | None = None) -> str:
        """
        Progressive disclosure help.

        * ``Channel.help()`` — decision tree
        * ``Channel.help(\"counter\")`` — named recipe
        * ``Channel.help(\"aliases\")`` — use-this-not-that
        * ``Channel.help(\"public_api\")`` — architecture overview
        """
        from ux_channel.host.patterns import RECIPE_NAMES, decision_tree, recipe_text

        if not topic:
            return decision_tree() + "\nRecipes: " + ", ".join(RECIPE_NAMES)
        key = topic.strip().lower().replace("_", "-")
        if key in ("public-api", "describe", "architecture", "overview"):
            return cls.describe()
        if key in ("alias", "aliases", "rename", "prefer", "codec"):
            return (
                "Product speech (use these)\n"
                "---------------------------\n"
                "  ch.done / ch.fail.* / ch.control / ch.runtime\n"
                "  ch.media.plugin / ch.bridge.mount_spec\n"
                "  notice=  go=  scope=  trust_*\n"
                "  ux_channel.render.kit for markup strings\n"
                "\n"
                "Wire (not app speech)\n"
                "--------------------\n"
                "  Result.success / Result.failure\n"
                "  op toast ← notice | op navigate ← go\n"
                "  data-channel-* from control / body_attrs / Placement\n"
            )
        if key in ("doctor", "health"):
            return "Boot a Channel and call ch.doctor() — or: uxchannel doctor"
        if key in ("bridge", "bridges", "npm", "preset"):
            from ux_channel.bridge.bridge_scaffold import explain_bridge
            return explain_bridge()
        if key in RECIPE_NAMES:
            return recipe_text(key)
        return (
            f"Unknown topic {topic!r}.\n\n"
            + decision_tree()
            + "\nRecipes: "
            + ", ".join(RECIPE_NAMES)
        )

    def explain(self, result_or_code: Any, message: str = "") -> dict[str, Any]:
        """Map a Result/error code to a teachable fix + recipe link."""
        from ux_channel.devtools.explain import explain as _explain

        return _explain(result_or_code, message)

    def diagnose(self) -> dict[str, Any]:
        """Low-noise health snapshot for DX (no secrets)."""
        from ux_channel.cek.runtime_host import diagnose_previous_secrets

        cfg = self.config
        book = getattr(self, "regions", None)
        return {
            "path": self.path,  # mount prefix, e.g. /ux-channel (action URL is path + "/action")
            "action_endpoint": f"{str(self.path).rstrip('/')}/action",
            "actions": len(getattr(self.registry, "_actions", {}) or {}),
            "regions": list(book.uids()) if book else [],
            "require_cap": getattr(self.registry, "require_cap", None),
            "environment": getattr(cfg, "environment", None) if cfg else None,
            "allow_memory_stores": getattr(cfg, "allow_memory_stores", None) if cfg else None,
            "observe": getattr(cfg, "observe", None) if cfg else None,
            "state": type(self.state).__name__,
            "live_bindings": getattr(getattr(self, "live", None), "bindings", lambda: {})(),
            "webrtc": (lambda w: w.diagnose() if w is not None else {})(getattr(self, "webrtc", None)),
            "media": (lambda m: m.diagnose() if m is not None else {})(getattr(self, "media", None)),
            "bridge": (lambda b: b.diagnose() if b is not None else {})(getattr(self, "bridge", None)),
            "otel": __import__("ux_channel.devtools.otel", fromlist=["status"]).status(),
            "presence": getattr(getattr(self, "live", None), "presence_snapshot", lambda: {})(),
            "once_jti_enforced": bool(
                getattr(
                    self.registry,
                    "once_jti_enforced",
                    getattr(self.registry, "nonce_store", None) is not None,
                )
            ),
            "previous_secrets": diagnose_previous_secrets(cfg, self.registry),
        }

    # --- concurrency (first-class) ----------------------------------------

    def dispatch_parallel(
        self,
        intents: Any,
        *,
        max_workers: int | None = None,
        principal: Any = None,
        parallel: bool | None = None,
    ) -> list:
        """Parallel sync dispatch — see :func:`ux_channel.concurrency.dispatch_parallel`."""
        from ux_channel.transport.concurrency import dispatch_parallel

        return dispatch_parallel(
            self.registry,
            intents,
            max_workers=max_workers,
            principal=principal,
            parallel=parallel,
        )

    async def dispatch_parallel_async(
        self,
        intents: Any,
        *,
        limit: int | None = None,
        principal: Any = None,
        parallel: bool | None = None,
    ) -> list:
        """Concurrent async dispatch — see :func:`ux_channel.concurrency.dispatch_parallel_async`."""
        from ux_channel.transport.concurrency import dispatch_parallel_async

        return await dispatch_parallel_async(
            self.registry,
            intents,
            limit=limit,
            principal=principal,
            parallel=parallel,
        )

    def map_dispatch(
        self,
        action: str,
        args_list: Any,
        *,
        max_workers: int | None = None,
        principal: Any = None,
        parallel: bool | None = None,
    ) -> list:
        """Map one action over many arg dicts in parallel."""
        from ux_channel.transport.concurrency import map_dispatch

        return map_dispatch(
            self.registry,
            action,
            args_list,
            max_workers=max_workers,
            principal=principal,
            parallel=parallel,
        )


    # --- registry passthrough ----------------------------------------------

    def action(self, name: str, **kwargs: Any) -> Callable[[Handler], Handler]:
        """
        Low-level registry decorator (``@reg.action``).

        **Prefer** ``@ch.on`` / ``@Region.action`` for app code — those wire
        refresh, auth, and flow. Kept for advanced/registry-only registration.
        """
        return self.registry.action(name, **kwargs)

    def register(self, name: str, fn: Handler, **kwargs: Any) -> Handler:
        self.registry.register(name, fn, **kwargs)
        return fn

    @property
    def audit_log(self) -> Any:
        """Where ``audit=True`` actions and ``ch.audit`` record. Assign to swap it."""
        return self.registry.audit_log

    @audit_log.setter
    def audit_log(self, log: Any) -> None:
        self.registry.audit_log = log

    def mint(
        self,
        action: str,
        args: Optional[Mapping[str, Any]] = None,
        **kwargs: Any,
    ) -> str:
        return self.registry.mint(action, dict(args or {}), **kwargs)

    def session(self, key: str, default: Any = None, *, refresh: Any = None) -> Any:
        """One value per visitor, the same cell as ``state(ch).session``::

            step = ch.session("step", 1)

            @ch.on(refresh=[wizard])
            def next_step():
                step.add(1)

        The visitor is the subject of the verified Cap: mint it with ``sub=``. Without one a
        read gives ``default`` and a write raises ``NoSessionSubject``.
        """
        from ux_channel.host.state_api import state

        return (self.__dict__.get("st") or state(self)).session(key, default, refresh=refresh)

    def sign_push(
        self,
        topic: str,
        *,
        sub: Optional[str] = None,
        max_age: Optional[int] = None,
        **kwargs: Any,
    ) -> str:
        """Mint a short-lived subscribe ticket for ``topic``, for SSE and WebSocket (production push auth)."""
        from ux_channel.security.push_security import sign_push_ticket

        cfg = self.config
        if cfg is None:
            raise RuntimeError("Channel.sign_push requires a registry with a config")
        return sign_push_ticket(cfg, topic, sub=sub, max_age=max_age, **kwargs)

    def revoke_ticket(self, ticket: str, *, ttl_s: float | None = None) -> None:
        """Revoke a ticket of this Channel or of an add-on (logout / ban).

        It stays revoked for at least 30 days and for any configured ticket age.
        Without Redis or a shared state store, only in this process and until it restarts.
        Pass ``ttl_s`` if you verify tickets with a longer ``max_age`` than those.
        """
        self.registry.revocations.revoke(ticket, ttl_s=ttl_s or 0)

    def revoke_subject(self, sub: str, *, for_good: bool = False) -> None:
        """Sign ``sub`` out: end its streams, sockets, rooms and MCP sessions, and refuse its tickets.

        Tickets signed later work again, from 5 seconds after the call on. For a ``sub`` that is
        never used again pass ``for_good=True``, which refuses those too. Kept as long, and as
        far, as ``revoke_ticket``. Waits for the store: in an ``async def`` call it in a thread.

        It does not end a LiveKit call, nor a LiveKit token or TURN password already handed out:
        remove the person on that server. Nor does it end a connection without a ticket, or with
        one that has no ``sub``.
        """
        self.registry.revocations.revoke_subject(sub, for_good=for_good)

    def security_events(self, n: int = 50, *, kind: str | None = None) -> list:
        """Recent security events (cap fail, origin, rate, ticket…)."""
        from ux_channel.security.security_events import get_security_bus

        return get_security_bus().recent(n, kind=kind)

    def before(self, fn: Handler) -> Handler:
        self.registry.before(fn)
        return fn

    def after(self, fn: Handler) -> Handler:
        """Register ``fn(intent, result)``, which may return a new Result.

        An async hook needs ``async_dispatch``. After a cancel or timeout of the
        dispatch the hooks still run, in the background, so the audit log gets its
        entry and the idempotency store keeps a success. If the action itself was
        cancelled, the hooks get a Result with the error code ``cancelled``.
        A hook that gives a failure the code ``validation`` also gives the visitor
        a new once-Cap for the corrected call.
        A shutdown waits 3 seconds for them: give a slow async hook its own
        ``asyncio.timeout``.
        """
        self.registry.after(fn)
        return fn

    def form_page(self, fn: Handler) -> Handler:
        """Register ``fn(request, page, result, form)``, which paints a page again after a refused form.

        For a form that the browser posts itself, without ``ux-channel.js``. It returns the
        Response for ``page`` (path and query) with ``result.error`` shown; the door makes a 200 a 422,
        and nobody stores it. Return None for the short page of the door. ``form`` has the typed values without files. Leave password fields empty.
        Mint the Caps with ``cap_extra={"page": page}``: the next post comes from another address.
        """
        self.registry.form_page = fn
        return fn
    # --- HTML / control helpers --------------------------------------------

    @staticmethod
    def sel(uid_id: str) -> str:
        return sel(uid_id)

    @staticmethod
    def uid_attr(uid_id: str) -> str:
        return uid_attr(uid_id)

    @staticmethod
    def _trusted_params(
        trust: Optional[Mapping[str, Any]] = None,
        **field_kw: Any,
    ) -> dict[str, Any]:
        """
        Collect **trusted** (immutable) parameters sealed into the capability.

        * ``trust={...}`` — dict form
        * ``trust_sku=...`` — field form (``trust_<name>``)

        Wire: intent ``args`` / ``data-channel-args`` (protocol name, not product API).
        """
        sealed: dict[str, Any] = dict(trust or {})
        for k, v in field_kw.items():
            if k.startswith("trust_") and len(k) > 6:
                sealed[k[6:]] = v
            else:
                raise TypeError(
                    f"unexpected keyword {k!r}; use trust={{...}} or trust_<field>=..."
                )
        return sealed

    def _protocol_attrs(
        self,
        action: Any,
        *,
        trust: Optional[Mapping[str, Any]] = None,
        target: Optional[str] = None,
        cap: Optional[str] = None,
        mint_cap: bool = True,
        sub: Optional[str] = None,
        once: bool = False,
        scopes: Optional[Sequence[str]] = None,
        extra: Optional[Mapping[str, str]] = None,
        cap_extra: Optional[Mapping[str, Any]] = None,
        **trust_fields: Any,
    ) -> Any:
        """Low-level protocol attrs. Prefer :meth:`control`."""
        sealed = self._trusted_params(trust, **trust_fields)
        action_name, target = self._resolve_action_target(action, target)
        tgt = sel(target) if target and not str(target).startswith(("[", "#", ".")) else target
        if cap is None and mint_cap:
            cap = self.registry.mint(
                action_name,
                sealed,
                sub=sub,
                once=once,
                scopes=scopes,
                extra=cap_extra,
            )
        rule = self.registry.uploads_of(action_name)
        uploads = asdict(rule) if rule else None  # the browser checks the files too, before it sends them
        return ControlAttrs(
            action=action_name, trust=sealed, cap=cap, target=tgt, uploads=uploads, extra=extra
        )

    def control(
        self,
        action: Any,
        *,
        trust: Optional[Mapping[str, Any]] = None,
        target: Optional[str] = None,
        cap: Optional[str] = None,
        mint_cap: bool = True,
        sub: Optional[str] = None,
        once: bool = False,
        scopes: Optional[Sequence[str]] = None,
        extra: Optional[Mapping[str, str]] = None,
        cap_extra: Optional[Mapping[str, Any]] = None,
        **trust_fields: Any,
    ) -> Any:
        """
        Wire **your** UI control to a channel action (attrs only, no widget).

        ::

            button("Add", **ch.control(add_item, trust_sku=sku))
            button("Save", **ch.control(save))

        ``extra`` adds HTML attributes; ``cap_extra`` is signed into the Cap.
        """
        return self._protocol_attrs(
            action,
            trust=trust,
            target=target,
            cap=cap,
            mint_cap=mint_cap,
            sub=sub,
            once=once,
            scopes=scopes,
            extra=extra,
            cap_extra=cap_extra,
            **trust_fields,
        )


    def _resolve_action_target(
        self, action: Any, target: Optional[str]
    ) -> tuple[str, Optional[str]]:
        if callable(action) and not isinstance(action, str):
            action_name = getattr(action, "action", None) or getattr(action, "__name__", None)
            if not action_name:
                raise TypeError("action function has no name / .action stamp")
            if target is None:
                ru = getattr(action, "refresh_uids", None) or ()
                if len(ru) == 1:
                    target = ru[0] if ru else None  # type: ignore[misc]
            return str(action_name), target
        return str(action), target


    @property
    def ui(self) -> UiBuilder:
        """Fresh fluent Result builder."""
        return UiBuilder()

    def patch(
        self,
        uid_id: str | Mapping[str, str],
        html: str | None = None,
        *extra_ops: Op,
        notice: Optional[str] = None,
        notice_level: str = "info",
    ) -> Result:
        """
        Morph explicit HTML into region(s).

        * ``ch.patch(uid, html)`` — one region
        * ``ch.patch({uid: html, ...})`` — many regions (replaces multi)
        """
        if isinstance(uid_id, Mapping):
            if html is not None:
                raise TypeError("ch.patch(mapping) does not take a second html argument")
            regions = uid_id
            b = self.ui
            for rid, h0 in regions.items():
                rid = resolve_uid(rid)
                h = str(no_function(h0, "html of ch.patch"))
                if not any(attrs.get("data-channel-id") == rid for attrs in attributes_in(h)):
                    h = self.wrap(rid, h)
                b.region(rid, h)
            for op in extra_ops:
                b.op(op)
            if notice:
                b.toast(notice, level=notice_level)
            return b.ok()
        if html is None:
            raise TypeError("ch.patch(uid, html) requires html")
        b = self.ui.region(uid_id, html)
        for op in extra_ops:
            b.op(op)
        if notice:
            b.toast(notice, level=notice_level)
        return b.ok()

    def redirect(self, href: str) -> Union[Go, Result]:
        """Full-page navigation after success (Login → /app)."""
        return Go(href)


    def wrap(self, uid_id: str, inner: str, *, tag: str = "div", **attrs: Any) -> str:
        """Wrap content in a stable ``data-channel-id`` root. ``class_=`` and the like as in ux-dom."""
        no_function(inner, "content of ch.wrap")
        return f"<{tag} {attrs_html({'data-channel-id': resolve_uid(uid_id)}, attrs)}>{inner}</{tag}>"


# Short alias for fluent builder
UI = UiBuilder
