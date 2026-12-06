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
