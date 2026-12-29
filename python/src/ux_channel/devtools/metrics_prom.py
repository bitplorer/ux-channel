"""Prometheus metrics sink (optional)."""

from __future__ import annotations

import re
import threading
from typing import Dict


class PrometheusMetrics:
    """Minimal counters/summaries without requiring prometheus_client at import."""

    def __init__(self) -> None:
        self.counters: Dict[str, float] = {}
        self.timings: Dict[str, tuple[float, int]] = {}  # sum, count
        self._owners: Dict[str, tuple[str, str]] = {}  # the metric and kind of each name in the text
        self._lock = threading.Lock()

    def _claim(self, key: str, kind: str, *suffixes: str) -> None:
        """A name in the text is of one metric only, as in prometheus_client."""
        name = key.partition("{")[0]
        series = [name, *(name + suffix for suffix in suffixes)]
        for s in series:
            owner, its_kind = self._owners.get(s, (name, kind))
            if (owner, its_kind) != (name, kind):
                raise ValueError(f"metric {name!r}, a {kind}: {s!r} is taken by the {its_kind} {owner}")
        self._owners.update(dict.fromkeys(series, (name, kind)))

    def incr(self, name: str, value: float = 1.0, **tags: str) -> None:
        key = _key(name, tags)
        with self._lock:
            self._claim(key, "counter")
            self.counters[key] = self.counters.get(key, 0.0) + value

    def timing(self, name: str, ms: float, **tags: str) -> None:
        key = _key(name, tags)
        with self._lock:
            self._claim(key, "summary", "_sum", "_count")
            total, count = self.timings.get(key, (0.0, 0))
            self.timings[key] = (total + ms, count + 1)

    def render_prometheus(self) -> str:
        with self._lock:
            samples = [(*k.partition("{"), "counter", {"": v}) for k, v in self.counters.items()]
            samples += [
                (*k.partition("{"), "summary", {"_sum": total, "_count": count})
                for k, (total, count) in self.timings.items()
            ]
        lines = []
        last = None
        for name, brace, labels, kind, values in sorted(samples, key=lambda s: s[:3]):
            if name != last:
                lines.append(f"# TYPE {name} {kind}")
                last = name
            lines.extend(f"{name}{suffix}{brace}{labels} {value}" for suffix, value in values.items())
        return "\n".join(lines) + "\n"


def _name(text: str) -> str:
    """A valid name for a metric or a label."""
    text = re.sub("[^a-zA-Z0-9_]", "_", text)
    return f"_{text}" if text[:1].isdigit() else text


def _escaped(value: object) -> str:
    return str(value).replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def _key(name: str, tags: dict) -> str:
    if not tags:
        return _name(name)
    inner = ",".join(f'{_name(k)}="{_escaped(v)}"' for k, v in sorted(tags.items()))
    return f"{_name(name)}{{{inner}}}"


def metrics_asgi_app(metrics: "PrometheusMetrics | None" = None):
    """
    Return a minimal ASGI app that serves Prometheus text if metrics provided.

    Mount via Starlette/FastAPI as needed, or use host GET /ux-channel/metrics.
    """
    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        body = b""
        if metrics is not None and hasattr(metrics, "render"):
            try:
                body = metrics.render().encode("utf-8")
            except Exception:
                body = b"# metrics unavailable\n"
        elif metrics is not None and hasattr(metrics, "to_prometheus"):
            body = str(metrics.to_prometheus()).encode("utf-8")
        else:
            body = b"# uxchannel metrics not configured\n"
        await send({"type": "http.response.start", "status": 200,
                    "headers": [[b"content-type", b"text/plain; version=0.0.4"]]})
        await send({"type": "http.response.body", "body": body})
    return app
