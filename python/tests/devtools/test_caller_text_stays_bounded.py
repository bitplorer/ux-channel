"""What a caller writes gets no label, key or stored text of its own without a limit."""

from __future__ import annotations

import json

import pytest

from ux_channel import ActionRegistry
from ux_channel.devtools.intent_log import MemoryIntentLog
from ux_channel.devtools.metrics_prom import PrometheusMetrics
from ux_channel.devtools.observability import InMemoryMetrics, observability_after_hook
from ux_channel.host import live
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
        assert json.loads(line)["request_id"].startswith("r\\nevil")


@pytest.mark.parametrize("action", ["Known", "Nope", "a b" + LONG])
def test_after_hooks_and_the_intent_log_get_short_texts(reg, action):
    log, seen = MemoryIntentLog(), []

    @reg.after
    def _keep(intent, result):
        seen.append(intent)
        log.append(intent, result)
        return result

    result = reg.dispatch(Intent(action=action, args={f"{i}{LONG}": 1 for i in range(60)}, request_id=LONG))
    assert len(seen[0].action) <= 128 and len(seen[0].request_id) == 128
    assert result.meta["request_id"] == seen[0].request_id
    assert len(str(log.since()[0].to_dict())) < 10_000


def test_a_short_request_id_comes_back_as_it_was(reg):
    assert reg.dispatch(Intent(action="Known", request_id="r-1")).meta["request_id"] == "r-1"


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
