"""A revoked ticket stays refused by its Channel, at every door (#103)."""

from __future__ import annotations

import asyncio
import threading
import time

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisDown
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig
from ux_channel.realtime.webrtc import reset_rtc_store
from ux_channel.workplace import (
    WorkplaceTicketError,
    issue_mesh_membership,
    sign_workplace_ticket,
    workplace,
    workplace_from_membership,
)

SECRET = "dev-secret-key-32chars-minimum!!!!"
REDIS = "redis://cache:6379/0"


@pytest.fixture
def server(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "ux_channel.redis_extra._client",
        lambda url: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    monkeypatch.delenv("REDIS_URL", raising=False)
    reset_rtc_store()
    yield server
    server.connected = True
    reset_rtc_store()


def _boot(redis_url=None, path="/ux-channel", **extra):
    cfg = ChannelConfig.development(
        secret=SECRET, path=path, redis_url=redis_url, enforce_same_origin=False,
        allow_memory_stores=True, push_require_auth=True, rate_limit_per_minute=0,
        webrtc_enabled=True, webrtc_require_ticket=True, **extra,
    )
    app = FastAPI()
    return Channel.boot(app, config=cfg), app


def _ws(ch, app, query):
    try:
        with TestClient(app).websocket_connect(f"{ch.config.path}{query}") as ws:
            return ws.receive_json()["type"] == "hello"
    except WebSocketDisconnect:
        return False


async def _push(app, url, ticket, *, leave_at_start):
    """GET the SSE stream; ends when the server ends it, or at its start if asked."""
    status = []
    left = asyncio.Event()

    async def receive():
        await left.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
            if leave_at_start:
                left.set()

    scope = {
        "type": "http", "method": "GET", "path": url, "raw_path": url.encode(),
        "query_string": f"ticket={ticket}".encode(), "headers": [], "root_path": "",
        "scheme": "http", "http_version": "1.1", "asgi": {"version": "3.0"},
        "server": ("testserver", 80), "client": ("testclient", 1),
    }
    await asyncio.wait_for(app(scope, receive, send), 5)
    return status[0]


def _workplace(ch, ticket):
    try:
        workplace(ch, ticket_token=ticket, attach=False)
        return True
    except WorkplaceTicketError:
        return False


DOORS = {
    "ws": (
        lambda ch: ch.sign_push("orders"),
        lambda ch, app, t: _ws(ch, app, f"/ws?ticket={t}&topics=orders"),
    ),
    "ws-without-topic": (
        lambda ch: ch.sign_push("orders"),
        lambda ch, app, t: _ws(ch, app, f"/ws?ticket={t}"),
    ),
    "push": (
        lambda ch: ch.sign_push("orders"),
        lambda ch, app, t: asyncio.run(
            _push(app, f"{ch.config.path}/push/orders", t, leave_at_start=True)
        ) == 200,
    ),
    "rtc-http": (
        lambda ch: ch.webrtc.sign_ticket("lobby", sub="u"),
        lambda ch, app, t: TestClient(app).get(
            f"{ch.config.path}/rtc/ice", params={"room": "lobby", "ticket": t}
        ).status_code == 200,
    ),
    "rtc-ws": (
        lambda ch: ch.webrtc.sign_ticket("lobby", sub="u"),
        lambda ch, app, t: _ws(ch, app, f"/rtc/ws?room=lobby&peer=peer_one&ticket={t}"),
    ),
    "workplace": (
        lambda ch: sign_workplace_ticket(ch.config, "desk", sub="u", scopes=["pos"]),
        lambda ch, app, t: _workplace(ch, t),
    ),
}


@pytest.fixture(params=DOORS)
def door(request):
    return DOORS[request.param]


def test_stays_revoked_after_another_channel_boots_with_redis(server, door):
    sign, admitted = door
    ch, app = _boot()
    ticket = sign(ch)
    assert admitted(ch, app, ticket)
    ch.revoke_ticket(ticket)
    assert not admitted(ch, app, ticket)
    _boot(REDIS, path="/other")
    assert not admitted(ch, app, ticket)


def test_workers_of_one_channel_share_revokes_and_other_paths_do_not(server, door):
    sign, admitted = door
    worker_1, _ = _boot(REDIS, path="/a")
    worker_2, app_2 = _boot(REDIS, path="/a")
    other, other_app = _boot(REDIS, path="/b")
    ticket = sign(worker_1)
    worker_1.revoke_ticket(ticket)
    assert not admitted(worker_2, app_2, ticket)
    assert admitted(other, other_app, ticket)


@pytest.mark.parametrize("redis_url", [None, REDIS])
def test_stays_revoked_for_the_whole_life_of_the_ticket(server, monkeypatch, redis_url):
    """The list used to forget after push_ticket_max_age (300 s) whatever the ticket was."""
    ch, _ = _boot(redis_url)
    mem = issue_mesh_membership(ch, "desk", sub="u", scopes=["pos"], max_age=80_000)
    ch.revoke_ticket(mem.workplace_ticket)
    if redis_url:
        client = fakeredis.FakeRedis(server=server, decode_responses=True)
        (key,) = client.keys("uidch:revoke:*")
        assert client.ttl(key) > 80_000
        return
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 79_000)
    with pytest.raises(WorkplaceTicketError, match="revoked"):
        workplace_from_membership(ch, mem, attach=False)


def test_redis_down_refuses_a_ticket(server):
    ch, _ = _boot(REDIS)
    ticket = sign_workplace_ticket(ch.config, "desk", sub="u", scopes=["pos"])
    assert _workplace(ch, ticket)
    server.connected = False
    with pytest.raises(RedisDown):
        workplace(ch, ticket_token=ticket, attach=False)
    with pytest.raises(RedisDown):  # the caller learns that the revoke was not stored
        ch.revoke_ticket(ticket)


@pytest.mark.parametrize("name", ["ws", "rtc-ws"])
def test_revoke_closes_the_open_socket(server, name):
    ch, app = _boot()
    ticket = DOORS[name][0](ch)
    query = {
        "ws": f"/ws?ticket={ticket}",
        "rtc-ws": f"/rtc/ws?room=lobby&peer=peer_one&ticket={ticket}",
    }[name]
    with TestClient(app).websocket_connect(f"/ux-channel{query}") as ws:
        assert ws.receive_json()["type"] == "hello"
        ch.revoke_ticket(ticket)
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 1008


def test_revoke_from_another_thread_ends_an_idle_push_stream(server, monkeypatch):
    ch, app = _boot()
    ticket = ch.sign_push("orders")

    def revoke():
        worker = threading.Thread(target=ch.revoke_ticket, args=(ticket,))
        worker.start()
        worker.join()

    real = asyncio.wait_for

    def wait_for(aw, timeout):
        if timeout == 15.0:  # the stream goes idle: revoke once it is parked
            asyncio.get_running_loop().call_soon(revoke)
        return real(aw, timeout)

    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    stream = _push(app, "/ux-channel/push/orders", ticket, leave_at_start=False)
    # Debug mode refuses loop calls from the wrong thread, so an unsafe wake-up is always
    # lost. That wedges the loop for good, hence the thread.
    ended = []
    host = threading.Thread(
        target=lambda: ended.append(asyncio.run(stream, debug=True)), daemon=True
    )
    host.start()
    host.join(10)
    assert ended == [200]
