"""The OpenTelemetry request span ends with its dispatch, however that ends (#148)."""
from __future__ import annotations

import asyncio

import pytest

from ux_channel import ActionRegistry, Result
from ux_channel.devtools.otel import attach_otel, detach_otel, status
from ux_channel.devtools.trace import ChannelTracer, FrameKind, TraceConfig
from ux_channel.host.context import Principal, _client_ops
from ux_channel.protocol.types import Intent
from ux_channel.host.idempotency import IdempotencyCapacityError, MemoryIdempotencyStore

pytest.importorskip("opentelemetry.sdk")

from opentelemetry import trace as otel_trace  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

SECRET = "dev-secret-key-32chars-minimum!!!!"
WAIT_S = 30  # only a broken test gets here


@pytest.fixture
def tracer(monkeypatch):
    tracer = ChannelTracer(TraceConfig(enabled=True))
    monkeypatch.setattr("ux_channel.devtools.trace.get_tracer", lambda: tracer)
    return tracer


@pytest.fixture
def finished(tracer, monkeypatch):
    """The finished spans. Afterwards none may be open, or current on this thread."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(otel_trace, "get_tracer", provider.get_tracer)
    detach_otel()
    assert attach_otel(tracer)
    yield exporter.get_finished_spans
    detach_otel(tracer)
    assert status()["open_request_spans"] == 0
    assert not otel_trace.get_current_span().get_span_context().is_valid


@pytest.fixture
def reg():
    registry = ActionRegistry(secret=SECRET, require_cap=False)
    registry.register("ping", Result.success)
    return registry


def _requests(spans):
    return [s for s in spans if s.name == "ux.channel.request"]


def _intent(action="ping", request_id="r1"):
    return Intent(action=action, args={}, request_id=request_id)


def _boom(*_args):
    raise RuntimeError("boom")


def test_a_call_has_one_request_span_around_its_frames(reg, finished):
    assert reg.dispatch(_intent()).ok
    [root] = _requests(finished())
    assert root.status.is_ok
    assert root.attributes["ux.action"] == "ping"
    frames = [s for s in finished() if s is not root]
    assert {"ux.channel.intent.in", "ux.channel.result.out"} <= {s.name for s in frames}
    assert {s.parent.span_id for s in frames} == {root.context.span_id}


def test_a_refused_call_says_why(reg, finished):
    assert not reg.dispatch(_intent("nope")).ok
    [root] = _requests(finished())
    assert not root.status.is_ok
    assert root.status.description == "not_found"


@pytest.mark.parametrize("ok", [True, False])
def test_a_sampled_call_has_the_status_of_its_result(reg, tracer, finished, monkeypatch, ok):
    """The tracer keeps or drops each frame by itself; here only ``intent.in`` is kept."""
    tracer._config.sample_rate = 0.5
    draws = iter([0.0])
    monkeypatch.setattr("random.random", lambda: next(draws, 1.0))
    reg.register("fail", lambda: Result.failure("conflict", "taken"))
    assert reg.dispatch(_intent("ping" if ok else "fail")).ok is ok
    [root] = _requests(finished())
    assert root.status.is_ok is ok
    assert root.status.description == (None if ok else "conflict")


@pytest.mark.parametrize("inner", ["bad name!", "nope"])
def test_a_refused_inner_call_does_not_fail_the_outer_one(reg, finished, inner):
    async def outer():
        assert not (await reg.async_dispatch(_intent(inner))).ok
        return Result.success()

    reg.register("outer", outer)
    assert asyncio.run(reg.async_dispatch(_intent("outer"))).ok
    assert [s.status.is_ok for s in _requests(finished()) if s.attributes["ux.action"] == "outer"] == [True]


def test_a_second_intent_frame_in_a_dispatch_opens_no_second_span(reg, tracer, finished):
    reg.register("emits", lambda: tracer.emit(FrameKind.INTENT_IN, "again", action="again") and None)
    assert reg.dispatch(_intent("emits")).ok
    [root] = _requests(finished())
    assert root.attributes["ux.action"] == "emits"


def test_a_full_idempotency_store_is_named(reg, finished, monkeypatch):
    def full(*_args, **_kwargs):
        raise IdempotencyCapacityError(1)

    reg.idempotency_store = MemoryIdempotencyStore()
    monkeypatch.setattr(reg.idempotency_store, "claim", full)
    reg.register("once", Result.success, idempotent=True)
    intent = Intent(action="once", args={}, request_id="r1", idempotency_key="k")
    assert reg.dispatch(intent).error.code == "unavailable"
    [root] = _requests(finished())
    assert root.status.description == "unavailable"


def test_a_before_hook_raises(reg, finished):
    reg.hooks.before.insert(0, _boom)
    with pytest.raises(RuntimeError, match="boom"):
        reg.dispatch(_intent())
    [root] = _requests(finished())
    assert not root.status.is_ok
    reg.hooks.before.remove(_boom)
    assert reg.dispatch(_intent()).ok
    second = _requests(finished())[1]
    assert second.parent is None
    assert second.status.is_ok


def test_an_after_hook_raises(reg, finished):
    """The call succeeded, so its span does too."""
    reg.hooks.after.insert(0, _boom)
    assert reg.dispatch(_intent()).ok
    [root] = _requests(finished())
    assert root.status.is_ok


def test_a_cancelled_call(reg, finished):
    async def main():
        started = asyncio.Event()

        async def hold():
            started.set()
            await asyncio.Event().wait()

        reg.register("hold", hold)
        call = asyncio.create_task(reg.async_dispatch(_intent("hold")))
        await asyncio.wait_for(started.wait(), WAIT_S)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(main())
    [root] = _requests(finished())
    assert not root.status.is_ok


def test_two_calls_at_once_with_one_request_id(reg, finished):
    """The client chooses the id, so it cannot say whose span it is."""

    async def main():
        started, go = asyncio.Event(), asyncio.Event()

        async def hold():
            started.set()
            await asyncio.wait_for(go.wait(), WAIT_S)
            return Result.success()

        reg.register("hold", hold)
        slow = asyncio.create_task(reg.async_dispatch(_intent("hold")))
        await asyncio.wait_for(started.wait(), WAIT_S)
        assert (await reg.async_dispatch(_intent())).ok
        assert [s.attributes["ux.action"] for s in _requests(finished())] == ["ping"]
        assert status()["open_request_spans"] == 1
        go.set()
        assert (await slow).ok

    asyncio.run(main())
    roots = {s.attributes["ux.action"]: s.context.span_id for s in _requests(finished())}
    results = {
        s.attributes["ux.action"]: s.parent.span_id
        for s in finished()
        if s.name == "ux.channel.result.out"
    }
    assert results == roots and set(roots) == {"ping", "hold"}


@pytest.mark.parametrize("error", [RuntimeError, SystemExit])
def test_an_exporter_that_raises_leaves_nobody_bound(reg, finished, monkeypatch, error):
    """The next call on this context would run as this visitor."""
    seen = []

    @reg.action("who")
    def who(principal: Principal | None = None):
        seen.append(principal and principal.id)

    def export(*_args):
        raise error("exporter")

    with monkeypatch.context() as patch:
        patch.setattr(SimpleSpanProcessor, "on_end", lambda self, span: export() if span.name == "ux.channel.request" else None)
        if error is SystemExit:
            with pytest.raises(SystemExit):
                reg.dispatch(_intent("who"), principal=Principal("ana"))
        else:
            assert reg.dispatch(_intent("who"), principal=Principal("ana")).ok
    assert _client_ops.get() is None
    assert reg.dispatch(_intent("who")).ok
    assert seen == ["ana", None]


def test_a_span_opened_in_a_worker_thread_ends_too(reg, tracer, finished, monkeypatch):
    """Sampling drops the frame of the call; a sync action, which runs in a thread, sends another."""
    tracer._config.sample_rate = 0.5
    draw = [1.0]
    monkeypatch.setattr("random.random", lambda: draw[0])

    def emits():
        draw[0] = 0.0
        tracer.emit(FrameKind.INTENT_IN, "again", action="again")
        draw[0] = 1.0

    reg.register("emits", emits)
    assert asyncio.run(reg.async_dispatch(_intent("emits"))).ok
    [root] = _requests(finished())
    assert root.status.is_ok


def test_a_frame_from_a_task_that_outlives_its_dispatch_opens_no_request_span(reg, tracer, finished, monkeypatch):
    """The task has a copy of the ended dispatch, and sampling left that one without a span."""
    tracer._config.sample_rate = 0.5
    draw = [1.0]
    monkeypatch.setattr("random.random", lambda: draw[0])
    late = []

    async def main():
        go = asyncio.Event()

        async def emit():
            await asyncio.wait_for(go.wait(), WAIT_S)
            tracer.emit(FrameKind.INTENT_IN, "late", action="late")

        async def spawn():
            late.append(asyncio.create_task(emit()))

        reg.register("spawn", spawn)
        assert (await reg.async_dispatch(_intent("spawn"))).ok
        draw[0] = 0.0
        go.set()
        await late[0]

    asyncio.run(main())
    assert [s.name for s in finished()] == ["ux.channel.intent.in"]


@pytest.mark.parametrize("kind", [FrameKind.HTTP, FrameKind.INTENT_IN])
def test_a_frame_outside_a_dispatch_opens_no_request_span(tracer, finished, kind):
    """Nothing would end it: the route may never dispatch, and a client can send any kind."""
    tracer.emit(kind, "POST action ping", request_id="r1", action="ping")
    assert [s.name for s in finished()] == [f"ux.channel.{kind.value}"]
    assert status()["open_request_spans"] == 0
