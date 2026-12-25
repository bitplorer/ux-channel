"""
High-level factory — production and development bootstrap.

If REDIS_URL is set (or redis_url=), auto-wires Redis nonce / idempotency / push
and a Redis rate-limit before-hook (requires redis package).
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any, Optional, Tuple

if TYPE_CHECKING:
    pass

from ux_channel.host.registry import ActionRegistry


def resolve_redis_url(
    redis_url: str | None, config: Any = None, *, auto_redis: bool = True
) -> str | None:
    """The one Redis URL every backend uses: ``redis_url=`` > config > env ``REDIS_URL``."""
    if redis_url is None and config is not None:
        redis_url = getattr(config, "redis_url", None) or None
    return redis_url or (os.environ.get("REDIS_URL") if auto_redis else None) or None


def _maybe_redis_stores(redis_url: str | None, *, production: bool = False):
    if not redis_url:
        return None, None, None
    try:
        from ux_channel.redis_extra import (
            RedisIdempotencyStore,
            RedisNonceStore,
            RedisPushBus,
            RedisRateLimiter,
        )
        from ux_channel.transport.push import _live_buses, set_push_bus

        # A second channel must not replace the bus the first one already owns.
        if not _live_buses():
            set_push_bus(RedisPushBus(redis_url))
        return (
            RedisNonceStore(redis_url),
            RedisIdempotencyStore(redis_url),
            RedisRateLimiter(redis_url),
        )
    except ImportError as exc:
        # Per-process stores behind a Redis URL split once/idempotency/push across workers.
        if production:
            raise RuntimeError(
                "REDIS_URL is set but the redis extra is missing: "
                "pip install 'ux-channel[redis]'"
            ) from exc
        logging.getLogger("ux_channel.host.factory").warning(
            "REDIS_URL is set but the redis extra is missing (pip install "
            "'ux-channel[redis]'): nonce/idempotency/push stay per-process"
        )
        return None, None, None


# Options of the host mount, not of the registry.
_MOUNT_OPTIONS = ("trusted_proxy", "static_path", "mount_agent_mcp")


def create_channel(
    secret: str | None = None,
    *,
    config: Any = None,
    app: Any = None,
    host: Optional[str] = "fastapi",
    path: str | None = None,
    hub: Any = None,
    renderer: Any = None,
    require_cap: bool | None = None,
    load_entry_points: bool = False,
    expose_internal_errors: bool | None = None,
    environment: str | None = None,
    install_production_hooks: bool = True,
    redis_url: str | None = None,
    auto_redis: bool = True,
    max_in_flight: int | None = None,
    **options: Any,
) -> Tuple[ActionRegistry, Any]:
    """
    Create ActionRegistry + PluginHub and optionally mount a host.

    Prefer ``config=ChannelConfig.from_env()`` in production.
    Set ``REDIS_URL`` or ``redis_url=`` for multi-worker stores (optional).

    ``None`` means "not given" for every argument. With ``config=``, a
    ``secret``, ``path``, ``environment``, ``require_cap`` or
    ``expose_internal_errors`` that says something else than the config raises
    ``ValueError``; ``redis_url``, ``max_in_flight`` and ``mount_agent_mcp``
    win over it. ``trusted_proxy``, ``static_path`` and ``mount_agent_mcp`` go
    to the host mount. Any other option that cannot be used raises
    ``TypeError``.
    """
    from ux_channel.host.config import ChannelConfig, check_environment
    from ux_channel.host.config import mount_path as resolve_path

    if secret is not None and not secret:
        raise ValueError("secret is empty")
    if environment is not None:
        check_environment(environment)
    path = resolve_path(path, config)
    if config is not None:
        check_environment(getattr(config, "environment", "production"))
        given = {
            "secret": secret,
            "environment": environment,
            "require_cap": require_cap,
            "expose_internal_errors": expose_internal_errors,
        }
        clash = [k for k, v in given.items() if v is not None and v != getattr(config, k, v)]
        if clash:
            raise ValueError(
                f"{', '.join(clash)}: config= says otherwise; set it on the ChannelConfig"
            )
    environment = "development" if environment is None else environment
    require_cap = True if require_cap is None else require_cap
    mount_options = {k: options.pop(k) for k in _MOUNT_OPTIONS if k in options}
    mount_options = {k: v for k, v in mount_options.items() if v is not None}
    if mount_options and (app is None or not host):
        raise TypeError(f"{', '.join(mount_options)}: needs an app and a host to mount on")

    from ux_channel.bridge.plugins import (
        get_hub,
        load_builtin_hosts,
        load_builtin_renderers,
        set_hub,
    )

    hub = hub or get_hub()
    load_builtin_hosts(hub)
    load_builtin_renderers(hub)
    if load_entry_points:
        hub.load_entry_points()

    redis_url = resolve_redis_url(redis_url, config, auto_redis=auto_redis)
    nonce_store = options.pop("nonce_store", None)
    idempotency_store = options.pop("idempotency_store", None)
    auth_resolver = options.pop("auth_resolver", None)
    redis_limiter = None
    env = getattr(config, "environment", environment) if config is not None else environment
    if auto_redis and redis_url and nonce_store is None:
        ns, ids, rl = _maybe_redis_stores(redis_url, production=env == "production")
        nonce_store = ns
        idempotency_store = idempotency_store or ids
        redis_limiter = rl

    allow_mem = (
        bool(getattr(config, "allow_memory_stores", False))
        if config is not None
        else env != "production"
    )
    # Development and explicit single-worker prod must actually consume once/jti.
    if nonce_store is None and (env != "production" or allow_mem):
        from ux_channel.host.nonce import MemoryNonceStore

        nonce_store = MemoryNonceStore()

    if config is not None:
        if options:
            known = [k for k in options if k in ChannelConfig.__dataclass_fields__]
            if known:
                raise TypeError(f"{', '.join(known)}: set it on the ChannelConfig")
            raise TypeError(f"{', '.join(options)}: unknown option")
        env = getattr(config, "environment", "production")
        allow_mem = bool(getattr(config, "allow_memory_stores", False))
        has_durable = bool(
            redis_url or nonce_store is not None or idempotency_store is not None
        )
        if env == "production" and not allow_mem and not has_durable:
            raise ValueError(
                "production Channel requires durable stores: set REDIS_URL / redis_url=, "
                "pass nonce_store/idempotency_store, or set "
                "ChannelConfig(..., allow_memory_stores=True) for single-worker only. "
                "Run: python -m uxchannel check --secret $SECRET"
            )
        reg = ActionRegistry.from_config(
            config,
            renderer=renderer or hub.chain_renderer(),
            install_defaults=install_production_hooks,
            nonce_store=nonce_store,
            idempotency_store=idempotency_store,
            auth_resolver=auth_resolver,
        )
        mount_path = path
        mount_config = config
    else:
        if not secret:
            raise ValueError("secret or config is required")
        if environment == "production":
            cfg = ChannelConfig.production(
                secret,
                require_cap=require_cap,
                expose_internal_errors=bool(expose_internal_errors),
                path=path,
                **options,
            )
            # same fail-closed when no redis
            if not cfg.allow_memory_stores and not (
                redis_url or nonce_store or idempotency_store
            ):
                raise ValueError(
                    "production create_channel requires REDIS_URL/redis_url= "
                    "or allow_memory_stores=True"
                )
            reg = ActionRegistry.from_config(
                cfg,
                renderer=renderer or hub.chain_renderer(),
                install_defaults=install_production_hooks,
                nonce_store=nonce_store,
                idempotency_store=idempotency_store,
                auth_resolver=auth_resolver,
            )
            mount_path = path
            mount_config = cfg
        else:
            reg = ActionRegistry(
                secret,
                renderer=renderer or hub.chain_renderer(),
                require_cap=require_cap,
                expose_internal_errors=bool(expose_internal_errors),
                nonce_store=nonce_store,
                idempotency_store=idempotency_store,
                auth_resolver=auth_resolver,
                **options,
            )
            mount_path = path
            mount_config = None

    # The URL automatic Redis stores use; mount_channel's MCP session store
    # reads it so it never disagrees with nonce / state.
    reg.redis_url = redis_url if auto_redis else None

    if redis_limiter is not None:
        from ux_channel.security.ratelimit import rate_limit_hook

        reg.before(rate_limit_hook(redis_limiter))  # type: ignore[arg-type]

    # CEK adapter. Default decide is require (cek-runtime Host, ADR 0010).
    # off = no import of cek_host / rust_wrap (explicit escape).
    from ux_channel.cek.config import parse_cek

    if mount_config is not None:
        cek_mode = parse_cek(getattr(mount_config, "cek", "require"))
    else:
        cek_mode = parse_cek(os.environ.get("UX_CHANNEL_CEK", "require"))
    if cek_mode != "off":
        from types import SimpleNamespace

        from ux_channel.cek.host_adapter import apply_host_adapter

        cfg = mount_config
        if cfg is None:
            caps = getattr(reg, "_caps", None)
            prev = tuple(options.get("previous_secrets") or ())
            if not prev:
                prev = tuple(
                    s.strip()
                    for s in (os.environ.get("UX_CHANNEL_PREVIOUS_SECRETS") or "").split(",")
                    if s.strip()
                )
            cfg = SimpleNamespace(
                cek=cek_mode,
                secret=secret or getattr(caps, "secret", None),
                max_cap_age=getattr(caps, "max_age", 3600) or 3600,
                previous_secrets=prev,
            )
        apply_host_adapter(reg, cfg)

    # Wave 1: WS rate limits + Redis ticket revocation
    if mount_config is not None:
        from ux_channel.transport.ws_limits import ws_limiter_from_config

        # A limiter that cannot be built fails boot; it never runs unlimited.
        reg.ws_limiter = ws_limiter_from_config(mount_config, redis_url=redis_url)
    if redis_url:
        from ux_channel.devtools.ticket_revoke import revocations_from_config

        try:
            reg.revocations = revocations_from_config(mount_config, redis_url=redis_url)
        except ImportError:
            # A per-process list misses other workers' revokes: development only.
            if env == "production":
                raise
            logging.getLogger("ux_channel.host.factory").warning(
                "the redis extra is missing: ticket revokes stay per-process"
            )

    if app is not None and host:
        # Always pass config when available (FastAPI + Starlette parity)
        if mount_config is not None:
            hub.mount(host, app, reg, path=mount_path, config=mount_config, **mount_options)
        else:
            hub.mount(host, app, reg, path=mount_path, **mount_options)

    # Process concurrency policy from config / kwargs (opt-in/out, defaults on)
    try:
        from ux_channel.transport.concurrency import configure_concurrency, get_concurrency_settings
        from ux_channel.wire import configure_wire as _configure_wire

        cfg_parallel = getattr(config, "parallel_enabled", None) if config is not None else None
        cfg_workers = getattr(config, "max_parallel_workers", None) if config is not None else None
        cfg_min = getattr(config, "parallel_min_items", None) if config is not None else None
        cfg_batch_p = getattr(config, "batch_parallel", None) if config is not None else None
        cfg_batch_lim = getattr(config, "batch_parallel_limit", None) if config is not None else None
        cfg_flight = getattr(config, "max_in_flight", None) if config is not None else None
        # kwargs max_in_flight wins over config
        flight = max_in_flight if max_in_flight is not None else cfg_flight
        # env default for max_in_flight when still None
        if flight is None:
            flight = get_concurrency_settings().max_in_flight
        configure_concurrency(
            parallel_enabled=cfg_parallel,
            max_workers=cfg_workers,
            min_items_for_parallel=cfg_min,
            batch_parallel=cfg_batch_p,
            batch_parallel_limit=cfg_batch_lim,
            max_in_flight=flight,
        )
        max_in_flight = flight
        eng = getattr(config, "wire_engine", None) if config is not None else None
        if eng:
            _configure_wire(engine=eng)
    except Exception:
        logging.getLogger("ux_channel.host.factory").exception(
            "concurrency/wire configure failed"
        )
        env = getattr(config, "environment", None) if config is not None else None
        if env == "production":
            raise

    if max_in_flight is not None and max_in_flight > 0:
        from ux_channel.security.bulkhead import install_bulkhead
        install_bulkhead(reg, max_in_flight=max_in_flight)

    # observe=otel → soft-attach OpenTelemetry if installed
    cfg_obs = mount_config or config
    if cfg_obs is not None and str(getattr(cfg_obs, "observe", "") or "").lower() == "otel":
        try:
            from ux_channel.devtools.otel import attach_otel, setup_otel
            from ux_channel.devtools.trace import get_tracer

            setup_otel(service_name="ux_channel")
            ok = attach_otel(get_tracer())
            if not ok:
                logging.getLogger("ux_channel.host.factory").warning(
                    "observe=otel but OpenTelemetry attach failed "
                    "(install ux-channel[otel])"
                )
        except Exception as exc:
            logging.getLogger("ux_channel.host.factory").warning(
                "observe=otel attach error: %s", exc
            )

    # Importing transport.push at module level loads transport/__init__.py,
    # which pulls the outbox and the wire codec. Keep this local.
    from ux_channel.transport.push import (
        PushBus,
        _live_buses,
        attach_push_bus,
        get_push_bus,
        set_push_bus,
    )

    # mount_channel may already have attached a bus. A bus owned by another
    # channel stays untouched; this channel gets a new one. get_push_bus()
    # raises once two channels are live, so don't call it in that case.
    bus = getattr(reg, "push_bus", None)
    if not isinstance(bus, PushBus):
        bus = PushBus() if _live_buses() else get_push_bus()
    elif getattr(bus, "_owner", None) not in (None, id(reg)):
        bus = PushBus()
    cfg_bus = mount_config or config
    if cfg_bus is None:
        # A channel with no policy is off. Strict is opt-in.
        bus.morph_html_policy = "off"
        bus.navigate_allowed_hosts = ()
    else:
        raw_policy = getattr(cfg_bus, "morph_html_policy", None)
        if raw_policy is None:
            bus.morph_html_policy = "off"
        elif raw_policy not in ("off", "strict"):
            raise ValueError('morph_html_policy must be "off" or "strict"')
        else:
            bus.morph_html_policy = raw_policy
        bus.navigate_allowed_hosts = tuple(
            getattr(cfg_bus, "navigate_allowed_hosts", ()) or ()
        )
    bus._policy_bound = True
    bus._owner = id(reg)
    # Only the first live channel installs the process bus. A second call to
    # set_push_bus would make get_push_bus() point at the newcomer.
    if not any(other is not bus for other in _live_buses()):
        if get_push_bus() is not bus:
            set_push_bus(bus)
    attach_push_bus(reg, bus)

    set_hub(hub)
    return reg, hub
