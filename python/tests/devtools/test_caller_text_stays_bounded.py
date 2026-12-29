"""What a caller writes gets no label, key or stored text of its own without a limit."""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import re
import threading

import pytest

from ux_channel import ActionRegistry, Channel, ChannelConfig
from ux_channel.devtools.intent_log import MemoryIntentLog
from ux_channel.devtools.metrics_prom import PrometheusMetrics
from ux_channel.devtools.observability import InMemoryMetrics, observability_after_hook
from ux_channel.devtools.trace import get_tracer
from ux_channel.host import live
from ux_channel.host.region_component import Region
from ux_channel.protocol.types import Intent, Result

LONG = "x" * 50_000


@pytest.fixture
def reg():
    registry = ActionRegistry(secret="bounded-secret-32-characters-xxxx", require_cap=False)
    registry.action("Known")(lambda: Result.success())
    return registry


@pytest.mark.parametrize("sink", [PrometheusMetrics, InMemoryMetrics])
def test_names_that_no_action_has_share_one_label(reg, sink):
    metrics = sink()
    reg.after(observability_after_hook(reg, metrics=metrics))
    reg.dispatch(Intent(action="Known"))
    refused = ["Nope", "Other.one", "a b", LONG, 'x",action="Known']

    def call_all():
        for name in refused:
            assert not reg.dispatch(Intent(action=name)).ok
        assert not reg.dispatch({"args": {}}).ok  # no action at all

    call_all()
    keys = {*metrics.counters, *metrics.timings}
    assert len([k for k in keys if "unregistered" in k]) == len(keys) - 2  # the two of Known
    refused = [f"New{i}" for i in range(20)]
    call_all()
    assert {*metrics.counters, *metrics.timings} == keys


def test_an_in_memory_timing_keeps_its_newest_values():
    metrics = InMemoryMetrics()
    for ms in range(1500):
        metrics.timing("t", ms)
    assert list(metrics.timings["t"]) == list(range(500, 1500))


@pytest.mark.parametrize("json_logs", [True, False])
def test_the_log_line_of_a_refused_call_is_short_and_one_line(reg, caplog, json_logs):
    reg.after(observability_after_hook(reg, json_logs=json_logs))
    reg.dispatch(Intent(action="a\nb" + LONG, request_id="r\nevil" + LONG))
    [line] = [r.getMessage() for r in caplog.records if "action_failed" in r.getMessage()]
    assert line.isprintable() and len(line) < 600
    if json_logs:
        assert re.fullmatch("req_[0-9a-f]+", json.loads(line)["request_id"])


EVIL = "a\nERROR ux_channel: forged\x1b[2J\u2028" + LONG


def _form_page(reg, monkeypatch):
    pytest.importorskip("python_multipart")
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    app = Starlette()
    ch = Channel.boot(app, host="starlette", config=ChannelConfig.development(secret="bounded-secret-32-characters-xxxx"))
    ch.form_page(lambda *a: 1 / 0)
    # Only a caller without a browser sends this name; the page of the host raises.
    answer = TestClient(app).post("/ux-channel/action", data={"_ux_action": EVIL}, headers={"accept": "text/html"})
    assert answer.status_code == 422


def _finish_after_cancel(reg, monkeypatch):
    async def broken(*a):
        await asyncio.sleep(0)
        raise RuntimeError("store is down")

    async def run():
        call = asyncio.create_task(reg._finalize_async(Intent(action=EVIL), Result.success(), 0.0))
        await asyncio.sleep(0)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    monkeypatch.setattr(reg, "_finish", broken)
    asyncio.run(run())


def _audit(reg, monkeypatch):
    with pytest.raises(ZeroDivisionError):
        reg.emit_audit(EVIL, EVIL, lambda: {"n": 1 / 0})


def _unknown_region(reg, monkeypatch):
    Channel.boot(config=ChannelConfig.development(secret="bounded-secret-32-characters-xxxx")).refresh(EVIL)


def _broken_region(reg, monkeypatch):
    ch = Channel.boot(config=ChannelConfig.development(secret="bounded-secret-32-characters-xxxx"))
    ch.regions.region(EVIL)(lambda ctx: 1 / 0)
    ch.refresh(EVIL)


def _slow_redis(reg, monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    from ux_channel.redis_extra import RedisPushBackend

    backend = RedisPushBackend(fakeredis.FakeRedis(decode_responses=True))
    backend._outgoing = queue.Queue(maxsize=1)
    backend._outgoing.put(None)
    backend._publisher = threading.current_thread()  # nothing takes from the queue
    assert backend.publish(EVIL, {}) == 0


def _broken_redis(reg, monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    from ux_channel.redis_extra import RedisPushBackend

    backend = RedisPushBackend(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(backend, "_publish", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        backend.publish(EVIL, {})


def _late_push(reg, monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    from ux_channel.redis_extra import RedisPushBackend

    assert not RedisPushBackend(fakeredis.FakeRedis())._is_newer(EVIL, "worker", 0)


def _region_push(call):
    def run(reg, monkeypatch):
        class Box(Region):
            @Region.action
            def save(self):
                return None

        ch = Channel.boot(config=ChannelConfig.development(secret="bounded-secret-32-characters-xxxx"))
        monkeypatch.setattr(ch, "live", None, raising=False)
        monkeypatch.setattr("ux_channel.host.region_component._publish_refresh", lambda *a: 1 / 0)
        box = Box(uid="box").broadcast_on(EVIL).mount(ch)
        call(ch, box)

    return run


@pytest.mark.parametrize("call, start", [
    (_region_push(lambda ch, box: box._fanout_broadcast(["box"])), "region push publish failed"),
    (_region_push(lambda ch, box: ch.registry._actions["box.save"]()), "region action push failed"),
    (_form_page, "form_page failed"),
    (_finish_after_cancel, "finalize after cancel"),
    (_audit, "audit_failed"),
    (_unknown_region, "revalidate_unknown_regions"),
    (_broken_region, "region_render_failed"),
    (_slow_redis, "push publish failed"),
    (_broken_redis, "push publish failed"),
    (_late_push, "push dropped"),
])
def test_a_log_line_with_text_of_a_caller_is_short_and_one_line(reg, monkeypatch, caplog, call, start):
    caplog.set_level(logging.DEBUG, "ux_channel")
    call(reg, monkeypatch)
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith(start)]
    assert "a\\nERROR" in line and line.isprintable() and len(line) < 600


@pytest.mark.parametrize("action", ["Known", "Nope", "a b" + LONG])
def test_after_hooks_and_the_intent_log_get_short_texts(reg, action):
    log, seen = MemoryIntentLog(), []

    @reg.after
    def _keep(intent, result):
        seen.append(intent)
        log.append(intent, result)
        return result

    result = reg.dispatch(Intent(action=action, args={f"{i}{LONG}": 1 for i in range(60)}, request_id=LONG))
    assert len(seen[0].action) <= 128 and re.fullmatch("req_[0-9a-f]+", seen[0].request_id)
    assert result.meta["request_id"] == seen[0].request_id
    assert len(str(log.since()[0].to_dict())) < 10_000


@pytest.mark.parametrize("given", ["r-1", "a.B:c_9", "r" * 128])
@pytest.mark.parametrize("make", [Intent, dict])
def test_a_plain_request_id_comes_back_as_it_was(reg, make, given):
    assert reg.dispatch(make(action="Known", request_id=given)).meta["request_id"] == given


@pytest.mark.parametrize("given", ["", "a b", "r\n", "<b>", "\u00e9", "\u0663", "r" * 129, 5, ["r"], {"r": 1}])
@pytest.mark.parametrize("make", [Intent, dict])
def test_any_other_request_id_is_replaced_by_a_new_one(reg, make, given):
    ids = [reg.dispatch(make(action="Known", request_id=given)).meta["request_id"] for _ in range(2)]
    assert all(re.fullmatch("req_[0-9a-f]+", i) for i in ids) and ids[0] != ids[1]


def test_the_trace_never_gets_the_start_of_a_token_as_an_id(reg):
    tracer = get_tracer()
    tracer.clear()
    reg.dispatch(Intent(action="Known", request_id="a" * 110 + "." + "b" * 43))
    assert tracer.frames() and "a" * 20 not in str([f.to_dict() for f in tracer.frames()])


def test_the_frame_of_a_route_has_no_such_id_either():
    assert Intent.from_dict({"action": "Known", "request_id": "a b"}).request_id is None


def test_topics_that_nobody_is_on_are_forgotten(monkeypatch):
    clock = [1_700_000_000.0]
    monkeypatch.setattr(live.time, "time", lambda: clock[0])
    monkeypatch.setattr(live, "_global_presence", live.defaultdict(dict))
    monkeypatch.setattr(live, "_purge_topics_at", 1000)
    for i in range(10_000):
        live.touch_presence(f"public.{i}", "me", ttl_s=60)
        clock[0] += 1
    assert len(live._global_presence) < 1200
    assert live.presence_count("public.9999") == 1
