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

See: docs/SSE.md, docs/WEBSOCKET.md, docs/COURSE.md.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections import defaultdict
from typing import Any, DefaultDict, Dict, Iterable, List, Mapping, Optional

logger = logging.getLogger("ux_channel.host.live")


class LivePlane:
    def __init__(self, channel: Any) -> None:
        self.ch = channel
        self._lock = threading.Lock()
        self._bindings: Dict[str, List[str]] = {}
        self._presence: DefaultDict[str, Dict[str, float]] = defaultdict(dict)
        self._seq: Dict[str, int] = {}
        # Topics being painted for an action, with the regions asked for meanwhile.
        self._asked: Dict[str, Optional[Dict[str, None]]] = {}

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

    def publish_newest(self, topic: str, uids: Iterable[str]) -> None:
        """The push of an action: the last one on a topic shows the newest state.

        One painting per topic at a time. An action that comes meanwhile does not wait:
        its regions are painted after it, in a thread of their own.
        """
        with self._lock:
            if topic in self._asked:
                self._asked[topic] = {**(self._asked[topic] or {}), **dict.fromkeys(uids)}
                return
            self._asked[topic] = None
        try:
            self.publish(topic, *uids, wait=False)
        finally:
            with self._lock:
                more = self._asked[topic] is not None
                if not more:
                    del self._asked[topic]
            if more:
                try:
                    threading.Thread(
                        target=self._publish_asked, args=(topic,), name="ux-live-push", daemon=True
                    ).start()
                except RuntimeError:  # no thread to be had: later than asked is better than never
                    self._publish_asked(topic)

    def _publish_asked(self, topic: str) -> None:
        while True:
            with self._lock:
                uids = self._asked[topic]
                if uids is None:
                    del self._asked[topic]
                    return
                self._asked[topic] = None
            try:
                self.publish(topic, *uids, wait=False)
            except Exception:
                logger.warning("push after an action failed topic=%s", topic, exc_info=True)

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

        uids: list[str] = list(self.regions_for(topic))
        for u in extra_uids:
            if u is None:
                continue
            s = str(u.uid) if hasattr(u, "uid") and not isinstance(u, str) else str(u)
            if s not in uids:
                uids.append(s)
        if result is None:
            if not uids:
                # empty success — still useful as heartbeat
                result = Result.success()
            else:
                # An empty context: everyone on the topic sees this, so nothing of the actor may be in it.
                result = contextvars.Context().run(self.ch.refresh, *uids, scope=scope)
                if not result.ok:  # no region could be painted; the log has why
                    return 0
                if notice and hasattr(result, "ops"):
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


def touch_presence(topic: str, client_id: str, *, ttl_s: float = 60) -> int:
    """Record a live subscriber; returns approximate count for topic."""
    now = time.time()
    ttl = _presence_ttl(ttl_s)
    with _global_presence_lock:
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
        for topic in list(_global_presence):
            _purge_expired(_global_presence[topic], now)
            if not _global_presence[topic]:
                _global_presence.pop(topic, None)
        return {t: len(b) for t, b in _global_presence.items()}


def attach_live(channel: Any) -> LivePlane:
    plane = LivePlane(channel)
    channel.live = plane
    return plane
