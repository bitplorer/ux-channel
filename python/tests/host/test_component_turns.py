"""The actions of one component run one after the other for one visitor, so no change is lost."""

from __future__ import annotations

import asyncio
import logging
import threading
import time

import pytest

from ux_channel import Channel, ChannelConfig
from ux_channel.host.context import Principal
from ux_channel.host.turns import Turns
from ux_channel.protocol.errors import ActionError

WAIT_S = 30  # only decides when a hang fails


@pytest.fixture
def ch():
    channel = Channel.boot(config=ChannelConfig.development(secret="one-action-after-the-other-32-chars"))
    yield channel
    assert not channel.registry._turns._lines, "a call is still in a line"
    assert not channel.registry._waiting


class Tags:
    """A component as ux-compose registers it: a plain function for each action, which names the component."""

    def __init__(self, ch, name="tags", *, how="async def", shared=False):
        self.ch, self.name, self.how, self.shared = ch, name, how, shared
        self.saved: dict[str, list] = {}  # by visitor
        self.inside, self.go = threading.Event(), threading.Event()
        self.then = lambda: None  # what the held action does before it saves
        self.action("slow", True)
        self.action("quick", False)

    def action(self, name, hold):
        def change(ctx):
            who = "all" if self.shared else ctx.verified.subject
            tags = [*self.saved.get(who, []), name]  # load
            yield who
            self.saved[who] = tags  # save

        def sync(ctx):
            for _ in change(ctx):
                if hold:
                    self.inside.set()
                    assert self.go.wait(WAIT_S)
                    self.then()

        async def coroutine(ctx):
            for _ in change(ctx):
                if hold:
                    self.inside.set()
                    assert await asyncio.to_thread(self.go.wait, WAIT_S)
                    if (more := self.then()) is not None:
                        await more

        def returns_awaitable(ctx):
            return coroutine(ctx)

        run = {"def": sync, "async def": coroutine, "awaitable": returns_awaitable}[self.how]
        run._ux_owner = (self, not self.shared)
        self.ch.registry.action(f"{self.name}.{name}")(run)

    def send(self, name, sub="ann", client="10.0.0.1"):
        call = intent(self.ch, f"{self.name}.{name}", sub=sub)
        return self.ch.registry.async_dispatch(call, principal=visitor(sub), client=client)


def intent(ch, action, sub="ann", **mint):
    return {"action": action, "args": {}, "cap": ch.mint(action, sub=sub, **mint)}


def visitor(sub):
    return sub and Principal(id=sub, guest=sub.startswith("anon:"))


async def in_line(ch, calls):
    """Until so many calls run or wait."""
    async with asyncio.timeout(WAIT_S):
        while sum(map(len, ch.registry._turns._lines.values())) < calls:
            await asyncio.sleep(0.001)


async def held(tags, **who):
    """``slow`` that is inside: it has loaded and not saved."""
    first = asyncio.create_task(tags.send("slow", **who))
    while not tags.inside.is_set():
        assert not first.done(), first.result()
        await asyncio.sleep(0.001)
    return first


@pytest.mark.parametrize("how", ["def", "async def", "awaitable"])
def test_two_actions_at_the_same_time_both_keep_their_change(ch, how):
    tags = Tags(ch, how=how)

    async def flow():
        first = await held(tags)
        second = asyncio.create_task(tags.send("quick"))
        # Without turns the second one ends here, and the first one then saves over it.
        await asyncio.wait([second], timeout=0.3)
        tags.go.set()
        assert (await first).ok and (await second).ok

    asyncio.run(flow())
    assert tags.saved == {"ann": ["slow", "quick"]}


def test_two_threads_with_sync_dispatch_both_keep_their_change(ch):
    tags, results = Tags(ch, how="def"), []

    def send(name):
        results.append(ch.registry.dispatch(intent(ch, f"tags.{name}"), principal=visitor("ann")))

    threads = [threading.Thread(target=send, args=[name]) for name in ("slow", "quick")]
    threads[0].start()
    assert tags.inside.wait(WAIT_S)
    threads[1].start()
    threads[1].join(0.3)
    tags.go.set()
    for thread in threads:
        thread.join(WAIT_S)
    assert [r.ok for r in results] == [True, True]
    assert tags.saved == {"ann": ["slow", "quick"]}


def test_the_calls_run_in_the_order_they_came(ch):
    tags = Tags(ch)
    order = []
    for n in range(5):
        async def note(n=n):
            order.append(n)

        note._ux_owner = (tags, True)
        tags.ch.registry.action(f"tags.n{n}")(note)

    async def flow():
        calls = [await held(tags)]
        for n in range(5):
            calls.append(asyncio.create_task(tags.send(f"n{n}")))
            await in_line(ch, n + 2)
        tags.go.set()
        await asyncio.gather(*calls)

    asyncio.run(flow())
    assert order == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("how", ["def", "async def"])
def test_other_visitors_and_other_components_do_not_wait(ch, how):
    tags, copy = Tags(ch, how=how), Tags(ch, "copy", how=how)

    async def flow():
        first = await held(tags)
        async with asyncio.timeout(WAIT_S):
            assert (await tags.send("quick", sub="bob")).ok
            assert (await tags.send("quick", sub="anon:1")).ok
            assert (await copy.send("quick")).ok
        assert not first.done()
        tags.go.set()
        assert (await first).ok

    asyncio.run(flow())


def test_a_call_without_a_visitor_waits_for_nobody(ch):
    """It can write no state of a visitor, and one line for all of them would hold up strangers."""
    tags, ran = Tags(ch), []

    async def ping():
        ran.append(1)

    ping._ux_owner = (tags, True)
    ch.registry.action("tags.ping")(ping)

    async def flow():
        first = await held(tags)
        async with asyncio.timeout(WAIT_S):
            assert (await tags.send("ping", sub=None)).ok
        tags.go.set()
        await first

    asyncio.run(flow())
    assert ran == [1]


def test_a_component_with_shared_state_has_one_line_for_all(ch):
    tags = Tags(ch, shared=True)

    async def flow():
        first = await held(tags)
        rest = [asyncio.create_task(tags.send("quick", sub=sub)) for sub in ("bob", "eve", None)]
        await in_line(ch, 4)
        tags.go.set()
        assert all(r.ok for r in await asyncio.gather(first, *rest))

    asyncio.run(flow())
    assert tags.saved == {"all": ["slow", "quick", "quick", "quick"]}


def test_the_visitors_in_a_shared_line_take_turns(ch):
    tags, order = Tags(ch, shared=True), []

    async def note(ctx):
        order.append(ctx.principal.id)

    note._ux_owner = (tags, False)
    ch.registry.action("tags.note")(note)

    async def flow():
        calls = [await held(tags)]
        for n, sub in enumerate(["ann", "ann", "bob", "ann", "eve", "bob"]):
            calls.append(asyncio.create_task(tags.send("note", sub=sub)))
            await in_line(ch, n + 2)
        tags.go.set()
        assert all(r.ok for r in await asyncio.gather(*calls))

    asyncio.run(flow())
    assert order == ["ann", "bob", "eve", "ann", "bob", "ann"]


def test_a_second_call_gets_its_turn_while_others_keep_calling():
    turns, ran = Turns(), []
    line = [turns.join("key", "tick", who) for who in ("bob", "eve", "ann", "ann", "ann")]
    for _ in range(9):
        (running,) = [turn for turn in line if turn.granted.done()]
        ran.append(running.who)
        line.append(turns.join("key", "tick", running.who if running.who != "ann" else f"new-{len(ran)}"))
        turns.leave(running)
        line.remove(running)
    assert ran.count("ann") == 3, ran
    for turn in reversed(line):
        turns.leave(turn)
    assert not turns._lines


@pytest.mark.parametrize("how", ["def", "async def"])
def test_an_action_can_call_another_one_of_its_component(ch, how):
    tags, inner = Tags(ch, how=how), []
    call = intent(ch, "tags.quick")
    if how == "def":
        tags.then = lambda: inner.append(ch.registry.dispatch(call))
    else:
        async def nested():
            inner.append(await ch.registry.async_dispatch(call))

        tags.then = nested
    tags.go.set()
    assert asyncio.run(asyncio.wait_for(tags.send("slow"), WAIT_S)).ok
    assert [r.ok for r in inner] == [True]


def test_a_task_that_outlives_its_action_waits_like_any_other_call(ch):
    tags, left, late = Tags(ch), asyncio.Event(), []

    async def leave_a_task():
        async def later():
            await left.wait()
            late.append(await tags.send("quick"))

        late.append(asyncio.create_task(later()))

    async def flow():
        tags.then = leave_a_task
        tags.go.set()
        assert (await tags.send("slow")).ok
        tags.then, task = (lambda: None), late.pop()
        tags.go.clear()
        tags.inside.clear()
        second = await held(tags)
        left.set()
        await in_line(ch, 2)
        tags.go.set()
        assert (await second).ok
        await task

    asyncio.run(asyncio.wait_for(flow(), WAIT_S))
    assert late[0].ok
    assert tags.saved == {"ann": ["slow", "slow", "quick"]}


@pytest.mark.parametrize("how", ["def", "async def"])
@pytest.mark.parametrize("shared, text", [(False, "Still busy with your last click. Try again."),
                                          (True, "Others are using this right now. Try again.")])
def test_a_call_that_waited_too_long_has_not_started(ch, how, shared, text):
    tags = Tags(ch, how=how, shared=shared)
    ch.registry.component_wait_s = 0.05
    call = intent(ch, "tags.quick", once=True)

    async def flow():
        first = await held(tags)
        error = (await ch.registry.async_dispatch(call, principal=visitor("ann"))).error
        assert (error.code, error.message, error.retryable) == ("timeout", text, True)
        tags.go.set()
        assert (await first).ok
        assert (await ch.registry.async_dispatch(call, principal=visitor("ann"))).ok, "the once-Cap is spent"

    asyncio.run(flow())
    assert list(tags.saved.values()) == [["slow", "quick"]]


def test_the_ninth_waiting_call_of_a_visitor_is_refused_at_once(ch):
    tags = Tags(ch, shared=True)

    async def flow():
        calls = [await held(tags)]
        calls += [asyncio.create_task(tags.send("quick", sub=f"anon:{n}")) for n in range(8)]
        await in_line(ch, 9)
        async with asyncio.timeout(5):  # half of what a call waits
            error = (await tags.send("quick", sub="anon:9")).error
        assert (error.code, error.retryable) == ("timeout", True)
        calls.append(asyncio.create_task(tags.send("quick", client="10.0.0.2")))
        await in_line(ch, 10)
        tags.go.set()
        assert all(r.ok for r in await asyncio.gather(*calls))

    asyncio.run(flow())


@pytest.mark.parametrize("how", ["def", "async def", "awaitable"])
@pytest.mark.parametrize("error", [ValueError("no"), ActionError("conflict", "no"), TimeoutError("no")])
def test_an_action_that_fails_lets_the_next_one_run(ch, how, error):
    tags = Tags(ch, how=how)

    def fail():
        raise error

    tags.then = fail

    async def flow():
        first = await held(tags)
        second = asyncio.create_task(tags.send("quick"))
        await in_line(ch, 2)
        tags.go.set()
        assert not (await first).ok
        assert (await asyncio.wait_for(second, WAIT_S)).ok

    asyncio.run(flow())
    assert tags.saved == {"ann": ["quick"]}


@pytest.mark.parametrize("how", ["def", "async def", "awaitable", "plain"])
def test_the_hooks_after_an_action_that_fails_hold_up_nobody(ch, how):
    tags, ended = Tags(ch, how=how if how != "plain" else "def"), []
    if how == "plain":
        del ch.registry.get("tags.slow")._ux_owner
    tags.then = lambda: 1 / 0
    tags.go.set()

    async def flow():
        next_one_ended = asyncio.Event()

        async def slow_log(intent, result):
            ended.append(result.ok)
            if len(ended) == 1:
                await asyncio.wait_for(next_one_ended.wait(), WAIT_S)

        ch.registry.after(slow_log)
        first = asyncio.create_task(tags.send("slow"))
        while not ended:
            await asyncio.sleep(0.001)
        assert not (await asyncio.wait_for(tags.send("slow"), 5)).ok  # less than a call waits for its turn
        next_one_ended.set()
        await first

    asyncio.run(flow())
    assert ended == [False, False]


def test_an_action_that_is_stopped_after_its_time_lets_the_next_one_run(ch):
    tags = Tags(ch)
    ch.registry.action_timeout_s = 0.05

    async def flow():
        first = await held(tags)
        assert (await first).error.code == "timeout"
        assert (await asyncio.wait_for(tags.send("quick"), WAIT_S)).ok
        tags.go.set()

    asyncio.run(flow())
    assert tags.saved == {"ann": ["quick"]}


@pytest.mark.parametrize("how", ["def", "async def", "awaitable"])
@pytest.mark.parametrize("ending", ["a used once-Cap", "an after-hook that raises", "the server stops"])
def test_no_line_is_left_after(ch, how, ending):
    """The other endings have their own tests. ``ch`` checks after each of them that no line is left."""
    tags = Tags(ch, how=how)

    async def flow():
        if ending == "the server stops":
            await held(tags)
            asyncio.create_task(tags.send("quick"))
            await in_line(ch, 2)
            tags.go.set()
            return  # and the loop cancels what still runs
        if ending == "an after-hook that raises":
            ch.registry.after(lambda intent, result: 1 / 0)
        call = intent(ch, "tags.quick", once=True)
        oks = [(await ch.registry.async_dispatch(call, principal=visitor("ann"))).ok for _ in range(2)]
        assert oks == [True, False]

    asyncio.run(flow())


def test_a_cancelled_async_action_lets_the_next_one_run(ch):
    tags = Tags(ch)

    async def flow():
        first = await held(tags)
        second = asyncio.create_task(tags.send("quick"))
        await in_line(ch, 2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await asyncio.wait_for(second, WAIT_S)).ok
        tags.go.set()

    asyncio.run(flow())
    assert tags.saved == {"ann": ["quick"]}


def test_a_cancelled_sync_action_keeps_its_turn_until_its_thread_has_ended(ch):
    tags = Tags(ch, how="def")

    async def flow():
        first = await held(tags)
        second = asyncio.create_task(tags.send("quick"))
        await in_line(ch, 2)
        first.cancel()
        await asyncio.wait([second], timeout=0.3)
        assert not second.done()
        tags.go.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await second).ok

    asyncio.run(flow())
    assert tags.saved == {"ann": ["slow", "quick"]}


def test_a_cancel_at_the_end_of_the_thread_keeps_the_turn_for_the_rest(ch, monkeypatch):
    """The handler has returned its coroutine, and that one is still to run."""
    tags, to_thread, calls = Tags(ch, how="awaitable"), asyncio.to_thread, []

    async def cancelled_at_its_end(work, *args):
        if work != tags.go.wait and calls:
            asyncio.current_task().add_done_callback(lambda _: calls and calls.pop().cancel())
        return await to_thread(work, *args)

    monkeypatch.setattr(asyncio, "to_thread", cancelled_at_its_end)

    async def flow():
        first = asyncio.create_task(
            ch.registry._dispatch_whole(intent(ch, "tags.slow"), visitor("ann"), None, "10.0.0.1")
        )
        calls.append(first)
        async with asyncio.timeout(WAIT_S):
            while not tags.inside.is_set():
                await asyncio.sleep(0.001)
        second = asyncio.create_task(tags.send("quick"))
        await asyncio.wait([second], timeout=0.3)
        tags.go.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await second).ok

    asyncio.run(flow())
    assert tags.saved == {"ann": ["slow", "quick"]}


def test_an_action_that_does_not_wait_for_an_inner_one_keeps_the_next_call_out(ch):
    tags, inner = Tags(ch), []

    async def start():
        inner.append(asyncio.create_task(tags.send("slow")))
        while not tags.inside.is_set():
            await asyncio.sleep(0.001)

    start._ux_owner = (tags, True)
    ch.registry.action("tags.start")(start)

    async def flow():
        assert (await tags.send("start")).ok
        second = asyncio.create_task(tags.send("quick"))
        await asyncio.wait([second], timeout=0.3)
        tags.go.set()
        assert (await inner[0]).ok and (await second).ok

    asyncio.run(asyncio.wait_for(flow(), WAIT_S))
    assert tags.saved == {"ann": ["slow", "quick"]}


def test_one_component_in_two_channels_takes_a_turn_in_each(ch):
    other = Channel.boot(config=ChannelConfig.development(secret="another-channel-of-the-process-32-chars"))
    tags, inner = Tags(ch), []

    async def quick():
        await asyncio.to_thread(tags.go.wait, WAIT_S)

    async def start():
        inner.append(asyncio.create_task(
            other.registry.async_dispatch(intent(other, "one.quick"), principal=visitor("ann"))
        ))
        await in_line(other, 1)

    for registry, name, run in ((ch.registry, "one.start", start), (other.registry, "one.quick", quick)):
        run._ux_owner = (tags, True)
        registry.action(name)(run)

    async def flow():
        assert (await ch.registry.async_dispatch(intent(ch, "one.start"), principal=visitor("ann"))).ok
        tags.go.set()
        assert (await inner[0]).ok
        assert (await tags.send("quick")).ok

    asyncio.run(asyncio.wait_for(flow(), WAIT_S))
    assert not other.registry._turns._lines


@pytest.mark.parametrize("how", ["def", "async def"])
def test_the_time_limit_of_an_action_does_not_count_the_wait(ch, how):
    tags, waited = Tags(ch, how=how), []
    ch.registry.action_timeout_s = 20

    def sync(ctx):
        waited.append(ctx.deadline_monotonic - 20)

    async def coroutine(ctx):
        sync(ctx)

    look = sync if how == "def" else coroutine
    look._ux_owner = (tags, True)
    ch.registry.action("tags.look")(look)

    async def flow():
        first = await held(tags)
        waits = asyncio.create_task(tags.send("look"))
        await in_line(ch, 2)
        await asyncio.sleep(0.2)
        waited.append(time.monotonic())
        tags.go.set()
        assert (await first).ok and (await waits).ok

    asyncio.run(flow())
    in_the_line, started = waited
    assert started > in_the_line - 0.1  # clocks are coarse


def test_a_cancelled_call_that_waits_never_runs_and_holds_up_nobody(ch):
    tags = Tags(ch)

    async def flow():
        first = await held(tags)
        second = asyncio.create_task(tags.send("quick"))
        await in_line(ch, 2)
        third = asyncio.create_task(tags.send("quick"))
        await in_line(ch, 3)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        tags.go.set()
        assert (await first).ok and (await asyncio.wait_for(third, WAIT_S)).ok

    asyncio.run(flow())
    assert tags.saved == {"ann": ["slow", "quick"]}


def test_two_components_that_wait_for_each_other_are_both_in_the_log(ch, caplog):
    left, right = Tags(ch, "left"), Tags(ch, "right")
    ch.registry.component_wait_s = 0.2
    inner = []

    async def flow():
        async def call(other):
            inner.append(await other.send("quick"))

        left.then, right.then = (lambda: call(right)), (lambda: call(left))
        both = [await held(left), await held(right)]
        left.go.set()
        right.go.set()
        assert all(r.ok for r in await asyncio.wait_for(asyncio.gather(*both), WAIT_S))

    with caplog.at_level(logging.WARNING):
        asyncio.run(flow())
    assert not all(r.ok for r in inner)
    line = next(r.getMessage() for r in caplog.records if "action_busy" in r.getMessage())
    assert "left.slow" in line and "right.slow" in line