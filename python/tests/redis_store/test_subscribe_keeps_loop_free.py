"""Redis that does not answer a subscribe holds up that client, not the worker."""

from __future__ import annotations

import asyncio
import threading

import fakeredis
import httpx
import pytest
from fastapi import FastAPI

from ux_channel import Channel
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


@pytest.fixture
def server():
    return fakeredis.FakeServer()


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
        secret=SECRET, allow_memory_stores=True, mount_agent_mcp=True, agent_token="agent-tok", ws_require_origin=False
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
