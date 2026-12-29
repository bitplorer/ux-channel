"""Wave G \u2014 Deterministic session recorder / replay."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping


@dataclass
class SessionEvent:
    kind: str  # "intent" | "result" | "event" | "hello" | "note"
    at: float
    payload: dict[str, Any]
    peer: str | None = None

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "kind": self.kind,
            "at": self.at,
            "payload": self.payload,
        }
        if self.peer:
            body["peer"] = self.peer
        return body

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SessionEvent":
        return cls(
            kind=str(data["kind"]),
            at=float(data.get("at") or 0),
            payload=dict(data.get("payload") or {}),
            peer=data.get("peer"),
        )


def _outline(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The names in an Intent, a Result or a hello. The client writes them too, so no other text."""
    from ux_channel.devtools.trace import _name

    out: dict[str, Any] = {k: _name(payload.get(k)) for k in ("action", "request_id")}
    out["ok"] = payload.get("ok")
    if isinstance(payload.get("error"), Mapping):
        out["error"] = {"code": _name(payload["error"].get("code"))}
    if isinstance(payload.get("ops"), list):
        out["ops"] = [{"op": _name(o.get("op"))} for o in payload["ops"] if isinstance(o, Mapping)]
    if isinstance(payload.get("surfaces"), list):
        out["surfaces"] = [s for s in payload["surfaces"] if _name(s)]
    return {k: v for k, v in out.items() if v is not None}


@dataclass
class SessionRecorder:
    session_id: str
    events: list[SessionEvent] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    payloads: bool = True  # False: names only, as the trace does

    def record(
        self,
        kind: str,
        payload: Mapping[str, Any],
        *,
        peer: str | None = None,
        at: float | None = None,
    ) -> None:
        """Keep one event, without Caps and other secrets."""
        from ux_channel.devtools.trace import MAX_NAME, TraceConfig, _name, _redact, _shown

        if self.payloads:
            payload, peer = _redact(payload, TraceConfig.redact_keys), _shown(peer, MAX_NAME)
        else:
            payload, peer = _outline(payload), _name(peer)
        self.events.append(
            SessionEvent(
                kind=kind,
                at=at if at is not None else time.time(),
                payload=payload,
                peer=peer,
            )
        )

    def record_intent(self, intent: Mapping[str, Any], *, peer: str | None = None) -> None:
        self.record("intent", intent, peer=peer)

    def record_result(self, result: Mapping[str, Any], *, peer: str | None = None) -> None:
        self.record("result", result, peer=peer)

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": "1",
            "session_id": self.session_id,
            "meta": dict(self.meta),
            "events": [e.to_dict() for e in self.events],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SessionRecorder":
        return cls(
            session_id=str(data.get("session_id") or "unknown"),
            events=[SessionEvent.from_dict(e) for e in (data.get("events") or [])],
            meta=dict(data.get("meta") or {}),
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "SessionRecorder":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)

    def iter_intents(self) -> Iterable[dict[str, Any]]:
        for e in self.events:
            if e.kind == "intent":
                yield e.payload

    def iter_results(self) -> Iterable[dict[str, Any]]:
        for e in self.events:
            if e.kind == "result":
                yield e.payload
