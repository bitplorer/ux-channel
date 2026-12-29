"""
Server push bus — server-initiated Results.

- In-memory (default): single process
- Redis pub/sub: multi-worker via ux_channel.redis_extra.RedisPushBus
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any, DefaultDict, Optional, Protocol

from ux_channel.protocol.types import Result
from ux_channel.security.security import filter_outbound_ops


class PushBackend(Protocol):
    # Must not block, or have a ``publish_soon`` that does not: ``broadcast=`` pushes of a topic wait for it.
    def publish(self, topic: str, payload: dict) -> int: ...
    # On an event loop it may return a future, done once pushes of other workers arrive.
    def subscribe_local(self, topic: str, queue: asyncio.Queue) -> asyncio.Future | None: ...
    def unsubscribe_local(self, topic: str, queue: asyncio.Queue) -> None: ...


def put_latest(q: asyncio.Queue, payload: Any) -> bool:
    """Put ``payload``; on ``QueueFull`` drop the oldest item and retry once.

    Live UIs prefer *fresh* morphs over silent total loss.
    """
    try:
        q.put_nowait(payload)
        return True
    except asyncio.QueueFull:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(payload)
            return True
        except asyncio.QueueFull:
            return False


def subscriber_loop() -> asyncio.AbstractEventLoop | None:
    """The loop a subscriber reads on, or None outside one."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def deliver(loop: asyncio.AbstractEventLoop | None, q: asyncio.Queue, payload: Any) -> bool:
    """``put_latest`` on the subscriber's loop, from any thread.

    ``asyncio.Queue`` is not thread-safe. A put from another thread (a sync
    action in the threadpool, the Redis listener) stores the item but does not
    wake the loop, so the reader sleeps until its SSE/WS keepalive timeout.
    """
    if loop is None or loop is subscriber_loop():
        return put_latest(q, payload)
    try:
        loop.call_soon_threadsafe(put_latest, q, payload)
    except RuntimeError:  # loop closed: the subscriber is gone
        return False
    return True


class MemoryPushBackend:
    def __init__(self) -> None:
        self._subs: DefaultDict[
            str, dict[asyncio.Queue, asyncio.AbstractEventLoop | None]
        ] = defaultdict(dict)
        self._lock = threading.Lock()

    def publish(self, topic: str, payload: dict) -> int:
        """Fan-out to local SSE/WS queues."""
        with self._lock:
            subs = list(self._subs.get(topic, {}).items())
        return sum(deliver(loop, q, payload) for q, loop in subs)

    def subscribe_local(self, topic: str, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subs[topic][queue] = subscriber_loop()

    def unsubscribe_local(self, topic: str, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subs[topic].pop(queue, None)
            if not self._subs[topic]:
                del self._subs[topic]

    def topics(self) -> list[str]:
        with self._lock:
            return sorted(self._subs.keys())


class PushBus:
    # Stamped by a channel. Absent on a bare bus, which is strict.
    morph_html_policy: str | None

    def __init__(self, backend: Optional[PushBackend] = None) -> None:
        self.backend: PushBackend = backend or MemoryPushBackend()
        # Unset means strict. A channel stamps "off" or "strict"; a bare bus does not.
        self.navigate_allowed_hosts: tuple[str, ...] = ()
        bind = getattr(self.backend, "bind_outbound_filter", None)
        if callable(bind):
            bind(self.filter_payload)

    def outbound_policy(self) -> str:
        """Policy for this bus.

        A missing value is strict (bare ``PushBus`` or a stream with no
        channel). A channel stamps ``off`` or ``strict``. A blank value, or
        any other string, is a configuration error.
        """
        raw = getattr(self, "morph_html_policy", None)
        # No channel stamped this bus. Strict is the unbound default.
        if raw is None:
            return "strict"
        if raw not in ("off", "strict"):
            raise ValueError('morph_html_policy must be "off" or "strict"')
        return str(raw)

    def subscribe(self, topic: str, queue: asyncio.Queue) -> asyncio.Future | None:
        """A future, if any, is done once pushes of other workers arrive too."""
        return self.backend.subscribe_local(topic, queue)

    def unsubscribe(self, topic: str, queue: asyncio.Queue) -> None:
        self.backend.unsubscribe_local(topic, queue)

    def filter_payload(self, body: dict) -> dict:
        """Same outbound filter local ``publish`` uses, for a Redis echo."""
        if not isinstance(body, dict):
            return body
        ops = body.get("ops")
        if ops is None:
            return body
        cleaned = dict(body)
        cleaned["ops"] = filter_outbound_ops(
            ops,
            policy=self.outbound_policy(),
            allowed_hosts=tuple(getattr(self, "navigate_allowed_hosts", ()) or ()),
        )
        return cleaned

    def publish(self, topic: str, result: Result | dict) -> int:
        body = result.to_dict() if isinstance(result, Result) else dict(result)
        return self.backend.publish(topic, self.filter_payload(body))

    def publish_soon(self, topic: str, result: Result | dict) -> int:
        """``publish`` without waiting for Redis, also in a thread. A push that fails is logged."""
        body = result.to_dict() if isinstance(result, Result) else dict(result)
        send = getattr(self.backend, "publish_soon", self.backend.publish)
        return send(topic, self.filter_payload(body))

    def topics(self) -> list[str]:
        b = self.backend
        if hasattr(b, "topics"):
            return b.topics()  # type: ignore[attr-defined]
        return []

    def close(self) -> None:
        """Let the backend send what waits and end its threads, if it has any."""
        close = getattr(self.backend, "close", None)
        if callable(close):
            close()


def stream_filter_args(registry: Any) -> tuple[str, tuple[str, ...]]:
    """Policy and navigate hosts of this channel's config. Without a config the policy is strict."""
    cfg = getattr(registry, "config", None)
    if cfg is None:
        return "strict", ()
    raw = getattr(cfg, "morph_html_policy", None)
    if raw is None:
        policy = "strict"
    elif raw not in ("off", "strict"):
        raise ValueError('morph_html_policy must be "off" or "strict"')
    else:
        policy = str(raw)
    hosts = tuple(getattr(cfg, "navigate_allowed_hosts", ()) or ())
    return policy, hosts


def registry_push_bus(registry: Any) -> PushBus:
    """The one bus of this registry, built on first use: on its Redis and prefix, else in this process.

    A bus that the app set stays, and takes the policy of the config if it has none.
    This settles the config, as a mount does: one that says otherwise later is refused.
    """
    bus = getattr(registry, "push_bus", None)
    if bus is not None and hasattr(bus, "morph_html_policy"):
        return bus
    from ux_channel.host.factory import connect_stores

    connect_stores(registry, None)
    if bus is None:
        if registry.redis_url:
            from ux_channel.redis_extra import RedisPushBus

            bus = RedisPushBus(registry.redis_url, channel_prefix=f"{registry.redis_prefix}:push:")
        else:
            bus = PushBus()
    bus.morph_html_policy, bus.navigate_allowed_hosts = stream_filter_args(registry)
    registry.push_bus = bus
    return bus


def close_channel_at_shutdown(app: Any, registry: Any) -> None:
    """Close the registry's bus, its RTC store and what add-ons keep when *app* shuts down, after its own lifespan.

    Its start runs ``check_start``.

    With more apps on one registry, the last one that runs does it.
    """
    from ux_channel.devtools.doctor import check_start

    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Any):
        try:
            async with inner(app) as state:
                check_start(registry)
                registry.running_apps += 1
                try:
                    yield state
                finally:
                    registry.running_apps -= 1
                    if not registry.running_apps:
                        # Before the app closes what they use; with the bus below 5 seconds in all.
                        await registry.join_actions(3)
        finally:
            if not registry.running_apps:
                # Looked up now: boot may replace the bus, and the store is built on first use.
                own = getattr(registry, "push_bus", None), getattr(registry, "rtc_store", None)
                for part in (*own, *(store for store, _ in registry.kept.values())):
                    if hasattr(part, "close"):
                        try:
                            await asyncio.to_thread(part.close)
                        except Exception:  # the others still have to close
                            logging.getLogger("ux_channel.push").exception("%s failed to close", type(part).__name__)

    app.router.lifespan_context = lifespan
