"""The trace and the session recorder keep plain JSON values without secrets, and for all else a type name."""

from __future__ import annotations

import datetime
import json
import types
from collections import ChainMap, UserDict, UserList, namedtuple
from dataclasses import dataclass

import pytest
from itsdangerous import URLSafeTimedSerializer

from ux_channel import Result
from ux_channel.devtools.trace import ChannelTracer, TraceConfig
from ux_channel.enhance.recorder import SessionRecorder

TICKET = URLSafeTimedSerializer("only for this test").dumps({"sub": "ann", "room": "lobby"})
SECRET = "hunter2"
Login = namedtuple("Login", "name password")


@dataclass
class Account:
    name: str
    password: str


class Told:
    def __repr__(self):
        return f"<Told {SECRET}>"


def traced(detail):
    """What the trace keeps of ``detail``, and its whole export."""
    tracer = ChannelTracer(TraceConfig(enabled=True))
    tracer.emit("custom", "x", detail=detail)
    return tracer.frames()[0].detail, tracer.export_json()


def recorded(detail):
    recorder = SessionRecorder("s")
    recorder.record("note", detail)
    return recorder.events[0].payload, json.dumps(recorder.to_dict())


KEEPERS = pytest.mark.parametrize("keep", [traced, recorded])


# --- what is not detail ------------------------------------------------------


@pytest.mark.parametrize("op", [
    {"op": "navigate", "href": f"/room?ticket={TICKET}"},
    {"op": "push_url", "href": f"/room?ticket={TICKET}"},
    {"op": "toast", "message": f"Your link: /room?ticket={TICKET}"},
    {"op": "morph", "target": f"#{TICKET}", "html": ""},
    {"op": "bridge.update", "id": TICKET},
], ids=lambda op: op["op"])
def test_the_line_of_an_op_shows_no_ticket(op):
    tracer = ChannelTracer(TraceConfig(enabled=True))
    tracer.record_result_ops(Result(ok=True, ops=[op]), request_id="r", action="go")
    assert "***" in tracer.frames()[0].summary
    assert TICKET[:30] not in tracer.export_json()


def test_a_ticket_across_the_end_of_a_line_is_hidden():
    tracer = ChannelTracer(TraceConfig(enabled=True))
    tracer.emit("custom", "x" * 440 + " " + TICKET)
    assert tracer.frames()[0].summary == "x" * 440 + " ***"


@pytest.mark.parametrize("payloads", [True, False])
@pytest.mark.parametrize("field", ["kind", "request_id", "trace_id", "action"])
def test_no_name_is_a_ticket(field, payloads):
    tracer = ChannelTracer(TraceConfig(enabled=True, capture_payloads=payloads))
    tracer.emit(**{"kind": "custom", "summary": f"about {TICKET}", field: TICKET})
    assert TICKET not in tracer.export_json()


@pytest.mark.parametrize("payloads", [True, False])
def test_the_recorder_keeps_no_ticket_as_a_name(payloads):
    recorder = SessionRecorder("s", payloads=payloads)
    recorder.record("intent", {"action": "go", "request_id": TICKET}, peer=TICKET)
    recorder.record("intent", {"action": "go", "request_id": "r-1"}, peer="tab-1")
    assert TICKET not in json.dumps(recorder.to_dict())
    assert (recorder.events[1].peer, recorder.events[1].payload["request_id"]) == ("tab-1", "r-1")


# --- detail ------------------------------------------------------------------


@KEEPERS
def test_a_ticket_as_a_key_is_hidden(keep):
    kept, text = keep({"open": {TICKET: 1}})
    assert kept == {"open": {"***": 1}}
    assert TICKET not in text


@KEEPERS
@pytest.mark.parametrize("mapping", [types.MappingProxyType, UserDict, ChainMap])
def test_every_mapping_is_read_like_a_dict(keep, mapping):
    kept, text = keep({"form": mapping({"password": SECRET, "name": "ann"})})
    assert kept == {"form": {"password": "***", "name": "ann"}}
    assert SECRET not in text


@KEEPERS
@pytest.mark.parametrize("value", [
    Login("ann", SECRET), Account("ann", SECRET), Told(), ValueError(SECRET), UserList([SECRET]),
    {"password": SECRET}.values(), {SECRET: 1}.keys(), (x for x in [SECRET]), SECRET.encode(), Account,
], ids=lambda value: type(value).__name__)
def test_anything_else_is_shown_as_its_type(keep, value):
    kept, text = keep({"value": value, "rows": [value]})
    name = type(value).__name__
    assert kept == {"value": name, "rows": [name]}
    assert SECRET not in text


@KEEPERS
def test_plain_values_stay_as_they_are(keep):
    plain = {"a": None, "b": True, "c": 7, "d": 1.5, "e": "a text", "f": [1, {"g": []}], "h": {}}
    assert keep(plain)[0] == plain


@KEEPERS
def test_a_key_is_always_a_text(keep):
    kept, text = keep({"rows": {7: "a", None: "b", (1, 2): "c", datetime.date(2026, 1, 1): "d"}})
    assert kept == {"rows": {"7": "a", "None": "b", "tuple": "c", "date": "d"}}
    assert json.loads(text)


@KEEPERS
@pytest.mark.parametrize("name", [
    "access_key", "accessKey", "api_key", "X-Api-Key", "apikey", "private_key", "passwd", "credentials", "Set-Cookie",
])
def test_the_usual_names_of_secrets_are_known(keep, name):
    assert keep({"config": {name: SECRET}})[0] == {"config": {name: "***"}}


@KEEPERS
def test_a_key_of_bytes_can_name_a_secret_too(keep):
    assert keep({"form": {b"password": SECRET}})[0] == {"form": {"bytes": "***"}}


@KEEPERS
def test_a_value_that_holds_itself_or_has_no_end_is_cut(keep):
    ring: dict = {"name": "ann"}
    ring["self"], ring["twice"] = ring, [ring, ring]
    deep: list = []
    for _ in range(5000):
        deep = [deep]
    twin = {"n": 1}
    kept, text = keep({"ring": ring, "deep": deep, "twins": [twin, twin]})
    assert kept["ring"] == {"name": "ann", "self": "…", "twice": ["…", "…"]}
    assert kept["twins"] == [twin, twin]
    assert "…" in json.dumps(kept["deep"], ensure_ascii=False) and json.loads(text)


def test_a_value_that_cannot_be_read_does_not_stop_the_trace():
    class Broken(UserDict):
        def items(self):
            raise RuntimeError("changed during iteration")

    assert traced({"form": Broken()})[0] == {"_error": "detail_not_serializable"}


@pytest.mark.parametrize("cek", ["require", "off"])
def test_hide_tokens_takes_every_token_and_leaves_the_text(cek):
    from ux_channel import Channel, ChannelConfig
    from ux_channel.devtools.trace import hide_tokens

    cap = Channel(config=ChannelConfig.development("hide-tokens-secret-32-characters-min", cek=cek)).registry.mint("cart.add", {"n": 1})
    text = "cart.add of routes/shop.py failed: {}"
    hidden = hide_tokens(f"{text} {cap}, {cap}")
    assert hidden.startswith(text) and hidden.count("***") == 2
    assert not any(part in hidden for part in cap.split(".") if part)
    assert hide_tokens(text) == text
