"""Host-side PeerHello session + negotiate_ops integration.

Stores the last PeerHello per session and projects Result.ops to
surfaces the peer actually advertised.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from ux_channel.enhance.negotiation import (
    PeerHello,
    SurfaceSet,
    negotiate_ops,
)


@dataclass
class PeerSession:
    """One peer connection's negotiated surface set."""

    peer_id: str | None = None
    hello: PeerHello | None = None
    surfaces: SurfaceSet = field(default_factory=SurfaceSet)
    warnings: list[str] = field(default_factory=list)
    used: float = 0.0  # time.monotonic() of its last hello or result
    address: str | None = None  # of its first hello; None: not counted

    def accept_hello(self, data: Mapping[str, Any] | PeerHello) -> PeerHello:
        if isinstance(data, PeerHello):
            hello = data
        else:
            hello = PeerHello.from_dict(dict(data))
        self.hello = hello
        self.surfaces = hello.surface_set()
        if hello.peer_id:
            self.peer_id = hello.peer_id
        return hello

    def project_ops(
        self,
        ops: list[dict[str, Any]],
        *,
        drop_unknown: bool = True,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        emitted, warnings = negotiate_ops(ops, self.surfaces, drop_unknown=drop_unknown)
        self.warnings = warnings
        return emitted, warnings

    def project_result(
        self,
        result: Mapping[str, Any],
        *,
        drop_unknown: bool = True,
    ) -> dict[str, Any]:
        out = dict(result)
        ops = list(out.get("ops") or [])
        if ops:
            emitted, _ = self.project_ops(ops, drop_unknown=drop_unknown)
            out["ops"] = emitted
        return out


@dataclass
class HandshakeRegistry:
    """Map session_id \u2192 PeerSession."""

    sessions: dict[str, PeerSession] = field(default_factory=dict)  # longest unused first
    max_sessions: int = 2_000
    max_per_address: int = 200  # so one address alone cannot fill the table
    idle_s: float = 600.0  # unused this long, it may make room for a new one
    _lock: Any = field(default_factory=threading.Lock, repr=False, compare=False)

    def accept_hello(
        self, session_id: str, data: Mapping[str, Any] | PeerHello, *, address: str | None = None
    ) -> PeerHello:
        """Keep the session. ``OverflowError`` for a new one when no place is free.

        Only a session unused for ``idle_s`` makes room, and at the limit of an address
        only one of its own.
        """
        sess = PeerSession(used=time.monotonic(), address=address)
        hello = sess.accept_hello(data)  # raises before anything is kept
        with self._lock:
            known = self.sessions.get(session_id)
            if known is not None:
                sess.address = known.address
                del self.sessions[session_id]
            else:
                own = [k for k, s in self.sessions.items() if address and s.address == address]
                full = own if len(own) >= self.max_per_address else self.sessions
                if full is own or len(full) >= self.max_sessions:
                    oldest = next(iter(full))
                    if sess.used - self.sessions[oldest].used < self.idle_s:
                        raise OverflowError("too many sessions in use")
                    del self.sessions[oldest]
            self.sessions[session_id] = sess
        return hello

    def project_result(
        self,
        session_id: str | None,
        result: Mapping[str, Any],
        *,
        drop_unknown: bool = True,
    ) -> dict[str, Any]:
        """Project for the session's hello; the classic surfaces if there is none."""
        with self._lock:
            sess = self.sessions.pop(session_id, None)
            if sess is not None:
                sess.used = time.monotonic()
                self.sessions[session_id] = sess  # used last
        return (sess or PeerSession()).project_result(result, drop_unknown=drop_unknown)

    def drop(self, session_id: str) -> None:
        with self._lock:
            self.sessions.pop(session_id, None)
