"""
Live plane — in-process topic → region bindings.

First principles
----------------
``ch.live.bind("rates", ticker_region)`` records which regions to refresh
when something **publishes** to a topic **inside this process**.

It is **not**:

- Redis pub/sub
- SSE/WebSocket subscribe (clients use push topics + tickets)
- A guarantee across Gunicorn workers

Multi-worker live updates: publish a Result on this channel's push bus
with a Redis backend; each worker applies or forwards as configured.

See: python/docs/asgi/SSE.md, python/docs/asgi/WEBSOCKET.md, python/docs/start/COURSE.md.
"""
from __future__ import annotations

import contextvars
import itertools
import threading
import time
from collections import defaultdict
from typing import Any, DefaultDict, Dict, Iterable, List, Mapping, Optional


class _Order:
    """What went out on a topic while something is painted for it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.paintings = 0
        self.sent: Dict[str, int] = {}  # morph target → number of its newest painting


class LivePlane:
    def __init__(self, channel: Any) -> None:
        self.ch = channel
        self._lock = threading.Lock()
        self._bindings: Dict[str, List[str]] = {}
        self._presence: DefaultDict[str, Dict[str, float]] = defaultdict(dict)
        self._seq: Dict[str, int] = {}
        self._numbers = itertools.count(1)
        self._order: Dict[str, _Order] = {}

    def bind(self, topic: str, *uids: Any) -> "LivePlane":
        """Declare regions that refresh when ``topic`` is published."""
        resolved: list[str] = []
        for u in uids:
            if u is None:
                continue
            if hasattr(u, "uid") and not isinstance(u, str):
                resolved.append(str(u.uid))
            else:
                resolved.append(str(u))
        with self._lock:
            cur = list(self._bindings.get(topic, []))
            for r in resolved:
                if r not in cur:
                    cur.append(r)
            self._bindings[topic] = cur
        return self

    def unbind(self, topic: str, *uids: str) -> None:
        with self._lock:
            if not uids:
                self._bindings.pop(topic, None)
                return
            cur = [u for u in self._bindings.get(topic, []) if u not in uids]
            if cur:
                self._bindings[topic] = cur
            else:
                self._bindings.pop(topic, None)

    def bindings(self) -> dict[str, list[str]]:
        with self._lock:
            return {k: list(v) for k, v in self._bindings.items()}

    def regions_for(self, topic: str) -> list[str]:
        with self._lock:
            return list(self._bindings.get(topic, ()))

    def next_seq(self, topic: str) -> int:
        with self._lock:
            n = int(self._seq.get(topic, 0)) + 1
            self._seq[topic] = n
            return n

    def publish_newest(self, topic: str, *uids: Any) -> None:
        """The push of an action: an older painting of a region does not replace a newer one.

        Paintings are numbered as they start, so the highest number saw the newest state.
        No lock is held while the app's ``render`` runs.
        """
        with self._lock:
            order = self._order.setdefault(topic, _Order())
            order.paintings += 1
            number = next(self._numbers)
        try:
            result = self._paint(topic, uids)
            if not result.ok:
                return
            body = result.to_dict()
            with order.lock:
                # Only a morph replaces what an older one showed. Other ops always go out.
                ops = [
                    op
                    for op in body["ops"]
                    if op["op"] != "morph" or order.sent.get(op["target"], 0) < number
                ]
                if ops or not body["ops"]:
                    self.publish(topic, result={**body, "ops": ops}, wait=False)
                    order.sent.update({op["target"]: number for op in ops if op["op"] == "morph"})
        finally:
            with self._lock:
                order.paintings -= 1
                if not order.paintings:
                    del self._order[topic]

    def _paint(
        self, topic: str, extra_uids: Iterable[Any], scope: Optional[Mapping[str, Any]] = None
    ) -> Any:
        """The bound regions and ``extra_uids``, as for nobody."""
        from ux_channel.protocol.types import Result

        uids: list[str] = list(self.regions_for(topic))
        for u in extra_uids:
            if u is None:
                continue
            s = str(u.uid) if hasattr(u, "uid") and not isinstance(u, str) else str(u)
            if s not in uids:
                uids.append(s)
        if not uids:
            # empty success — still useful as heartbeat
            return Result.success()
        # An empty context: everyone on the topic sees this, so nothing of the actor may be in it.
        result = contextvars.Context().run(self.ch.refresh, *uids, scope=scope)
        result.meta.pop("refresh_errors", None)  # the readers cannot do anything with it
        return result

    def publish(
        self,
        topic: str,
        *extra_uids: Any,
        result: Any = None,
        notice: Optional[str] = None,
        scope: Optional[Mapping[str, Any]] = None,
        wait: bool = True,
    ) -> int:
        """
        Publish a Result to ``topic``.

        If ``result`` is None, builds ``ch.refresh(*bound, *extra)`` as for nobody: no
        principal, session value or ContextVar of an action that calls this. What the
        painting needs to know, such as whose private topic it is, goes in ``scope``.

        In a thread this waits until Redis has the push, unless ``wait=False``.
        """
        from ux_channel.protocol.types import Result

        if result is None:
            result = self._paint(topic, extra_uids, scope)
            if not result.ok:  # no region could be painted; the log has why
                return 0
            if notice and result.ops:
                # append toast if builder available
                try:
                    from ux_channel.protocol.ops import toast

                    result = Result(
                        ok=getattr(result, "ok", True),
                        ops=list(result.ops) + [toast(notice)],
                        error=getattr(result, "error", None),
                        meta=dict(getattr(result, "meta", None) or {}),
                        v=getattr(result, "v", "1"),
                    )
                except Exception:
                    pass
        if not isinstance(result, Result) and not isinstance(result, dict):
            raise TypeError("live.publish expects Result, dict, or region uids")
        body = result.to_dict() if isinstance(result, Result) else dict(result)
        meta = dict(body.get("meta") or {})
        meta["seq"] = self.next_seq(topic)
        meta["topic"] = topic
        body["meta"] = meta
        bus = self.ch.push_bus
        return (bus.publish if wait else bus.publish_soon)(topic, body)

    # --- presence (Wave 2 / 5) ---------------------------------------------

    def presence_touch(self, topic: str, client_id: str, *, ttl_s: float = 60) -> int:
        """Record a subscriber heartbeat; returns approx live count."""
        return touch_presence(topic, client_id, ttl_s=ttl_s)

    def presence_count(self, topic: str) -> int:
        return presence_count(topic)

    def presence_snapshot(self) -> dict[str, int]:
        return presence_snapshot()


# Process-wide presence (ASGI has registry, not always Channel)
_global_presence: DefaultDict[str, Dict[str, float]] = defaultdict(dict)
_global_presence_lock = threading.Lock()
_purge_topics_at = 1000


def _presence_ttl(ttl_s: float) -> float:
    """Honor the caller TTL. Zero or negative expires on the next read."""
    try:
        return max(0.0, float(ttl_s))
    except (TypeError, ValueError):
        return 60.0


def _purge_expired(bucket: Dict[str, float], now: float) -> None:
    dead = [k for k, exp in bucket.items() if exp <= now]
    for k in dead:
        del bucket[k]


def _purge_topics(now: float) -> None:
    """Forget the topics nobody is on any more. Caller holds the lock."""
    for topic in list(_global_presence):
        _purge_expired(_global_presence[topic], now)
        if not _global_presence[topic]:
            del _global_presence[topic]


def touch_presence(topic: str, client_id: str, *, ttl_s: float = 60) -> int:
    """Record a live subscriber; returns approximate count for topic."""
    global _purge_topics_at
    now = time.time()
    ttl = _presence_ttl(ttl_s)
    with _global_presence_lock:
        if len(_global_presence) >= _purge_topics_at:  # not for each new topic: it reads all of them
            _purge_topics(now)
            _purge_topics_at = 1000 + 2 * len(_global_presence)
        bucket = _global_presence[topic]
        _purge_expired(bucket, now)
        if ttl > 0:
            bucket[client_id] = now + ttl
        else:
            bucket.pop(client_id, None)
        if not bucket:
            _global_presence.pop(topic, None)
            return 0
        return len(bucket)


def presence_count(topic: str) -> int:
    now = time.time()
    with _global_presence_lock:
        bucket = _global_presence.get(topic)
        if not bucket:
            return 0
        _purge_expired(bucket, now)
        if not bucket:
            _global_presence.pop(topic, None)
            return 0
        return len(bucket)


def presence_snapshot() -> dict[str, int]:
    now = time.time()
    with _global_presence_lock:
        _purge_topics(now)
        return {t: len(b) for t, b in _global_presence.items()}


def attach_live(channel: Any) -> LivePlane:
    plane = LivePlane(channel)
    channel.live = plane
    return plane
