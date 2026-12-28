"""A route does not hold the event loop while the store of its ticket or limit waits (#180)."""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import fakeredis
import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig, Intent
from ux_channel.devtools.ticket_revoke import (
    MemoryRevocationStore,
    RedisRevocationStore,
    StateRevocationStore,
    TicketRevocationList,
    _token_id,
)
from ux_channel.host import off_loop
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.realtime import webrtc
from ux_channel.realtime.webrtc import MemoryRtcStore, sign_rtc_ticket
from ux_channel.security.push_security import sign_push_ticket
from ux_channel.security.ratelimit import MemoryRateLimiter
from ux_channel.transport.ws_limits import WsRateLimiter

HANG = 30  # only decides when a hang fails


class Gate:
    """Once armed with a name, the next such call of a store waits for ``answers``."""

    def __init__(self) -> None:
        self.armed, self.key = "", ""
        self.asked, self.answers = threading.Event(), threading.Event()

    def __call__(self, name: str, key: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            pytest.fail(f"{name} runs on the event loop")
        if name == self.armed:
            self.armed, self.key = "", key
            self.asked.set()
            assert self.answers.wait(HANG)

    async def reached(self) -> None:
        assert await asyncio.to_thread(self.asked.wait, HANG)


class SlowTickets(MemoryRevocationStore):
    def is_revoked(self, token_id):
        self.gate("is_revoked", token_id)
        return super().is_revoked(token_id)


class LateTickets(SlowTickets):
    """Its answer is old when it comes: a revoke meanwhile is not in it."""

    def is_revoked(self, token_id):
        answer = MemoryRevocationStore.is_revoked(self, token_id)
        self.gate("is_revoked", token_id)
        return answer


class SlowSockets(WsRateLimiter):
    def allow_connect(self, key):
        self.gate("allow_connect", key)
        return super().allow_connect(key)

    def allow_message(self, key):
        self.gate("allow_message", key)
        return super().allow_message(key)


class SlowRooms(MemoryRateLimiter):
    def allow(self, key, *, cost=1.0):
        self.gate("allow", key)
        return super().allow(key, cost=cost)


class SlowStore(MemoryRtcStore):
    def _gated(name):
        def call(self, *args, **options):
            self.gate(name, args[0])
            return getattr(MemoryRtcStore, name)(self, *args, **options)

        return call

    poll, signal, leave = _gated("poll"), _gated("signal"), _gated("leave")
    claim_publisher, publisher = _gated("claim_publisher"), _gated("publisher")


class SlowActions(MemoryRateLimiter):
    """The app's own: its calls take a thread."""


class Conn:
    """One request or socket, straight on the ASGI app and all on one loop."""

    def __init__(self, app, path, kind="http", method="GET", body=None):
        path, _, query = path.partition("?")
        self.sent, self.got = asyncio.Queue(), asyncio.Queue()
        scope = {
            "type": kind,
            "path": f"/ux-channel{path}",
            "raw_path": f"/ux-channel{path}".encode(),
            "root_path": "",
            "query_string": query.encode(),
            "headers": [(b"host", b"app"), (b"content-type", b"application/json")],
            "client": ("10.0.0.1", 1),
            "server": ("app", 80),
            "scheme": "ws" if kind == "websocket" else "http",
            "http_version": "1.1",
            "subprotocols": [],
            "method": method,
        }
        if kind == "websocket":
            self.sent.put_nowait({"type": "websocket.connect"})
        else:
            raw = json.dumps(body).encode() if body is not None else b""
            self.sent.put_nowait({"type": "http.request", "body": raw, "more_body": False})
        self.gone = False
        self.task = asyncio.create_task(app(scope, self.sent.get, self._send))

    async def _send(self, event):
        if self.gone:
            raise OSError("the client is gone")
        self.got.put_nowait(event)

    def say(self, **message):
        self.sent.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    async def hear(self):
        """The next event of the app; its error at once if it ended before."""
        event = asyncio.ensure_future(self.got.get())
        await asyncio.wait({event, self.task}, return_when=asyncio.FIRST_COMPLETED, timeout=HANG)
        if not event.done():
            event.cancel()
            pytest.fail(f"nothing came: {self.task}")
        return event.result()

    async def json(self):
        return json.loads((await self.hear())["text"])

    async def item(self):
        """The next item of a ``/push`` stream, None at its end."""
        body = (await self.hear())["body"].decode()
        return json.loads(body.removeprefix("data: "))["n"] if body else None

    async def end(self):
        self.task.cancel()
        await asyncio.wait({self.task}, timeout=HANG)


@pytest.fixture
def site():
    config = ChannelConfig.development(
        "routes-off-loop-secret-32-bytes!",
        push_require_auth=True,
        webrtc_require_ticket=True,
        whip_enabled=True,
        sfu_provider="livekit",
        sfu_url="wss://sfu",
        sfu_api_key="key",
        sfu_api_secret="sfu-secret-of-the-tests-32-bytes!",
    )
    app, gate = FastAPI(), Gate()
    ch = Channel.boot(app, config=config)
    ch.on("act")(lambda: None)
    tickets, reg = SlowTickets(), ch.registry
    reg.revocations.store, reg.ws_limiter = tickets, SlowSockets()
    reg.rtc_limiter = SlowRooms(rate_per_minute=600, burst=60)
    reg.rtc_store = SlowStore()
    for store in (tickets, reg.ws_limiter, reg.rtc_limiter, reg.rtc_store):
        store.gate = gate
    yield SimpleNamespace(
        ch=ch,
        app=app,
        gate=gate,
        tickets=tickets,
        push=sign_push_ticket(config, "news"),
        push2=sign_push_ticket(config, "news"),
        room=sign_rtc_ticket(config, "r", publish=True),
        room2=sign_rtc_ticket(config, "r2"),
    )
    gate.answers.set()


ROOM = "/rtc?room=r&peer=a&ticket={0.room}"
SIGNAL = {"room": "r", "from": "a", "to": "b", "op": "signal", "kind": "ice", "payload": {"candidate": ""}}
OFFER = {"method": "POST", "body": {"sdp": "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n", "type": "offer"}}
REQUESTS = {
    "push": ("is_revoked", "/push/news?ticket={0.push}", {}),
    "ws connect": ("allow_connect", "/ws?ticket={0.push}", {"kind": "websocket"}),
    "ws ticket": ("is_revoked", "/ws?ticket={0.push}", {"kind": "websocket"}),
    "ice ticket": ("is_revoked", "/rtc/ice?room=r&ticket={0.room}", {}),
    "ice limit": ("allow", "/rtc/ice?room=r&ticket={0.room}", {}),
    "room poll ticket": ("is_revoked", ROOM, {}),
    "room poll limit": ("allow", ROOM, {}),
    "room poll": ("poll", ROOM, {}),
    "room signal": ("signal", ROOM, {"method": "POST", "body": SIGNAL}),
    "room leave": ("leave", ROOM, {"method": "POST", "body": {**SIGNAL, "op": "leave"}}),
    "room ws ticket": ("is_revoked", "/rtc/ws?room=r&peer=a&ticket={0.room}", {"kind": "websocket"}),
    "whip ticket": ("is_revoked", "/whip/r?ticket={0.room}", OFFER),
    "whip": ("claim_publisher", "/whip/r?ticket={0.room}", OFFER),
    "whep ticket": ("is_revoked", "/whep/r?ticket={0.room}", OFFER),
    "whep": ("publisher", "/whep/r?ticket={0.room}", OFFER),
    "sfu ticket": ("is_revoked", "/sfu/token?ticket={0.room}", {"method": "POST", "body": {"room": "r"}}),
    "sfu limit": ("allow", "/sfu/token?ticket={0.room}", {"method": "POST", "body": {"room": "r"}}),
}


@pytest.mark.parametrize("name", REQUESTS)
def test_another_request_ends_while_a_store_waits(site, name):
    held, path, options = REQUESTS[name]

    async def main():
        site.gate.armed = held
        first = Conn(site.app, path.format(site), **options)
        await site.gate.reached()
        assert (await Conn(site.app, "/version").hear())["status"] == 200
        assert first.got.empty()
        site.gate.answers.set()
        event = await first.hear()
        # 202: published. 404: nothing to play yet.
        assert event["type"] == "websocket.accept" or event["status"] in (200, 202, 404)
        await first.end()

    asyncio.run(main())


@pytest.mark.parametrize("held", ["is_revoked", "allow_message"])
def test_a_slow_message_holds_up_only_its_own_socket_and_keeps_the_order(site, held):
    async def main():
        slow = Conn(site.app, f"/ws?ticket={site.push}", kind="websocket")
        other = Conn(site.app, f"/ws?ticket={site.push2}", kind="websocket")
        for socket in (slow, other):
            await socket.hear()
            socket.say(type="ping")
            assert [(await socket.json())["type"] for _ in range(2)] == ["hello", "pong"]
        site.gate.armed = held
        slow.say(type="subscribe", topic="news")
        slow.say(type="ping")
        await site.gate.reached()
        other.say(type="ping")
        assert (await other.json())["type"] == "pong"
        assert slow.got.empty()
        site.gate.answers.set()
        assert [(await slow.json())["type"] for _ in range(2)] == ["subscribed", "pong"]
        for socket in (slow, other):
            await socket.end()

    asyncio.run(main())


@pytest.mark.parametrize("revoked", [False, True])
def test_the_items_of_a_stream_keep_their_order_and_stop_with_the_ticket(site, revoked):
    site.ch.push_bus.filter_payload = lambda body: body

    async def main():
        streams = {_token_id(t): Conn(site.app, f"/push/news?ticket={t}") for t in (site.push, site.push2)}
        for stream in streams.values():
            assert (await stream.hear())["status"] == 200
        site.ch.push_bus.publish("news", {"n": 0})
        assert [await stream.item() for stream in streams.values()] == [0, 0]
        site.gate.armed = "is_revoked"
        site.ch.push_bus.publish("news", {"n": 1})
        await site.gate.reached()
        site.ch.push_bus.publish("news", {"n": 2})
        slow = streams.pop(site.gate.key)
        (other,) = streams.values()
        assert [await other.item(), await other.item()] == [1, 2]
        assert slow.got.empty()
        if revoked:  # by another worker: no hook of this process runs
            site.tickets.revoke(site.gate.key)
        site.gate.answers.set()
        expected = [None] if revoked else [1, 2]
        assert [await slow.item() for _ in expected] == expected
        for stream in (slow, other):
            await stream.end()

    asyncio.run(main())


def test_a_revoke_during_the_check_of_an_item_stops_that_item(site):
    site.ch.registry.revocations.store = tickets = LateTickets()
    tickets.gate = site.gate
    site.ch.push_bus.filter_payload = lambda body: body

    async def main():
        stream = Conn(site.app, f"/push/news?ticket={site.push}")
        assert (await stream.hear())["status"] == 200
        site.ch.push_bus.publish("news", {"n": 0})
        assert await stream.item() == 0
        site.gate.armed = "is_revoked"
        site.ch.push_bus.publish("news", {"n": 1})
        await site.gate.reached()
        site.ch.registry.revocations.revoke(site.push)
        site.gate.answers.set()
        assert await stream.item() is None

    asyncio.run(main())


@pytest.mark.parametrize("held", ["is_revoked", "allow_message"])
def test_a_revoke_during_the_check_of_a_message_stops_its_action(site, held):
    site.ch.registry.revocations.store = tickets = LateTickets()
    tickets.gate = site.gate
    ran = []
    site.ch.on("mark")(lambda: ran.append(1))

    async def main():
        socket = Conn(site.app, f"/ws?ticket={site.push}", kind="websocket")
        await socket.hear()
        socket.say(type="ping")
        assert [(await socket.json())["type"] for _ in range(2)] == ["hello", "pong"]
        site.gate.armed = held
        socket.say(type="intent", action="mark", args={}, cap=site.ch.registry.mint("mark", {}))
        await site.gate.reached()
        site.ch.registry.revocations.revoke(site.push)
        site.gate.answers.set()
        assert (await socket.hear())["code"] == 1008
        socket.sent.put_nowait({"type": "websocket.disconnect", "code": 1008})
        await asyncio.wait({socket.task}, timeout=HANG)
        assert socket.task.done() and not ran

    asyncio.run(main())


@pytest.fixture
def end_calls(monkeypatch):
    """Call it after the loop has ended: then the calls in the threads have ended too."""
    lanes = {name: ThreadPoolExecutor(4) for name in off_loop._lanes}
    monkeypatch.setattr(off_loop, "_lanes", lanes)
    return lambda: [pool.shutdown() for pool in lanes.values()]


async def in_room(site, room="r", ticket=None):
    """A socket that has joined, with the first checks behind it."""
    socket = Conn(site.app, f"/rtc/ws?room={room}&peer=a&ticket={ticket or site.room}", kind="websocket")
    await socket.hear()
    socket.say(op="ping")
    assert [(await socket.json())["type"] for _ in range(2)] == ["hello", "pong"]
    return socket


@pytest.mark.parametrize("held", ["is_revoked", "allow_message", "signal"])
def test_a_slow_signal_holds_up_only_its_own_socket_and_keeps_the_order(site, held):
    async def main():
        slow, other = await in_room(site), await in_room(site, "r2", site.room2)
        site.gate.armed = held
        slow.say(op="signal", to="b", kind="ice", payload={"candidate": ""})
        slow.say(op="ping")
        await site.gate.reached()
        other.say(op="ping")
        assert (await other.json())["type"] == "pong"
        assert slow.got.empty()
        site.gate.answers.set()
        assert [(await slow.json())["type"] for _ in range(2)] == ["ack", "pong"]
        for socket in (slow, other):
            await socket.end()

    asyncio.run(main())


async def in_room_during_its_poll(site, monkeypatch):
    """The socket was quiet, so it tells the room that it is still there. The store holds that poll."""
    idle = asyncio.Event()

    async def quiet(inbox, *, idle_s):
        await idle.wait()
        idle.clear()

    monkeypatch.setattr(webrtc, "await_rtc_inbox", quiet)
    socket = await in_room(site)
    site.gate.armed = "poll"
    idle.set()
    await site.gate.reached()
    assert (await socket.json())["type"] == "pong"
    return socket


async def answer_and_end(site, socket):
    for _ in range(100):  # time for what should wait for the poll and does not
        await asyncio.sleep(0.001)
    site.gate.answers.set()
    await asyncio.wait({socket.task}, timeout=HANG)
    assert socket.task.done()


@pytest.mark.parametrize("cancels", [0, 2])
def test_a_poll_that_still_runs_does_not_put_back_who_left(site, monkeypatch, end_calls, cancels):
    async def main():
        socket = await in_room_during_its_poll(site, monkeypatch)
        socket.sent.put_nowait({"type": "websocket.disconnect", "code": 1000})
        for _ in range(cancels):
            await asyncio.sleep(0.01)
            socket.task.cancel()
        await answer_and_end(site, socket)

    asyncio.run(main())
    end_calls()
    assert "r" not in site.ch.registry.rtc_store._peers


@pytest.mark.parametrize("end", ["cancelled", "gone", "revoked"])
def test_who_goes_during_the_first_poll_does_not_stay_in_the_room(site, end_calls, end):
    async def main():
        site.gate.armed = "poll"
        socket = Conn(site.app, f"/rtc/ws?room=r&peer=a&ticket={site.room}", kind="websocket")
        assert (await socket.hear())["type"] == "websocket.accept"
        await site.gate.reached()
        if end == "cancelled":
            socket.task.cancel()
        elif end == "gone":
            socket.gone = True
        else:
            site.ch.registry.revocations.revoke(site.room)
        await answer_and_end(site, socket)
        if end == "revoked":  # and no word about who is in the room
            assert (await socket.hear())["code"] == 1008
        else:
            assert socket.task.cancelled() or socket.task.exception()

    asyncio.run(main())
    end_calls()
    assert "r" not in site.ch.registry.rtc_store._peers


def test_a_revoke_during_the_check_of_a_signal_stops_it(site, monkeypatch):
    site.ch.registry.revocations.store = tickets = LateTickets()
    tickets.gate = Gate()

    async def main():
        socket = await in_room_during_its_poll(site, monkeypatch)
        tickets.gate.armed = "is_revoked"
        socket.say(op="signal", to="b", kind="ice", payload={"candidate": ""})
        await tickets.gate.reached()
        site.ch.registry.revocations.revoke(site.room)
        tickets.gate.answers.set()
        await answer_and_end(site, socket)
        assert (await socket.hear())["code"] == 1008

    asyncio.run(main())
    assert not site.ch.registry.rtc_store._signals


def test_a_reader_that_leaves_does_not_wait_for_its_ticket_check(site):
    async def main():
        stream = Conn(site.app, f"/push/news?ticket={site.push}")
        assert (await stream.hear())["status"] == 200
        site.ch.push_bus.publish("news", {"n": 0})
        await stream.hear()
        site.gate.armed = "is_revoked"
        site.ch.push_bus.publish("news", {"n": 1})
        await site.gate.reached()
        stream.sent.put_nowait({"type": "http.disconnect"})
        await asyncio.wait({stream.task}, timeout=HANG)
        ended = stream.task.done()
        site.gate.answers.set()
        assert ended

    asyncio.run(main())


def test_open_streams_do_not_hold_up_who_connects_nor_do_routes_an_action(site, monkeypatch):
    lanes = {name: ThreadPoolExecutor(1) for name in off_loop._lanes}
    monkeypatch.setattr(off_loop, "_lanes", lanes)
    site.ch.registry.action_limiter = SlowActions(rate_per_minute=600, burst=60)
    free = threading.Event()

    async def main():
        lanes["stream"].submit(free.wait, HANG)
        socket = Conn(site.app, f"/ws?ticket={site.push}", kind="websocket")
        assert (await socket.hear())["type"] == "websocket.accept"
        lanes["connect"].submit(free.wait, HANG)
        intent = Intent(action="act", args={}, cap=site.ch.registry.mint("act", {}))
        assert (await asyncio.wait_for(site.ch.registry.async_dispatch(intent), HANG)).ok
        assert not free.is_set()
        free.set()
        await socket.end()

    try:
        asyncio.run(main())
    finally:
        free.set()
        for pool in lanes.values():
            pool.shutdown()


def test_what_may_wait(tmp_path):
    redis, sockets = fakeredis.FakeRedis(decode_responses=True), WsRateLimiter()
    in_memory = [
        MemoryRtcStore(),
        TicketRevocationList(),
        TicketRevocationList(StateRevocationStore(MemoryStateStore())),
        sockets,
    ]
    assert not any(map(off_loop.may_wait, in_memory))
    sockets._redis = redis
    shared = [
        TicketRevocationList(RedisRevocationStore(redis)),
        TicketRevocationList(StateRevocationStore(FileStateStore(tmp_path / "state.db"))),
        sockets,
    ]
    assert all(map(off_loop.may_wait, shared))
