"""Redis that does not answer a subscribe holds up that client, not the worker."""

from __future__ import annotations

import asyncio
import threading

import fakeredis
import httpx
import pytest
from fastapi import FastAPI

from ux_channel import Channel, Principal
from ux_channel.host.config import ChannelConfig
from ux_channel.redis_extra import RedisPushBackend, RedisPushBus

SECRET = "test-secret-key-32chars-minimum!!"
HANG = 30  # only decides when a hang fails


class SilentRedis(fakeredis.FakeRedis):
    """Answers a publish or a subscribe only once ``answers`` is set."""

    def __init__(self, server) -> None:
        super().__init__(server=server, decode_responses=True)
        self.asked, self.answers, self.in_time = threading.Event(), threading.Event(), []

    def publish(self, *args, **kwargs):
        self.asked.set()
        self.in_time.append(self.answers.wait(HANG))
        return super().publish(*args, **kwargs)

    def pubsub(self, **kwargs):
        self.answers.wait(HANG)
        return super().pubsub(**kwargs)


class UnconfirmingRedis(fakeredis.FakeRedis):
    """Takes a SUBSCRIBE for a topic, and carries it out once ``answers`` is set."""

    def __init__(self, server) -> None:
        super().__init__(server=server, decode_responses=True)
        self.sent, self.answers = threading.Event(), threading.Event()

    def pubsub(self, **kwargs):
        real, waiting = super().pubsub(**kwargs), []
        subscribe, get_message = real.subscribe, real.get_message

        def send(*channels):
            if ":wake:" in channels[0]:
                return subscribe(*channels)
            waiting.extend(channels)

        def answer(**kw):
            if waiting:
                self.sent.set()
                self.answers.wait(HANG)
                subscribe(*waiting)
                waiting.clear()
            return get_message(**kw)

        real.subscribe, real.get_message = send, answer
        return real


async def _until(ready) -> None:
    async with asyncio.timeout(HANG):
        while not ready():
            await asyncio.sleep(0.01)


@pytest.fixture
def server():
    server = fakeredis.FakeServer()
    yield server
    server.connected = True  # else a push listener retries, and logs it, until the process ends


def _other_worker(server) -> RedisPushBackend:
    return RedisPushBackend(fakeredis.FakeRedis(server=server, decode_responses=True))


@pytest.mark.parametrize(
    ("kind", "path", "topic"),
    [
        ("http", "/push/public.t", "public.t"),
        ("http", "/mcp/resources/subscribe", "mcp.resource.t"),
        ("websocket", "/ws", "public.t"),
    ],
)
def test_other_requests_are_served_while_a_subscribe_waits(server, kind, path, topic) -> None:
    redis = SilentRedis(server)
    app = FastAPI()
    cfg = ChannelConfig.development(
        secret=SECRET, allow_memory_stores=True, mount_agent_mcp=True, ws_require_origin=False,
        agent_token="agent-tok", agent_principal=Principal(id="agent"), agent_rooms=("t",),
    )
    ch = Channel.boot(app, config=cfg, auto_redis=False)
    ch.registry.push_bus = ch.push_bus = RedisPushBus(redis)
    query = {"/ws": f"topics={topic}", "/push/public.t": ""}.get(path, f"topic={topic}")
    scope = {
        "type": kind,
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "ws" if kind == "websocket" else "http",
        "path": f"/ux-channel{path}",
        "raw_path": f"/ux-channel{path}".encode(),
        "root_path": "",
        "query_string": query.encode(),
        "headers": [(b"host", b"test"), (b"authorization", b"Bearer agent-tok")],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
        "subprotocols": [],
    }

    async def run() -> None:
        sent: asyncio.Queue = asyncio.Queue()
        leave = asyncio.Event()
        opened = False

        async def receive():
            nonlocal opened
            if not opened:
                opened = True
                if kind == "websocket":
                    return {"type": "websocket.connect"}
                return {"type": "http.request", "body": b"", "more_body": False}
            await leave.wait()
            return {"type": f"{kind}.disconnect", "code": 1000}

        async def message_with(text: str) -> None:
            while text not in str(await asyncio.wait_for(sent.get(), HANG)):
                pass

        told = "http.response.start" if kind == "http" else "subscribed"
        client = asyncio.create_task(app(scope, receive, sent.put))
        while not redis.asked.is_set():
            assert not client.done(), (list(sent._queue), client)
            await asyncio.sleep(0.01)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as http:
            assert (await http.get("/ux-channel/version")).status_code == 200
        assert told not in str(list(sent._queue))  # the client is not told too early
        redis.answers.set()
        await message_with(told)
        _other_worker(server).publish(topic, {"ok": True, "ops": [], "message": "from-the-other"})
        await message_with("from-the-other")
        leave.set()
        await asyncio.wait_for(client, HANG)

    asyncio.run(run())
    assert all(redis.in_time)
    assert ch.push_bus.backend._local == {}


def test_a_subscribe_given_up_while_it_waits_keeps_no_queue(server) -> None:
    redis = SilentRedis(server)
    backend = RedisPushBackend(redis)

    async def run() -> None:
        joining = backend.subscribe_local("t", asyncio.Queue())
        while not redis.asked.is_set():
            await asyncio.sleep(0.01)
        joining.cancel()
        with pytest.raises(asyncio.CancelledError):
            await joining

    try:
        asyncio.run(run())
        assert backend._local == {}
    finally:
        redis.answers.set()


def test_a_failed_subscribe_on_a_loop_raises_and_keeps_no_queue(server) -> None:
    backend = RedisPushBackend(
        fakeredis.FakeRedis(server=server, decode_responses=True), soft_fail=False
    )
    server.connected = False

    async def run() -> None:
        with pytest.raises(Exception, match="(?i)connect"):
            await backend.subscribe_local("t", asyncio.Queue())

    asyncio.run(run())
    assert backend._local == {}


def test_a_second_reader_waits_until_redis_confirms_the_topic(server) -> None:
    redis = UnconfirmingRedis(server)
    backend = RedisPushBackend(redis)

    async def run() -> None:
        queues = [asyncio.Queue(), asyncio.Queue()]
        first = backend.subscribe_local("t", queues[0])
        await _until(redis.sent.is_set)
        second = backend.subscribe_local("t", queues[1])
        assert second is not None, "told while Redis has not confirmed the topic"
        redis.answers.set()
        await asyncio.gather(first, second)
        _other_worker(server).publish("t", {"n": 1})
        for queue in queues:
            assert await asyncio.wait_for(queue.get(), HANG) == {"n": 1}

    try:
        asyncio.run(run())
    finally:
        redis.answers.set()


def test_a_subscribe_that_hangs_does_not_keep_the_process(server) -> None:
    redis = SilentRedis(server)
    backend = RedisPushBackend(redis)
    before = set(threading.enumerate())

    async def run() -> None:
        joining = backend.subscribe_local("t", asyncio.Queue())
        await _until(redis.asked.is_set)
        # The interpreter waits at exit for each thread that is not a daemon.
        assert [t for t in set(threading.enumerate()) - before if not t.daemon] == []
        redis.answers.set()
        await joining

    try:
        asyncio.run(run())
    finally:
        redis.answers.set()


def test_given_up_subscribes_leave_no_threads_while_redis_hangs(server) -> None:
    redis = SilentRedis(server)
    backend = RedisPushBackend(redis)
    before = set(threading.enumerate())

    def joining() -> int:
        return sum(t.name.startswith("ux-redis-join") for t in set(threading.enumerate()) - before)

    async def run() -> None:
        tries = [backend.subscribe_local(f"t{n}", asyncio.Queue()) for n in range(5)]
        await _until(redis.asked.is_set)
        for each in tries:
            each.cancel()
        await _until(lambda: joining() <= 1)  # the one that waits for Redis itself

    try:
        asyncio.run(run())
        assert backend._local == {}
    finally:
        redis.answers.set()


def test_topics_that_cannot_join_wait_at_the_same_time(server, monkeypatch) -> None:
    redis = SilentRedis(server)
    backend = RedisPushBackend(redis)
    waiting: list = []
    monkeypatch.setattr(redis, "publish", lambda *args: 1)  # the wake-up works
    monkeypatch.setattr(backend, "_listen", lambda: None)  # but the listener cannot join
    wait_for = backend._joined.wait_for

    def record(joined, timeout):
        waiting.append(timeout)
        return wait_for(joined, HANG)

    monkeypatch.setattr(backend._joined, "wait_for", record)

    async def run() -> None:
        tries = [backend.subscribe_local(f"t{n}", asyncio.Queue()) for n in range(3)]
        try:
            async with asyncio.timeout(HANG / 2):
                while len(waiting) < 3:
                    await asyncio.sleep(0.01)
        finally:
            with backend._joined:
                backend._redis_topics.update(["t0", "t1", "t2"])
                backend._joined.notify_all()
        await asyncio.gather(*tries)

    asyncio.run(run())
