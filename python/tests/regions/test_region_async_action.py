"""An ``async def`` method under ``@Region.action`` runs (#164)."""

from __future__ import annotations

import asyncio

import pytest

from ux_channel import Channel, ChannelConfig, Region
from ux_channel.host.context import Principal
from ux_channel.host.registry import AsyncDispatchRequired
from ux_channel.protocol.types import Intent


class Box(Region):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.log = []

    def render(self, ctx):
        return f"<b>{self.state_get('n', 0)}</b>"

    @Region.action(notice="Saved")
    async def add(self, by: int = 1):
        self.log.append("start")
        await asyncio.sleep(0)
        self.state_change("n", lambda n: n + by, default=0)
        self.log.append("end")

    @Region.action(auth=True)
    async def private(self):
        self.log.append("private ran")

    @Region.action
    async def whose(self, ctx, principal, note: str):
        self.log.append((ctx.principal.id, principal.id, note))

    @Region.action(broadcast="public.box")
    async def shout(self):
        await asyncio.sleep(0)
        self.log.append("done")


@pytest.fixture
def box():
    ch = Channel.boot(
        config=ChannelConfig.development(
            secret="region-async-secret-32-bytes!!!!!", allow_memory_stores=True, require_cap=False
        )
    )
    return ch.use(Box)


def call(box, method, principal=None, **args):
    intent = Intent(action=f"box.{method}", args=args)
    return box.ch.registry.async_dispatch(intent, principal=principal)


def test_it_runs_and_refreshes_its_region(box):
    result = asyncio.run(call(box, "add", by=3))
    assert result.ok, result.error
    assert box.state_get("n") == 3
    ops = str([op if isinstance(op, dict) else vars(op) for op in result.ops])
    assert "<b>3</b>" in ops and "Saved" in ops


def test_two_calls_that_wait_at_the_same_time_both_count(box):
    async def both():
        return await asyncio.gather(call(box, "add"), call(box, "add"))

    assert all(r.ok for r in asyncio.run(both()))
    assert box.log == ["start", "start", "end", "end"]
    assert box.state_get("n") == 2


def test_auth_is_checked_before_it_runs(box):
    assert asyncio.run(call(box, "private")).error.code == "unauthorized"
    assert box.log == []
    assert asyncio.run(call(box, "private", principal=Principal(id="ann"))).ok
    assert box.log == ["private ran"]


def test_it_gets_ctx_and_principal(box):
    assert asyncio.run(call(box, "whose", principal=Principal(id="ann"), note="hi")).ok
    assert box.log == [("ann", "ann", "hi")]


def test_a_broadcast_goes_out_after_the_method_ended(box, monkeypatch):
    monkeypatch.setattr(box.ch.live, "publish_newest", lambda topic, *uids: box.log.append((topic, *uids)))
    assert asyncio.run(call(box, "shout")).ok
    assert box.log == ["done", ("public.box", "box")]


def test_sync_dispatch_refuses_it_like_any_async_action(box):
    with pytest.raises(AsyncDispatchRequired):
        box.ch.registry.dispatch(Intent(action="box.add", args={}))
    assert box.log == []
