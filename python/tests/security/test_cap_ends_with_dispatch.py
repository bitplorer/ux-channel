"""A verified Cap counts only inside the dispatch that verified it (#155)."""
from __future__ import annotations

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor

import pytest

from ux_channel import Channel, state
from ux_channel.host.config import ChannelConfig
from ux_channel.host.context import Principal, current_verified
from ux_channel.host.ssr_state import NoSessionSubject
from ux_channel.protocol.types import Intent

SECRET = "dev-secret-key-32chars-minimum!!!!"


@pytest.fixture
def ch():
    channel = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    note = state(channel).session("note", "none")

    @channel.region("note")
    def _note(ctx):
        return f"{ctx.principal.id} reads {note.get()}"

    return channel


def _intent(ch, action, who):
    return Intent(action=action, args={}, cap=ch.registry.mint(action, {}, sub=who))


async def _call(ch, action, who):
    return await ch.registry.async_dispatch(_intent(ch, action, who), principal=Principal(id=who))


def test_a_shared_worker_does_not_read_the_session_of_the_caller_that_started_it(ch):
    note = state(ch).session("note", "none")

    async def main():
        jobs, workers = asyncio.Queue(), []

        async def work():
            while True:
                who, answer = await jobs.get()
                answer.set_result(ch.done(refresh=["note"], principal=who))

        @ch.on("start")
        async def start():
            note.set("secret of alice")
            workers.append(asyncio.create_task(work()))

        @ch.on("ask")
        async def ask(ctx):
            answer = asyncio.get_running_loop().create_future()
            await jobs.put((ctx.principal, answer))
            return await answer

        assert (await _call(ch, "start", "alice")).ok
        result = await _call(ch, "ask", "bob")
        workers[0].cancel()
        return result

    html = str(asyncio.run(main()).ops)
    assert "bob reads none" in html


@pytest.mark.parametrize("where", ["task", "same_thread"])
def test_a_late_job_reads_defaults_and_cannot_write(ch, where):
    note = state(ch).session("note", "none")
    seen = {}

    def late():
        seen["verified"], seen["read"] = current_verified(), note.get()
        with pytest.raises(NoSessionSubject):
            note.set("written later")

    if where == "same_thread":
        jobs = []

        @ch.on("save")
        def save():
            note.set("secret of alice")
            jobs.append(pool.submit(contextvars.copy_context().run, late))

        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(
                ch.registry.dispatch, _intent(ch, "save", "alice"), principal=Principal(id="alice")
            ).result()
            jobs[0].result()
    else:
        async def main():
            go, tasks = asyncio.Event(), []

            async def wait():
                await go.wait()
                late()

            @ch.on("save")
            async def save():
                note.set("secret of alice")
                tasks.append(asyncio.create_task(wait()))

            result = await _call(ch, "save", "alice")
            go.set()
            await tasks[0]
            return result

        result = asyncio.run(main())
    assert result.ok, result
    assert seen == {"verified": None, "read": "none"}


@pytest.mark.parametrize("child", ["task", "to_thread"])
def test_work_the_action_waits_for_still_has_its_cap(ch, child):
    note = state(ch).session("note", "none")

    @ch.on(refresh=["note"])
    async def save():
        async def work():
            note.set("from the child")

        if child == "task":
            await asyncio.create_task(work())
        else:
            await asyncio.to_thread(note.set, "from the child")
        return ch.done()

    result = asyncio.run(_call(ch, "save", "alice"))
    assert "alice reads from the child" in str(result.ops)


@pytest.mark.parametrize("hook", ["before", "after"])
def test_the_hooks_of_an_inner_call_do_not_see_the_outer_cap(ch, hook):
    """A before-hook runs before the inner Cap is bound; after a refused Cap there is none."""
    seen = []

    def look(intent, _other):
        if intent.action == "inner":
            seen.append(current_verified())

    getattr(ch.registry, hook)(look)

    @ch.on("inner")
    async def inner():
        return None

    @ch.on("outer")
    async def outer():
        cap = "bad" if hook == "after" else ch.registry.mint("inner", {}, sub="bob")
        await ch.registry.async_dispatch(
            Intent(action="inner", args={}, cap=cap), principal=Principal(id="bob")
        )
        assert current_verified().subject == "alice"
        return ch.done()

    assert asyncio.run(_call(ch, "outer", "alice")).ok
    assert seen == [None]
