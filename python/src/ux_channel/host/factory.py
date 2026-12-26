"""
High-level factory — production and development bootstrap.

With a Redis URL every store the app did not pass is a Redis store; see
``connect_stores`` (requires the redis package).
"""

from __future__ import annotations

import logging
import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Optional, Tuple

if TYPE_CHECKING:
    pass

from ux_channel.host.registry import ActionRegistry


def resolve_redis_url(redis_url: str | None, config: Any = None) -> str | None:
    """The one Redis URL every backend uses: ``redis_url=`` > config > env ``REDIS_URL``."""
    if redis_url is None and config is not None:
        redis_url = getattr(config, "redis_url", None) or None
    if not isinstance(redis_url, (str, type(None))):
        raise TypeError(
            f"redis_url= takes a URL, not a {type(redis_url).__name__}. To use a client of your "
            "own, pass stores made with it, such as nonce_store=RedisNonceStore(client)"
        )
    return redis_url or os.environ.get("REDIS_URL") or None


def connect_stores(registry: ActionRegistry, config: Any, *, redis_url: str | None = None) -> None:
    """Give ``registry`` each store the app did not, all on the one Redis if there is a URL.

    A registry with a config, ``create_channel``, ``Channel`` and both mounts call this, so
    every way to start has the same stores. The first call settles ``registry.redis_url``;
    what is built later (rooms, outbox, MCP sessions, state, push, ``/ws`` and room limits)
    reads it there. A later call that names another URL raises ``ValueError``, and so does
    a production ``config`` whose workers would not share the stores.
    """
    named = redis_url or getattr(config, "redis_url", None)
    place = (
        "redis_url=" if redis_url
        else "the registry's config" if config is registry.config
        else "the config given to Channel or the mount"
    )
    if registry._redis_url_from is None:
        registry.redis_url = resolve_redis_url(redis_url, config)
        registry._redis_url_from = place if named else "REDIS_URL"
    elif named and named != registry.redis_url:
        uses = (
            f"uses the Redis URL from {registry._redis_url_from}"
            if registry.redis_url
            else "was started without a Redis URL"
        )
        # Never the URLs: they can hold a password.
        raise ValueError(f"this registry {uses}, but {place} names another one. Give both the same")
    url = registry.redis_url

    from ux_channel.devtools.ticket_revoke import MemoryRevocationStore, RedisRevocationStore

    if url:
        from ux_channel.redis_extra import (
            RedisIdempotencyStore as Idempotency,
            RedisNonceStore as Nonce,
        )
    else:
        from ux_channel.host.idempotency import MemoryIdempotencyStore as Idempotency
        from ux_channel.host.nonce import MemoryNonceStore as Nonce
    where = (url,) if url else ()
    if registry.nonce_store is None:
        registry.nonce_store = Nonce(*where)
    if registry.idempotency_store is None:
        registry.idempotency_store = Idempotency(*where)
    if url and isinstance(registry.revocations.store, MemoryRevocationStore):
        registry.revocations.store = RedisRevocationStore(url)
    # Each call, as Channel and every mount accept tickets by the config they were given.
    registry.revocations.cover(config)
    if registry.action_limiter is None:
        from ux_channel.security.ratelimit import action_limiter

        registry.action_limiter = action_limiter(registry.config or config, redis_url=url)
    registry.check_stores(config)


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
        given = {
            "secret": secret,
            "environment": environment,
            "require_cap": require_cap,
            "expose_internal_errors": expose_internal_errors,
        }
        clash = [k for k, v in given.items() if v is not None and v != getattr(config, k)]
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

    if config is not None:
        # ch.config names the URL that is used, whichever way it was given.
        url = resolve_redis_url(redis_url, config)
        if url != config.redis_url:
            config = replace(config, redis_url=url)
    nonce_store = options.pop("nonce_store", None)
    idempotency_store = options.pop("idempotency_store", None)
    auth_resolver = options.pop("auth_resolver", None)

    if config is not None:
        if options:
            known = [k for k in options if k in ChannelConfig.__dataclass_fields__]
            if known:
                raise TypeError(f"{', '.join(known)}: set it on the ChannelConfig")
            raise TypeError(f"{', '.join(options)}: unknown option")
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
                redis_url=resolve_redis_url(redis_url),
                **options,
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
            connect_stores(reg, None, redis_url=redis_url)
            mount_path = path
            mount_config = None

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
        new_registry_bus,
        set_push_bus,
    )

    # mount_channel may already have attached a bus. A bus owned by another
    # channel stays untouched; this channel gets a new one. get_push_bus()
    # raises once two channels are live, so don't call it in that case.
    bus = getattr(reg, "push_bus", None)
    if not isinstance(bus, PushBus):
        bus = new_registry_bus(reg)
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
