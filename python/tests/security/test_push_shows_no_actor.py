"""What a push paints has nothing of the visitor whose action sent it."""

from __future__ import annotations

import asyncio
import contextvars

import pytest

from ux_channel import Channel, ChannelConfig, Intent, Principal, Region, state
from ux_channel.host.context import _client_var, _identity, _request_var, current_verified
from ux_channel.host.region_component import _publish_refresh
from ux_channel.protocol.capability import CapError

current_user = contextvars.ContextVar("current_user", default=None)  # an app or a package sets it


def usable(ch, cap, visitor):
    try:
        ch.registry._caps.verify(cap, "open", {}, expected_sub=visitor)
    except CapError:
        return False
    return True


@pytest.fixture
def ch():
    ch = Channel.boot(
        config=ChannelConfig.development("push-shows-no-actor-32-bytes!!!!", allow_memory_stores=True)
    )
    note = state(ch).session("note", "empty")
    ch.painted = painted = []

    class Box(Region):
        def render(self, ctx):
            cap = ch.control("open", sub=current_user.get()).as_dict()["data-channel-cap"]
            painted.append(
                {
                    "principal": ctx.principal and ctx.principal.id,
                    "user": ctx.user_id,
                    "scope": dict(ctx.scope),
                    "verified": current_verified() and current_verified().subject,
                    "session": note(),
                    "request": _identity(_request_var),
                    "address": _identity(_client_var),
                    "app": current_user.get(),
                    "bob can use the control": usable(ch, cap, "bob"),
                }
            )
            return "box"

        @Region.action(broadcast="room")
        def broadcast_sync(self):
            note.set("private")

        @Region.action(broadcast="room")
        async def broadcast_async(self):
            note.set("private")

        @Region.action
        def topic_sync(self):
            note.set("private")

        @Region.action
        async def topic_async(self):
            note.set("private")

    ch.box = ch.use(Box)
    ch.on("open")(lambda: None)
    ch.sent = []
    ch.push_bus.publish = lambda topic, body: ch.sent.append(topic) or 1

    def publish():
        note.set("private")
        ch.live.publish("room", "box")

    def fallback():
        note.set("private")
        _publish_refresh(ch, "room", ["box"])

    async def publish_async():
        publish()

    async def job():
        note.set("private")
        await asyncio.create_task(later())

    async def later():
        ch.live.publish("room", "box")

    for name, fn in {
        "publish_sync": publish, "publish_async": publish_async, "fallback": fallback, "job": job
    }.items():
        ch.on(name, refresh=["box"])(fn)
    return ch


def act(ch, action):
    current_user.set("alice")
    ch.box.broadcast_on(*(["room"] if "topic" in action else []))
    intent = Intent(action=action, args={}, cap=ch.mint(action, {}, sub="alice"))
    alice = Principal(id="alice")
    return asyncio.run(
        ch.registry.async_dispatch(intent, principal=alice, request="her request", client="10.0.0.1")
    )


NOBODY = {
    "principal": None, "user": None, "scope": {}, "verified": None, "session": "empty",
    "request": None, "address": None, "app": None, "bob can use the control": True,
}  # fmt: skip


@pytest.mark.parametrize(
    "action",
    ["publish_sync", "publish_async", "fallback", "job"]
    + [f"box.{way}_{kind}" for way in ("broadcast", "topic") for kind in ("sync", "async")],
)
def test_a_push_shows_nothing_of_the_visitor_who_acted(ch, action):
    assert act(ch, action).ok
    push, own = ch.painted
    assert ch.sent == ["room"]
    assert push == NOBODY
    # Her own refresh still knows her.
    assert (own["principal"], own["session"], own["app"]) == ("alice", "private", "alice")
    assert not own["bob can use the control"]


def test_a_push_to_a_private_topic_paints_for_the_visitor_it_names(ch):
    painted = []

    @ch.region("orders")
    def orders(ctx):  # as in STATE.md
        painted.append(ctx.user_id or ctx.scope["user_id"])
        return "orders"

    @ch.on("ship", refresh=["orders"])
    def ship():
        ch.live.publish("user.bob", "orders", scope={"user_id": "bob"})

    assert act(ch, "ship").ok
    assert painted == ["bob", "alice"]


def test_an_op_queued_while_a_push_paints_does_not_reach_the_actor(ch):
    @ch.region("busy")
    def busy(ctx):
        state(ch).client.set("open", True)
        return "busy"

    @ch.on("go")
    def go():
        ch.live.publish("room", "busy")

    assert act(ch, "go").ops == []
