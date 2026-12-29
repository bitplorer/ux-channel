"""The refresh and the broadcast after an async action run in a thread (#298)."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ux_channel import Channel, ChannelConfig, Intent, Principal, Region
from ux_channel.host import off_loop
from ux_channel.host.idempotency import MemoryIdempotencyStore
from ux_channel.redis_extra import RedisPushBackend

HANG = 30  # only decides when a hang fails
TOPIC = "public.box"
locale = contextvars.ContextVar("locale", default="en")


class Box(Region):
    in_render = staticmethod(lambda box, ctx: None)

    def render(self, ctx):
        n = self.state_get("n", 0)
        self.in_render(self, ctx)
        return f"<b>{n}</b>"

    @Region.action(broadcast=TOPIC)
    async def add(self):
        locale.set("de")
        self.state_change("n", lambda n: n + 1, default=0)

    @Region.action
    async def quiet(self):
        self.state_change("n", lambda n: n + 1, default=0)

    @Region.action(broadcast=TOPIC)
    def one(self):
        self.state_change("n", lambda n: n + 1, default=0)

    @Region.action(broadcast=TOPIC)
    def two(self):
        self.state_change("n", lambda n: n + 1, default=0)


@pytest.fixture
def box():
    ch = Channel.boot(
        config=ChannelConfig.development(
            "refresh-off-loop-secret-32-bytes!", allow_memory_stores=True, require_cap=False
        )
    )
    return ch.use(Box)


def call(box, action, **options):
    intent = Intent(action=action, **options)
    return box.ch.registry.async_dispatch(intent, principal=Principal(id="ann"))


def test_render_runs_in_a_thread_and_sees_what_the_handler_set(box):
    seen = []

    def look(box, ctx):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        seen.append((ctx.principal and ctx.principal.id, locale.get()))

    box.in_render = look
    result = asyncio.run(call(box, "box.add"))
    assert result.ok and "<b>1</b>" in str(result.ops)
    assert seen == [(None, "en"), ("ann", "de")]  # the push knows nobody


def test_a_cancel_while_it_paints_keeps_the_result_of_the_action(box):
    painting, go, paints, ended = threading.Event(), threading.Event(), [], []
    box.ch.registry.hooks.after.append(lambda intent, result: ended.append(result.ok))

    def hold(box, ctx):
        paints.append(1)
        painting.set()
        assert go.wait(HANG)

    box.in_render = hold

    async def main():
        first = asyncio.create_task(call(box, "box.quiet", idempotency_key="k"))
        assert await asyncio.to_thread(painting.wait, HANG)
        [run] = box.ch.registry._running
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        run.cancel()
        await asyncio.sleep(0)
        assert not run.done()
        go.set()
        await box.ch.registry.join_actions(HANG)
        assert ended == [True]
        return await call(box, "box.quiet", idempotency_key="k")

    again = asyncio.run(main())
    assert again.ok and "<b>1</b>" in str(again.ops)
    assert box.state_get("n") == 1 and paints == [1]


def test_the_timeout_of_an_action_does_not_count_its_painting(box, monkeypatch):
    paints, at_the_end = [], []
    box.in_render = lambda box, ctx: paints.append(1)
    timed = box.ch.registry._run_with_timeout

    async def run(handler, bound):
        try:
            return await timed(handler, bound)
        finally:
            at_the_end.append(len(paints))

    monkeypatch.setattr(box.ch.registry, "_run_with_timeout", run)
    assert asyncio.run(call(box, "box.add")).ok
    assert at_the_end == [0] and len(paints) == 2


def test_an_action_called_by_render_does_not_wait_for_the_thread_of_the_painting(box, monkeypatch):
    class Keys(MemoryIdempotencyStore):
        """The app's own store: its calls take a thread."""

    box.ch.registry.idempotency_store = Keys()
    box.ch.registry.register("inner", lambda: None)
    monkeypatch.setattr(off_loop, "_pool", ThreadPoolExecutor(1))
    inner = []

    def nested(box, ctx):
        inner.append(asyncio.run(call(box, "inner", idempotency_key=f"inner{len(inner)}")).ok)

    box.in_render = nested

    async def main():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        return await asyncio.wait_for(call(box, "box.add", idempotency_key="k"), HANG)

    assert asyncio.run(main()).ok
    assert inner == [True, True]


@pytest.mark.parametrize("actions", [("box.add", "box.add"), ("box.one", "box.two")])
def test_a_painting_that_hangs_holds_up_no_action_and_does_not_win(box, monkeypatch, actions):
    pushed, painting, go = [], threading.Event(), threading.Event()
    monkeypatch.setattr(box.ch.push_bus, "publish_soon", lambda topic, body: pushed.append(str(body)))

    def hold(box, ctx):
        if not painting.is_set():
            painting.set()
            assert go.wait(HANG)

    box.in_render = hold

    async def main():
        first = asyncio.create_task(call(box, actions[0]))
        try:
            assert await asyncio.to_thread(painting.wait, HANG)
            for _ in range(3):
                assert (await asyncio.wait_for(call(box, actions[1]), HANG / 3)).ok
        finally:
            go.set()
        assert (await first).ok

    asyncio.run(main())
    assert [f"<b>{n}</b>" in body for n, body in zip((2, 3, 4), pushed, strict=True)] == [True] * 3
    assert box.ch.live._order == {}


def test_an_older_painting_loses_only_the_regions_that_are_newer_elsewhere(box, monkeypatch):
    live, pushed, painting, go = box.ch.live, [], threading.Event(), threading.Event()
    monkeypatch.setattr(
        box.ch.push_bus, "publish_soon", lambda topic, body: pushed.append([op["target"] for op in body["ops"]])
    )

    @box.ch.region("slow")
    def slow(ctx):
        painting.set()
        assert go.wait(HANG)
        return "done"

    older = threading.Thread(target=live.publish_newest, args=(TOPIC, "box", "slow"))
    older.start()
    try:
        assert painting.wait(HANG)
        live.publish_newest(TOPIC, "box")
    finally:
        go.set()
    older.join(HANG)
    assert pushed == [['[data-channel-id="box"]'], ['[data-channel-id="slow"]']]
    assert live._order == {}


def test_a_newer_painting_that_fails_does_not_stop_an_older_one(box, monkeypatch):
    live, pushed = box.ch.live, []
    monkeypatch.setattr(box.ch.push_bus, "publish_soon", lambda topic, body: pushed.append(str(body)))
    newer = []

    def fails_inside(box, ctx):
        if newer:
            1 / 0
        newer.append(1)
        live.publish_newest(TOPIC, "box")

    box.in_render = fails_inside
    live.publish_newest(TOPIC, "box")
    assert len(pushed) == 1 and "<b>0</b>" in pushed[0]


@pytest.mark.parametrize("inner", ["box.add", "box.two"])
def test_a_render_that_calls_an_action_with_the_same_topic_does_not_wait_for_itself(box, inner):
    called = []

    def nested(box, ctx):
        if not called:
            called.append(inner)
            assert asyncio.run(asyncio.wait_for(call(box, inner), HANG)).ok

    box.in_render = nested
    assert asyncio.run(asyncio.wait_for(call(box, "box.one"), HANG)).ok
    assert called == [inner]


def test_a_push_that_fails_leaves_nothing_behind(box, monkeypatch):
    monkeypatch.setattr(box.ch.push_bus, "publish_soon", lambda topic, body: 1 / 0)
    assert box.ch.registry.dispatch(Intent(action="box.one")).ok
    assert box.ch.live._order == {}


def test_a_wrapper_of_the_app_around_an_action_still_runs(box):
    inner, ran = box.ch.registry.get("box.add"), []

    @functools.wraps(inner)
    async def outer(**kwargs):
        ran.append("outer")
        return await inner(**kwargs)

    box.ch.registry.register("outer", outer)
    result = asyncio.run(call(box, "outer"))
    assert result.ok and "<b>1</b>" in str(result.ops)
    assert ran == ["outer"]


def test_a_render_that_needs_the_event_loop_says_why_it_fails(box, caplog):
    box.in_render = lambda box, ctx: asyncio.get_running_loop()
    assert asyncio.run(call(box, "box.quiet")).meta["not_shown"] == "render_error"
    assert "render runs in a thread, without an event loop" in caplog.text


@pytest.mark.filterwarnings("error")
def test_an_async_render_is_refused(box):
    @box.ch.region("late")
    async def late(ctx):
        return "never"

    @box.ch.on(refresh=["late"])
    async def go():
        return None

    result = asyncio.run(call(box, "go"))
    assert result.meta["not_shown"] == "render_error" and "coroutine" not in str(result.to_dict())


def test_an_action_does_not_wait_until_redis_has_its_push(box, monkeypatch):
    backend, answers = RedisPushBackend("redis://127.0.0.1:1/0"), threading.Event()
    monkeypatch.setattr(backend, "_publish", lambda topic, data: answers.wait(HANG))
    box.ch.push_bus.backend = backend
    try:
        assert box.ch.registry.dispatch(Intent(action="box.one")).ok
        assert not answers.is_set() and backend._outgoing.unfinished_tasks == 1
    finally:
        answers.set()
        backend.close()
