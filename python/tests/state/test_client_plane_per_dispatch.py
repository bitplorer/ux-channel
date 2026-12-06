"""st.client ops belong to the dispatch that queued them, never to another visitor's."""
from __future__ import annotations

import asyncio

from ux_channel import Channel, state
from ux_channel.host.config import ChannelConfig
from ux_channel.host.context import Principal
from ux_channel.protocol.types import Intent

SECRET = "dev-secret-key-32chars-minimum!!!!"


def _colors(result) -> list:
    return [dict(o)["value"] for o in result.ops if dict(o).get("op") == "signal.set"]


def _boot(*, take: bool):
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    st = state(ch)
    gate = asyncio.Event()

    @ch.on
    async def pick(color: str):
        st.client.set("ui.color", color)
        if color == "red":
            await gate.wait()  # alice is still running while bob runs to the end
        # take=True drains through st.done(); False is ux-behavior's
        # ChannelClientBackend.set, which only queues.
        return st.done() if take else ch.done()

    return ch, st, gate


async def _interleave(ch, gate):
    def call(who, color):
        cap = ch.registry.mint("pick", {"color": color}, sub=who)
        intent = Intent(action="pick", args={"color": color}, cap=cap)
        return ch.registry.async_dispatch(intent, principal=Principal(id=who))

    alice = asyncio.create_task(call("alice", "red"))
    await asyncio.sleep(0.05)  # alice has queued "red" and is waiting
    bob = await call("bob", "blue")
    gate.set()
    return await alice, bob


def test_interleaved_dispatches_do_not_share_client_ops_via_done():
    ch, st, gate = _boot(take=True)
    alice, bob = asyncio.run(_interleave(ch, gate))
    assert alice.ok and bob.ok
    assert _colors(alice) == ["red"]
    assert _colors(bob) == ["blue"]
    assert st.client.describe()["pending"] == 0


def test_queued_client_ops_reach_own_result_and_do_not_pile_up():
    ch, st, gate = _boot(take=False)

    async def rounds():
        out = []
        for _ in range(3):
            gate.clear()
            out.append(await _interleave(ch, gate))
        return out

    for alice, bob in asyncio.run(rounds()):
        assert _colors(alice) == ["red"]
        assert _colors(bob) == ["blue"]
    assert st.client.describe()["pending"] == 0
    assert st.client.take() == []


def test_sync_dispatch_drains_into_its_result():
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    st = state(ch)

    @ch.on
    def theme():
        st.client.set("ui.theme", "dark")
        return ch.done()

    cap = ch.registry.mint("theme", {}, sub="alice")
    r = ch.registry.dispatch(
        Intent(action="theme", args={}, cap=cap), principal=Principal(id="alice")
    )
    assert _colors(r) == ["dark"]
    assert st.client.take() == []


def test_failed_action_drops_its_client_ops():
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    st = state(ch)

    @ch.on
    def boom():
        st.client.set("ui.theme", "dark")
        raise RuntimeError("no")

    cap = ch.registry.mint("boom", {}, sub="alice")
    r = ch.registry.dispatch(
        Intent(action="boom", args={}, cap=cap), principal=Principal(id="alice")
    )
    assert r.ok is False
    assert _colors(r) == []
    assert st.client.take() == []


def _fresh():
    return state(Channel.boot(config=ChannelConfig.development(secret=SECRET)))


def test_ops_queued_outside_a_dispatch_reach_no_request():
    st = _fresh()
    st.client.set("ui.boot", "STARTUP")  # startup / import time, no dispatch

    async def page(tag):  # a page render: also outside any dispatch
        st.client.set("ui.page", tag)
        await asyncio.sleep(0.01)
        return st.client.take()

    async def main():
        return await asyncio.gather(page("p1"), page("p2"))

    assert asyncio.run(main()) == [[], []]
    assert st.client.describe()["pending"] == 0


def test_background_worker_outside_a_dispatch_does_not_grow():
    import contextvars

    st = _fresh()
    st.client.set("ui.boot", 1)
    ctx = contextvars.copy_context()  # a worker started from the startup context

    def worker():
        for i in range(5000):
            st.client.set("ui.bg", i)
        return st.client.describe()["pending"]

    assert ctx.run(worker) == 0
    assert st.client.describe()["pending"] == 0


def test_ops_set_after_the_dispatch_returned_are_dropped():
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    st = state(ch)
    seen = {}

    @ch.on
    async def spawn():
        async def later():
            await asyncio.sleep(0.01)  # the dispatch has returned by now
            for i in range(1000):
                st.client.set("ui.tick", i)
            seen["pending"] = st.client.describe()["pending"]

        seen["task"] = asyncio.create_task(later())
        return ch.done()

    async def main():
        cap = ch.registry.mint("spawn", {}, sub="alice")
        r = await ch.registry.async_dispatch(
            Intent(action="spawn", args={}, cap=cap), principal=Principal(id="alice")
        )
        await seen["task"]
        return r

    r = asyncio.run(main())
    assert _colors(r) == []
    assert seen["pending"] == 0


def test_returned_failure_drops_its_client_ops():
    from ux_channel.protocol.types import Result

    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    st = state(ch)

    @ch.on
    def refuse():
        st.client.set("ui.theme", "dark")
        return Result.failure("bad_request", "no")

    cap = ch.registry.mint("refuse", {}, sub="alice")
    r = ch.registry.dispatch(
        Intent(action="refuse", args={}, cap=cap), principal=Principal(id="alice")
    )
    assert r.ok is False
    assert _colors(r) == []
