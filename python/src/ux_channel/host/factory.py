"""
How a registry gets its config and stores, whichever way it is started.

With a Redis URL every store the app did not pass is a Redis store; see
``connect_stores`` (requires the redis package).
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from ux_channel._version import INSTALL
from ux_channel.host.nonce import require_shared_stores
from ux_channel.host.registry import ActionRegistry


def resolve_redis_url(config: Any = None) -> str | None:
    """The one Redis URL every backend uses: config, ``""`` for none > env ``REDIS_URL``."""
    url = getattr(config, "redis_url", None)
    if not isinstance(url, (str, type(None))):
        raise TypeError(
            f"redis_url= takes a URL, not a {type(url).__name__}. To use a client of your "
            "own, pass stores made with it, such as nonce_store=RedisNonceStore(client)"
        )
    return (os.environ.get("REDIS_URL") if url is None else url) or None


def redis_prefix(config: Any) -> str:
    """What every Redis key and pub/sub channel starts with: config > env ``UX_CHANNEL_REDIS_PREFIX`` > ``uidch``."""
    prefix = getattr(config, "redis_prefix", None)
    if prefix is None:
        prefix = os.environ.get("UX_CHANNEL_REDIS_PREFIX") or "uidch"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", prefix):
        raise ValueError(f"redis_prefix must be letters, digits, _ - and . only, not {prefix!r}")
    return prefix


def state_file(config: Any, state: Any = None) -> str | None:
    """The file of ``ch.state``, or ``None``: what the code names wins over the environment.

    The code names ``state=``, or Redis or a file on the config. ``ValueError`` if it names
    ``state=`` and a file, or if the environment has to decide and names both.
    """
    if os.environ.get("UXCOMPOSE_STATE_STORE"):
        raise ValueError("UXCOMPOSE_STATE_STORE has a new name: set UX_CHANNEL_STATE_FILE instead")
    if state is not None and config.state_file:
        raise ValueError("state= and state_file on the ChannelConfig (UX_CHANNEL_STATE_FILE in from_env) both say where ch.state is kept: give one")
    if state is not None or config.state_file is not None or config.redis_url:
        return config.state_file or None
    path = os.environ.get("UX_CHANNEL_STATE_FILE") or None
    if path and resolve_redis_url(config):
        raise ValueError(
            "REDIS_URL and UX_CHANNEL_STATE_FILE both say where ch.state is kept: unset one, "
            "or choose with redis_url= or state_file= on the ChannelConfig"
        )
    return path


def _configure_process(config: Any) -> None:
    """Parallel limits and JSON engine: one set for the whole process, ``None`` leaves it as it is."""
    try:
        from ux_channel.transport.concurrency import configure_concurrency
        from ux_channel.wire import configure_wire

        configure_concurrency(
            parallel_enabled=config.parallel_enabled,
            max_workers=config.max_parallel_workers,
            min_items_for_parallel=config.parallel_min_items,
            batch_parallel=config.batch_parallel,
            batch_parallel_limit=config.batch_parallel_limit,
        )
        if config.wire_engine:
            configure_wire(engine=config.wire_engine)
    except Exception:
        logging.getLogger("ux_channel.host.factory").exception(
            "concurrency/wire configure failed"
        )
        if config.environment == "production":
            raise


def _export_to_otel() -> None:
    """``observe="otel"``: attach OpenTelemetry if it is installed."""
    logger = logging.getLogger("ux_channel.host.factory")
    try:
        from ux_channel.devtools.otel import attach_otel, setup_otel
        from ux_channel.devtools.trace import get_tracer

        setup_otel(service_name="ux_channel")
        if not attach_otel(get_tracer()):
            logger.warning(
                "observe=otel but OpenTelemetry attach failed (%s)",
                INSTALL.format("otel"),
            )
    except Exception as exc:
        logger.warning("observe=otel attach error: %s", exc)


def connect_stores(
    registry: ActionRegistry,
    config: Any,
) -> Any:
    """Settle the one config of ``registry``, apply it, connect the stores, and return that config.

    A registry with a config, ``Channel.from_registry`` and both mounts call this, so
    every way to start has the same rules and stores. The first call decides: a registry
    without a config takes ``config``, or stays without one. Later calls only refuse a
    config that says something else. Each store the app did not give is on the one Redis
    if there is a URL; what is built later (rooms, outbox, MCP sessions, state, push,
    ``/ws`` and room limits) reads ``registry.redis_url`` and ``registry.redis_prefix``.

    ``ValueError`` also for a config that ``validate()`` refuses, and for a production config
    whose workers would not share the stores.
    A refused config leaves the registry as it was.
    """
    if config is not None and config is not registry.config:
        config.validate()
    registry.refuse_other_config(config)
    if registry._stores_connected:
        return registry.config
    url = resolve_redis_url(config)

    from ux_channel.devtools.ticket_revoke import MemoryRevocationStore, RedisRevocationStore

    if url:
        from ux_channel.redis_extra import (
            RedisIdempotencyStore as Idempotency,
            RedisNonceStore as Nonce,
        )
    else:
        from ux_channel.host.idempotency import MemoryIdempotencyStore as Idempotency
        from ux_channel.host.nonce import MemoryNonceStore as Nonce
    prefix = redis_prefix(config)
    nonces, keys = registry.nonce_store, registry.idempotency_store
    if nonces is None:
        nonces = Nonce(url, prefix=f"{prefix}:nonce:") if url else Nonce()
    if keys is None:
        keys = Idempotency(url, prefix=f"{prefix}:idem:") if url else Idempotency()
    revoked = registry.revocations.store
    if url and isinstance(revoked, MemoryRevocationStore):
        revoked = RedisRevocationStore(url, prefix=f"{prefix}:revoke:")
    limiter = registry.action_limiter
    if limiter is None:
        from ux_channel.security.ratelimit import action_limiter

        limiter = action_limiter(config, redis_url=url)
    max_in_flight = config.max_in_flight if config is not None else None
    if max_in_flight is None:
        from ux_channel.transport.concurrency import get_concurrency_settings

        max_in_flight = get_concurrency_settings().max_in_flight
    limited = max_in_flight is not None and max_in_flight > 0
    if config is not None:
        if config.environment == "production":
            require_shared_stores(config, nonces, keys)
        _configure_process(config)
        registry._take_config(config)

    # Nothing below can refuse.
    registry._stores_connected = True
    registry.redis_url, registry.redis_prefix = url, prefix
    registry.nonce_store, registry.idempotency_store = nonces, keys
    registry.revocations.store = revoked
    registry.revocations.cover(config)
    registry.action_limiter = limiter
    if limited:
        from ux_channel.security.bulkhead import install_bulkhead

        install_bulkhead(registry, max_in_flight=max_in_flight)
    if config is not None and str(config.observe or "").lower() == "otel":
        _export_to_otel()
    return registry.config
