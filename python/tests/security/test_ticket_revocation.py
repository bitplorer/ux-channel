"""A revoked ticket stays refused by its Channel, at every door (#103)."""

from __future__ import annotations

import asyncio
import secrets
import string
import threading
import time

import fakeredis
import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisDown
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.devtools.ticket_revoke import StateRevocationStore
from ux_channel.host.registry import ActionRegistry
from ux_channel.host.stores import FileStateStore
from ux_channel.security import push_security
from ux_channel.workplace import (
    WorkplaceTicketError,
    issue_mesh_membership,
    sign_workplace_ticket,
    workplace,
    workplace_from_membership,
)
from ux_channel.workplace import ticket as workplace_ticket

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
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    yield server
    server.connected = True


def _boot(redis_url=None, path="/ux-channel", secret=SECRET, **extra):
    cfg = ChannelConfig.development(
        secret=secret, path=path, redis_url=redis_url, enforce_same_origin=False,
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


async def _push(app, url, ticket, *, leave_at_start, headers=()):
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
        "query_string": f"ticket={ticket}".encode(), "headers": list(headers), "root_path": "",
        "scheme": "http", "http_version": "1.1", "asgi": {"version": "3.0"},
        "server": ("testserver", 80), "client": ("testclient", 1),
    }
    # Longer than the 15 s idle wait, which a test may skip on this loop's clock.
    await asyncio.wait_for(app(scope, receive, send), 20)
    return status[0]


def _when_idle(monkeypatch, ch, act):
    """Call ``act`` each time a stream opened on ``ch`` from now on waits for a message.

    Replacing ``asyncio.wait_for`` would also catch streams that other tests left open (#263).
    """
    bus = ch.registry.push_bus
    join = bus.subscribe

    def subscribe(topic, queue):
        get = queue.get

        def idle():
            act()
            return get()

        queue.get = idle
        return join(topic, queue)

    monkeypatch.setattr(bus, "subscribe", subscribe)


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


@pytest.mark.parametrize("name", ["push", "workplace"])
def test_revoking_one_ticket_leaves_its_twin_of_the_same_second(server, name, monkeypatch):
    sign, admitted = DOORS[name]
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    ch, app = _boot()
    ann, eve = sign(ch), sign(ch)
    ch.revoke_ticket(eve)
    assert not admitted(ch, app, eve)
    assert admitted(ch, app, ann)


@pytest.mark.parametrize("name", ["ws", "ws-without-topic", "push", "workplace"])
def test_a_ticket_without_its_random_part_is_refused(server, name):
    sign, admitted = DOORS[name]
    ch, app = _boot()
    module = workplace_ticket if name == "workplace" else push_security
    signer = module._serializer(ch.config if name == "workplace" else SECRET)
    claims = signer.loads(sign(ch))
    assert admitted(ch, app, signer.dumps(claims))
    claims.pop("jti", None)
    assert not admitted(ch, app, signer.dumps(claims))


def test_a_workplace_subject_is_never_cut(server):
    ch, _ = _boot()
    assert sign_workplace_ticket(ch.config, "desk", sub="x" * 128)
    with pytest.raises(ValueError, match="128"):
        sign_workplace_ticket(ch.config, "desk", sub="x" * 129)


def test_another_spelling_of_a_revoked_ticket_is_refused(server, door):
    """Base64 has spare bits and optional padding, so a signature has several spellings."""
    sign, admitted = door
    ch, app = _boot()
    ticket = sign(ch)
    letters = string.ascii_uppercase + string.ascii_lowercase + string.digits + "-_"
    respelled = ticket[:-1] + letters[letters.index(ticket[-1]) ^ 1]
    assert admitted(ch, app, ticket + "=") and admitted(ch, app, respelled)
    ch.revoke_ticket(respelled)
    for spelling in (ticket, ticket + "=", respelled):
        assert not admitted(ch, app, spelling)


def test_channels_on_one_redis_share_revokes(server, door):
    sign, admitted = door
    worker_1, _ = _boot(REDIS, path="/a")
    worker_2, app_2 = _boot(REDIS, path="/a")
    other, other_app = _boot(REDIS, path="/b")
    ticket = sign(worker_1)
    worker_1.revoke_ticket(ticket)
    assert not admitted(worker_2, app_2, ticket)
    assert not admitted(other, other_app, ticket)


def test_same_ticket_content_under_another_secret_is_another_ticket(server, monkeypatch):
    sign, admitted = DOORS["rtc-http"]
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    ch, _ = _boot(REDIS)
    other, other_app = _boot(REDIS, secret="another-secret-key-32chars-minimum!")
    monkeypatch.setattr(secrets, "token_urlsafe", lambda n: "same")
    ticket, theirs = sign(ch), sign(other)
    assert ticket.rpartition(".")[0] == theirs.rpartition(".")[0]
    ch.revoke_ticket(ticket)
    assert admitted(other, other_app, theirs)


def test_file_state_store_keeps_revokes_across_workers_and_restarts(server, door, monkeypatch, tmp_path):
    sign, admitted = door
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "state.sqlite"))
    ch, _ = _boot()
    ticket = sign(ch)
    ch.revoke_ticket(ticket)
    worker, app = _boot()
    assert not admitted(worker, app, ticket)


def test_production_boot_warns_when_revokes_stay_in_the_process(
    server, caplog, monkeypatch, tmp_path
):
    prod = {"secret": SECRET, "allow_memory_stores": True}
    Channel.boot(config=ChannelConfig.production(**prod))
    assert "ticket revokes are kept in this process only" in caplog.text
    caplog.clear()
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "state.sqlite"))
    Channel.boot(config=ChannelConfig.production(**prod))
    assert "ticket revokes" not in caplog.text


@pytest.mark.parametrize("kept_in", ["memory", "file", "redis"])
def test_a_second_revoke_never_shortens_the_first(server, monkeypatch, tmp_path, kept_in):
    if kept_in == "file":
        monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "state.sqlite"))
    ch, _ = _boot(REDIS if kept_in == "redis" else None)
    day = 86400
    ch.revoke_ticket("a.b.c", ttl_s=90 * day)
    ch.revoke_ticket("a.b.c")
    ch.revoke_ticket("d.e.f")
    ch.revoke_ticket("d.e.f", ttl_s=90 * day)
    if kept_in == "redis":
        client = fakeredis.FakeRedis(server=server, decode_responses=True)
        assert [client.ttl(k) > 89 * day for k in client.keys("uidch:revoke:*")] == [True, True]
        return
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 89 * day)
    assert ch.registry.revocations.is_revoked("a.b.c")
    assert ch.registry.revocations.is_revoked("d.e.f")


@pytest.mark.parametrize("step", ["set_if_absent", "get", "change", "set", "expire"])
def test_a_shorter_revoke_at_the_same_moment_never_wins_in_a_file(tmp_path, step):
    """Another process revokes for longer right after ``step`` of our revoke."""
    path, day = str(tmp_path / "state.sqlite"), 86400
    ours, theirs = FileStateStore(path), FileStateStore(path)
    StateRevocationStore(ours).revoke("t", ttl_s=30 * day)
    real = getattr(ours, step)

    def then_theirs(*args, **kw):
        setattr(ours, step, real)
        out = real(*args, **kw)
        StateRevocationStore(theirs).revoke("t", ttl_s=90 * day)
        return out

    setattr(ours, step, then_theirs)
    StateRevocationStore(ours).revoke("t", ttl_s=60 * day)
    ((exp,),) = theirs._conn.execute("SELECT exp FROM kv").fetchall()
    if getattr(ours, step) == real:  # else our revoke does not use that step
        assert exp - time.time() > 89 * day


def test_a_shorter_revoke_at_the_same_moment_never_wins_in_redis(server, monkeypatch):
    day = 86400
    ours, theirs = _boot(REDIS)[0], _boot(REDIS)[0]
    ours.revoke_ticket("a.b.c")
    real = redis.Redis.ttl

    def then_theirs(client, key):
        monkeypatch.setattr(redis.Redis, "ttl", real)
        out = real(client, key)
        theirs.revoke_ticket("a.b.c", ttl_s=90 * day)
        return out

    monkeypatch.setattr(redis.Redis, "ttl", then_theirs)
    ours.revoke_ticket("a.b.c", ttl_s=60 * day)
    client = fakeredis.FakeRedis(server=server, decode_responses=True)
    (key,) = client.keys("uidch:revoke:*")
    assert client.ttl(key) > 89 * day


@pytest.mark.parametrize("redis_url", [None, REDIS])
def test_stays_revoked_for_the_whole_life_of_the_ticket(server, monkeypatch, redis_url):
    """The list used to forget after push_ticket_max_age (300 s) whatever the ticket was."""
    ch, _ = _boot(redis_url)
    mem = issue_mesh_membership(ch, "desk", sub="u", scopes=["pos"], max_age=80_000)
    ch.revoke_ticket(mem.workplace_ticket)
    if redis_url:
        client = fakeredis.FakeRedis(server=server, decode_responses=True)
        (key,) = client.keys("uidch:revoke:*")
        assert client.ttl(key) > 30 * 86400
        return
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 79_000)
    with pytest.raises(WorkplaceTicketError, match="revoked"):
        workplace_from_membership(ch, mem, attach=False)


def _registry_without_config(cfg):
    reg = ActionRegistry(SECRET)
    mount_channel(app := FastAPI(), reg, config=cfg)
    return reg, app


def _registry_with_another_config(cfg):
    reg = ActionRegistry.from_config(ChannelConfig.development(SECRET, redis_url=cfg.redis_url))
    mount_channel(app := FastAPI(), reg, config=cfg)
    return reg, app


def _channel_without_config_first(cfg):
    ch = Channel(ActionRegistry(SECRET))
    mount_channel(app := FastAPI(), ch.registry, config=cfg)
    return ch.registry, app


@pytest.mark.parametrize("redis_url", [None, REDIS])
@pytest.mark.parametrize("start", [
    _registry_without_config, _registry_with_another_config, _channel_without_config_first,
])
def test_stays_revoked_as_long_as_the_mount_accepts_the_ticket(server, monkeypatch, start, redis_url):
    if redis_url:
        monkeypatch.setenv("REDIS_URL", redis_url)
    day = 86400
    cfg = ChannelConfig.development(
        SECRET, redis_url=redis_url, push_require_auth=True, push_ticket_max_age=90 * day
    )
    reg, app = start(cfg)
    revoked, valid = (push_security.sign_push_ticket(cfg, "t", sub=s) for s in "ab")
    reg.revocations.revoke(revoked)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 89 * day)

    def status(ticket):
        return asyncio.run(_push(app, "/ux-channel/push/t", ticket, leave_at_start=True))

    assert status(valid) == 200
    assert status(revoked) in (401, 403)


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


def test_idle_rtc_socket_closes_after_a_revoke_in_another_worker(server, monkeypatch, tmp_path):
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "state.sqlite"))
    ch, app = _boot()
    other_worker, _ = _boot()
    ticket = ch.webrtc.sign_ticket("lobby", sub="u")
    waits = []

    async def idle(inbox, *, idle_s):
        waits.append(idle_s)
        assert len(waits) == 1, "still open after the revoke"
        other_worker.revoke_ticket(ticket)

    monkeypatch.setattr("ux_channel.realtime.webrtc.await_rtc_inbox", idle)
    query = f"/rtc/ws?room=lobby&peer=peer_one&ticket={ticket}"
    with TestClient(app).websocket_connect(f"/ux-channel{query}") as ws:
        assert ws.receive_json()["type"] == "hello"
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 1008
    assert waits == [20.0]  # WORKPLACE_OPS.md promises "within 20 s"


def test_revoke_from_another_thread_ends_an_idle_push_stream(server, monkeypatch):
    ch, app = _boot()
    ticket = ch.sign_push("orders")

    def revoke():
        worker = threading.Thread(target=ch.revoke_ticket, args=(ticket,))
        worker.start()
        worker.join()

    # call_soon: revoke once the stream is parked
    _when_idle(monkeypatch, ch, lambda: asyncio.get_running_loop().call_soon(revoke))
    stream = _push(app, "/ux-channel/push/orders", ticket, leave_at_start=False)
    # Debug mode refuses loop calls from the wrong thread, so an unsafe wake-up is always
    # lost. That wedges the loop for good, hence the thread.
    ended = []
    host = threading.Thread(
        target=lambda: ended.append(asyncio.run(stream, debug=True)), daemon=True
    )
    host.start()
    host.join(10)  # less than 15 s: after its idle wait the stream looks at the list anyway
    assert ended == [200]


def test_ws_message_after_a_revoke_on_another_worker_is_not_run(server):
    worker_1, app = _boot(REDIS, require_cap=False)
    worker_2, _ = _boot(REDIS)
    ran = []

    @worker_1.on
    def pay():
        ran.append(1)
        return worker_1.done()

    ticket = worker_1.sign_push("orders")
    with TestClient(app).websocket_connect(f"/ux-channel/ws?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "intent", "action": "pay", "args": {}})
        assert ws.receive_json()["type"] == "result"
        assert ran == [1]
        worker_2.revoke_ticket(ticket)
        ws.send_json({"type": "intent", "action": "pay", "args": {}})
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 1008
    assert ran == [1]


@pytest.fixture
def mcp(server):
    ch, app = _boot(
        mount_agent_mcp=True, agent_token="tok", require_channel_header=False,
        agent_principal=Principal(id="bot", scopes=("pos",)), agent_rooms=("desk",),
    )
    client = TestClient(app)
    session = client.post(
        "/ux-channel/mcp/session",
        headers={"Authorization": "Bearer tok"},
        json={"room": "desk", "sub": "bot", "scopes": ["pos"]},
    ).json()
    return ch, app, client, session


def test_mcp_refuses_a_revoked_session_ticket_on_every_route(mcp):
    ch, app, client, session = mcp
    bearer = {"Authorization": f"Bearer {session['ticket']}"}
    assert client.get("/ux-channel/mcp/resources", headers=bearer).status_code == 200
    ch.revoke_ticket(session["ticket"])
    routes = [
        (m, path) for path, ms in app.openapi()["paths"].items() if "/mcp/" in path for m in ms
    ]
    assert len(routes) >= 8
    for method, path in routes:
        assert client.request(method, path, headers=bearer, json={}).status_code == 401, path


@pytest.mark.parametrize("by", ["ticket", "session_id"])
def test_mcp_session_revoke_ends_the_session(mcp, by):
    ch, _, client, session = mcp
    bearer = {"Authorization": f"Bearer {session['ticket']}"}
    assert client.get("/ux-channel/mcp/resources", headers=bearer).status_code == 200
    client.post(
        "/ux-channel/mcp/session/revoke",
        headers={"Authorization": "Bearer tok"},
        json={by: session[by]},
    ).raise_for_status()
    assert client.get("/ux-channel/mcp/resources", headers=bearer).status_code == 401
    assert ch.registry.revocations.is_revoked(session["ticket"])


def test_mcp_session_revoke_stores_only_tickets_this_channel_signed(mcp, monkeypatch):
    ch, _, client, session = mcp
    stored, real = [], ch.registry.revocations.store.revoke

    def revoke(token_id, **kw):
        stored.append(token_id)
        real(token_id, **kw)

    monkeypatch.setattr(ch.registry.revocations.store, "revoke", revoke)

    def post(ticket):
        return client.post(
            "/ux-channel/mcp/session/revoke",
            headers={"Authorization": f"Bearer {session['ticket']}"},
            json={"ticket": ticket},
        ).json()["revoked"]

    stranger = ChannelConfig.development(secret="another-secret-key-32chars-minimum!")
    for junk in ("x", "a.b.c", "é", sign_workplace_ticket(stranger, "desk")):
        assert post(junk) is False
    assert stored == [] and not ch.registry.mcp_sessions._revoked
    for ticket in (
        ch.sign_push("orders"),
        ch.webrtc.sign_ticket("lobby"),
        sign_workplace_ticket(ch.config, "desk", sub="u"),
    ):
        assert post(ticket) is True
        assert ch.registry.revocations.is_revoked(ticket)
    assert len(stored) == 3


@pytest.mark.parametrize("end", ["revoke", "expire"])
def test_open_mcp_subscribe_stream_ends_with_its_session(mcp, monkeypatch, end):
    ch, app, _, session = mcp
    idles = []

    def idle():
        idles.append(1)
        assert len(idles) == 1, f"still open after the {end}"
        if end == "revoke":
            ch.revoke_ticket(session["ticket"])
        else:
            monkeypatch.setattr("ux_channel.mcp.sessions.McpSession.alive", lambda self: False)
        loop = asyncio.get_running_loop()
        now = loop.time
        loop.call_soon(lambda: setattr(loop, "time", lambda: now() + 15))  # the idle wait is over

    _when_idle(monkeypatch, ch, idle)
    bearer = (b"authorization", f"Bearer {session['ticket']}".encode())
    stream = _push(
        app, "/ux-channel/mcp/resources/subscribe", "", leave_at_start=False, headers=[bearer]
    )
    assert asyncio.run(stream) == 200
    assert idles == [1]
