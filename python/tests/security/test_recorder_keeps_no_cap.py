"""What the session recorder and the trace keep of an Intent and a Result."""

from __future__ import annotations

import json
from collections import deque

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.trace import ChannelTracer, TraceConfig
from ux_channel.enhance.asgi_wire import project_after_dispatch
from ux_channel.enhance.attach import attach_enhance


@pytest.fixture(params=["require", "off"])
def boot(request):
    def start(**settings):
        config = ChannelConfig.development("s" * 40, cek=request.param, **settings)
        ch = Channel.boot(FastAPI(), config=config)
        ch.registry.register("pay", lambda sku=None: None)
        return ch

    return start


def _record(ch):
    """The two Caps, and all that is kept of one Intent and its Result."""
    enhance = attach_enhance(ch, record=True)
    caps = [ch.registry.mint("pay", {"sku": n}, once=True) for n in (1, 2)]
    enhance.accept_hello("s", {"surfaces": ["dom.morph", "a private text"], "peer_id": "a private text"})
    project_after_dispatch(
        enhance,
        headers={"X-Channel-Session": "s"},
        intent={"action": "pay", "args": {"sku": 1, "note": "a private text"}, "cap": caps[0]},
        result={
            "v": "1",
            "ok": True,
            "ops": [{"op": "morph", "target": "#a", "html": f'<b data-channel-cap="{caps[1]}">a private text</b>'}],
            "meta": {"continuations": [{"action": "pay", "cap": caps[1]}]},
        },
    )
    return caps, enhance.recorder("s")


def test_no_cap_is_kept(boot):
    caps, recorder = _record(boot())
    kept = json.dumps(recorder.to_dict())
    assert not [cap for cap in caps if cap in kept]
    [intent], [result] = recorder.iter_intents(), recorder.iter_results()
    assert intent["args"] == {"sku": 1, "note": "a private text"}
    assert result["ops"][0]["html"].endswith('***">a private text</b>')


def test_without_payloads_only_names_are_kept(boot):
    caps, recorder = _record(boot(trace_capture_payloads=False))
    kept = json.dumps(recorder.to_dict())
    assert not [cap for cap in caps if cap in kept] and "private" not in kept
    [intent], [result] = recorder.iter_intents(), recorder.iter_results()
    assert intent == {"action": "pay"}
    assert result == {"ok": True, "ops": [{"op": "morph"}]}
    assert [e.kind for e in recorder.events] == ["hello", "intent", "result"]


def test_the_trace_keeps_no_cap_in_a_text(boot):
    cap = boot().registry.mint("pay", {"sku": 1})
    tracer = ChannelTracer(TraceConfig(enabled=True))
    tracer.emit("custom", "x", detail={"args": {"html": f'<b data-channel-cap="{cap}">pay</b>'}})
    [frame] = tracer.frames()
    assert cap not in json.dumps(frame.to_dict())
    assert frame.detail["args"]["html"].endswith('***">pay</b>')


@pytest.mark.parametrize("row", [list, tuple, deque])
def test_no_secret_is_kept_in_a_row(boot, row):
    cap = boot().registry.mint("pay", {"sku": 1})
    tracer = ChannelTracer(TraceConfig(enabled=True))
    tracer.emit("custom", "x", detail={"rows": row([{"cap": "short"}, f"<b>{cap}</b>", 3])})
    [frame] = tracer.frames()
    named, text, number = frame.detail["rows"]
    assert (named, number) == ({"cap": "***"}, 3)
    assert cap not in text and text.endswith('***</b>')


@pytest.mark.parametrize("group", [set, frozenset])
def test_no_secret_is_kept_in_a_set(boot, group):
    ch = boot()
    cap = ch.registry.mint("pay", {"sku": 1})
    tracer, recorder = ChannelTracer(TraceConfig(enabled=True)), attach_enhance(ch, record=True).recorder("s")
    detail = {"rows": group([f"<b>{cap}</b>", 3])}
    tracer.emit("custom", "x", detail=detail)
    recorder.record("note", detail)
    assert cap not in tracer.export_json()
    for kept in (tracer.frames()[0].detail, recorder.events[0].payload):
        number, text = sorted(json.loads(json.dumps(kept))["rows"], key=str)
        assert number == 3 and cap not in text and text.endswith("***</b>")


@pytest.mark.parametrize("raw", [bytes, bytearray, memoryview])
def test_bytes_are_not_kept(boot, raw):
    ch = boot()
    tracer, recorder = ChannelTracer(TraceConfig(enabled=True)), attach_enhance(ch, record=True).recorder("s")
    detail = {"body": raw(b"a private text"), "rows": [raw(b"a private text")]}
    tracer.emit("custom", "x", detail=detail)
    recorder.record("note", detail)
    for kept in (tracer.frames()[0].detail, recorder.events[0].payload):
        assert kept == {"body": raw.__name__, "rows": [raw.__name__]}


@pytest.mark.parametrize("group", [list, tuple, deque, set, frozenset])
def test_a_long_collection_is_cut(group):
    tracer = ChannelTracer(TraceConfig(enabled=True))
    tracer.emit("custom", "x", detail={"rows": group(range(150))})
    assert len(tracer.frames()[0].detail["rows"]) == 100
