"""``ch.revoke_subject``: a sign-out ends every ticket of one subject, also those nobody kept."""

from __future__ import annotations

import asyncio
import logging
import time

import fakeredis
import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisDown
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.devtools.ticket_revoke import (
    MemoryRevocationStore,
    RedisRevocationStore,
    StateRevocationStore,
    TicketRevocationList,
)
from ux_channel.host.stores import FileStateStore
from ux_channel.realtime.webrtc import MemoryRtcStore, verify_rtc_ticket
from ux_channel.realtime.webrtc_http import gate_whip, whip_publisher
from ux_channel.security.push_security import authorize_push_subscribe
from ux_channel.workplace import WorkplaceTicketError, sign_workplace_ticket, workplace

SECRET = "dev-secret-key-32chars-minimum!!!!"
ANN, EVE = "ann@example.com", "eve@example.com"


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


@pytest.fixture
def clock(monkeypatch):
    """Seconds to add to the time; whole at the start, because a ticket has no fractions."""
    start, ahead = float(int(time.time())), [0.0]
    monkeypatch.setattr(time, "time", lambda: start + ahead[0])
    return ahead


def _boot(redis_url=None, **extra):
    cfg = ChannelConfig.development(
        secret=SECRET, redis_url=redis_url, enforce_same_origin=False, allow_memory_stores=True,
        push_require_auth=True, webrtc_enabled=True, webrtc_require_ticket=True,
        mount_agent_mcp=True, agent_token="tok", require_channel_header=False,
        agent_principal=Principal(id="bot", scopes=("pos",)), **extra,
    )
    app = FastAPI()
    return Channel.boot(app, config=cfg), app


@pytest.fixture(params=["redis", "file"])
def workers(request, server, monkeypatch, tmp_path):
    """Two workers on one shared store."""
    if request.param == "file":
        monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "state.sqlite"))
    url = "redis://cache:6379/0" if request.param == "redis" else None
    return _boot(url), _boot(url)


def _push_ok(ch, ticket):
    return authorize_push_subscribe(ch.config, "orders", ticket=ticket, revocations=ch.registry.revocations)[0]


def _room_ok(ch, ticket):
    return verify_rtc_ticket(ch.config, ticket, "lobby", revocations=ch.registry.revocations)[0]


def _workplace_ok(ch, ticket):
    try:
        workplace(ch, ticket_token=ticket)
        return True
    except WorkplaceTicketError:
        return False


KINDS = {
    "push": (lambda ch, sub: ch.sign_push("orders", sub=sub), _push_ok),
    "room": (lambda ch, sub: ch.webrtc.sign_ticket("lobby", sub=sub or ""), _room_ok),
    "workplace": (
        lambda ch, sub: sign_workplace_ticket(ch.config, "desk", sub=sub or "", scopes=["pos"]),
        _workplace_ok,
    ),
}


@pytest.mark.parametrize("kind", KINDS)
def test_every_ticket_of_the_subject_is_refused_on_every_worker(workers, kind):
    sign, admitted = KINDS[kind]
    (here, _), (there, _) = workers
    hers, also_hers, his, nobodys = (sign(there, sub) for sub in (ANN, ANN, EVE, None))
    here.revoke_subject(ANN)
    for ch in (here, there):
        assert [admitted(ch, t) for t in (hers, also_hers, his, nobodys)] == [False, False, True, True]


@pytest.mark.parametrize("for_good", [False, True])
def test_a_later_ticket_works_again_unless_it_was_for_good(workers, clock, for_good):
    (here, _), (there, _) = workers
    here.revoke_subject(ANN, for_good=for_good)
    clock[0] = 5  # another worker's clock may be ahead by this much
    assert not _push_ok(there, there.sign_push("orders", sub=ANN))
    clock[0] = 6
    assert _push_ok(there, there.sign_push("orders", sub=ANN)) is not for_good
    clock[0] = 29 * 86400
    assert _push_ok(there, there.sign_push("orders", sub=ANN)) is not for_good


@pytest.fixture(params=["memory", "file", "redis"])
def stores(request, server, tmp_path):
    """The store as two workers have it."""
    if request.param == "memory":
        return [MemoryRevocationStore()] * 2
    if request.param == "redis":
        return [RedisRevocationStore("redis://cache") for _ in range(2)]
    return [StateRevocationStore(FileStateStore(str(tmp_path / "s.sqlite"))) for _ in range(2)]


def test_a_mark_is_never_lowered(stores):
    ours, theirs = stores
    ours.revoke("ann", before=200, ttl_s=60)
    theirs.revoke("ann", before=100, ttl_s=60)
    assert ours.marks("ann", "eve") == [200, None]
    ours.revoke("ann", ttl_s=60)  # for good
    (for_good,) = theirs.marks("ann")
    theirs.revoke("ann", before=300, ttl_s=60)
    assert ours.marks("ann") == [for_good] and for_good > time.time() + 86400 * 365


def test_a_newer_mark_of_the_same_moment_wins_in_redis(server, monkeypatch):
    ours, theirs = (RedisRevocationStore("redis://cache") for _ in range(2))
    ours.revoke("ann", before=100)
    real = redis.Redis.ttl

    def then_theirs(client, key):
        monkeypatch.setattr(redis.Redis, "ttl", real)
        left = real(client, key)
        theirs.revoke("ann", before=300)
        return left

    monkeypatch.setattr(redis.Redis, "ttl", then_theirs)
    ours.revoke("ann", before=200)
    assert ours.marks("ann") == [300]


def test_a_newer_mark_of_the_same_moment_wins_in_a_file(tmp_path):
    path = str(tmp_path / "state.sqlite")
    state, theirs = FileStateStore(path), StateRevocationStore(FileStateStore(path))
    real = state.change

    def after_theirs(*args, **kw):
        theirs.revoke("ann", before=300)
        return real(*args, **kw)

    ours = StateRevocationStore(state)
    state.change = after_theirs
    ours.revoke("ann", before=200)
    assert ours.marks("ann") == [300]


@pytest.mark.parametrize("name", ["ws", "rtc"])
def test_open_sockets_of_the_subject_close_at_once(server, name):
    ch, app = _boot()

    def url(sub):
        if name == "ws":
            return f"/ux-channel/ws?ticket={ch.sign_push('orders', sub=sub)}"
        return f"/ux-channel/rtc/ws?room=lobby&peer=p&ticket={ch.webrtc.sign_ticket('lobby', sub=sub)}"

    client = TestClient(app)
    with client.websocket_connect(url(ANN)) as hers, client.websocket_connect(url(EVE)) as his:
        assert hers.receive_json()["type"] == his.receive_json()["type"] == "hello"
        ch.revoke_subject(ANN)
        with pytest.raises(WebSocketDisconnect) as info:
            while True:  # what was sent before the revoke
                hers.receive_json()
        assert info.value.code == 1008
        his.send_json({"type": "ping"} if name == "ws" else {"op": "ping"})
        assert his.receive_json()


def test_a_socket_on_another_worker_runs_no_more_actions(workers):
    (here, app), (there, _) = workers
    ran = []

    @here.on
    def pay():
        ran.append(1)
        return here.done()

    ticket = here.sign_push("orders", sub=ANN)
    with TestClient(app).websocket_connect(f"/ux-channel/ws?ticket={ticket}") as ws:
        assert ws.receive_json()["type"] == "hello"
        there.revoke_subject(ANN)
        ws.send_json({"type": "intent", "action": "pay", "args": {}})
        with pytest.raises(WebSocketDisconnect) as info:
            ws.receive_json()
    assert info.value.code == 1008 and ran == []


def test_an_open_push_stream_ends_at_once(server, monkeypatch):
    ch, app = _boot()
    ticket = ch.sign_push("orders", sub=ANN)
    bus = ch.registry.push_bus
    join = bus.subscribe

    def subscribe(topic, queue):
        get = queue.get

        def idle():
            asyncio.get_running_loop().call_soon(ch.revoke_subject, ANN)
            return get()

        queue.get = idle
        return join(topic, queue)

    monkeypatch.setattr(bus, "subscribe", subscribe)
    status = []

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        status.append(message.get("status"))

    scope = {
        "type": "http", "method": "GET", "path": "/ux-channel/push/orders", "headers": [],
        "raw_path": b"/ux-channel/push/orders", "query_string": f"ticket={ticket}".encode(),
        "root_path": "", "scheme": "http", "http_version": "1.1", "asgi": {"version": "3.0"},
        "server": ("testserver", 80), "client": ("testclient", 1),
    }
    # Less than the 15 s after which an idle stream looks at the list anyway.
    asyncio.run(asyncio.wait_for(app(scope, receive, send), 10))
    assert status[0] == 200


def _session(app):
    return TestClient(app).post(
        "/ux-channel/mcp/session", headers={"Authorization": "Bearer tok"}, json={}
    ).json()["ticket"]


def _tools(app, ticket):
    bearer = {"Authorization": f"Bearer {ticket}"}
    return TestClient(app).get("/ux-channel/mcp/tools", headers=bearer).status_code


def test_mcp_sessions_of_the_subject_end_and_a_later_one_works(server, clock):
    url = "redis://cache:6379/0"
    (here, _), (_, app) = _boot(url), _boot(url)
    session = _session(app)
    here.revoke_subject(ANN)
    assert _tools(app, session) == 200
    here.revoke_subject("bot")
    assert _tools(app, session) == 401
    clock[0] = 6
    assert _tools(app, _session(app)) == 200


def test_an_mcp_ticket_that_names_no_subject_is_refused(server):
    ch, app = _boot()
    old = ch.registry.mcp_sessions.create(agent_id="bot", sub="bot", room="", scopes=["pos"])
    assert _tools(app, old.ticket) == 401


def test_the_publisher_slot_of_the_subject_is_free_again(workers):
    (here, _), (there, _) = workers
    lists = here.registry.revocations, there.registry.revocations
    store = MemoryRtcStore()
    ticket = here.webrtc.sign_ticket("lobby", sub=ANN, publish=True)
    err, peer, ticket_id = gate_whip(
        here.config, room="lobby", slot="pub", ticket=ticket, revocations=lists[0],
        origin=None, host=None,
    )
    assert err is None and ANN not in ticket_id
    assert store.claim_publisher("lobby", peer, ticket_id)
    assert whip_publisher(store, "lobby", lists[0]) == peer
    there.revoke_subject(ANN)
    assert whip_publisher(store, "lobby", lists[0]) is None


@pytest.mark.parametrize("sub", ["", None, 7])
def test_no_subject_is_an_error_and_revokes_nobody(server, sub):
    ch, _ = _boot()
    ticket = ch.sign_push("orders")
    with pytest.raises(ValueError, match="sub must be"):
        ch.revoke_subject(sub, for_good=True)
    assert _push_ok(ch, ticket)


def test_without_a_config_it_says_that_it_cannot(server):
    with pytest.raises(RuntimeError, match="mount it first"):
        TicketRevocationList().revoke_subject(ANN)


def test_a_store_error_closes_what_is_open_here_and_is_raised(server):
    ch, _ = _boot("redis://cache:6379/0")
    closed = []
    ticket = ch.sign_push("orders", sub=ANN)
    ch.registry.revocations.on_revoke(ticket, lambda: closed.append(1))
    server.connected = False
    with pytest.raises(RedisDown):
        ch.revoke_subject(ANN)
    assert closed == [1]


def test_an_open_stream_does_not_pay_for_the_signature_again(server, monkeypatch):
    ch, _ = _boot()
    ticket = ch.sign_push("orders", sub=ANN)
    assert not ch.registry.revocations.is_revoked(ticket)
    monkeypatch.setattr("ux_channel.devtools.ticket_revoke._signer", None)
    assert not ch.registry.revocations.is_revoked(ticket)
    ch.revoke_subject(ANN)
    assert ch.registry.revocations.is_revoked(ticket)


def test_a_closed_connection_leaves_nothing_behind(server):
    ch, _ = _boot()
    revocations, called = ch.registry.revocations, []
    ticket, hook = ch.sign_push("orders", sub=ANN), lambda: called.append(1)
    revocations.on_revoke(ticket, hook)
    revocations.cancel_on_revoke(ticket, hook)
    assert revocations._hooks == {}
    ch.revoke_subject(ANN)
    assert called == []


def test_the_subject_is_in_no_key_and_no_log_line(server, caplog):
    caplog.set_level(logging.DEBUG)
    ch, _ = _boot("redis://cache:6379/0")
    ticket = ch.sign_push("orders", sub=ANN)

    def broken():
        raise OSError("closed already")

    ch.registry.revocations.on_revoke(ticket, broken)
    ch.revoke_subject(ANN)
    assert not _push_ok(ch, ticket)
    assert "hook failed" in caplog.text and ANN not in caplog.text
    keys = fakeredis.FakeRedis(server=server, decode_responses=True).keys("*")
    assert any(":revoke:" in key for key in keys) and not any(ANN in key for key in keys)


def test_a_ticket_that_nobody_signed_is_not_kept_in_memory():
    ch, app = _boot()
    revocations = ch.registry.revocations
    good = ch.sign_push("orders", sub=ANN)
    for junk in ("x" * 5000, good + "x", "a.b.c"):
        assert not revocations.is_revoked(junk)
        TestClient(app).post(f"{ch.path}/rtc", json={"room": "lobby", "ticket": junk})
    assert revocations._signed_ref.cache_info().currsize == 0
    refs = {revocations.ref(t) for t in (good, good + "!" * 5000, good + "=", good + "\n" * 4)}
    assert len(refs) == revocations._signed_ref.cache_info().currsize == 1
    revocations._signed_ref(good)  # the short spelling is the one that was kept
    assert revocations._signed_ref.cache_info().currsize == 1


def test_a_subject_signed_as_the_number_zero_can_be_revoked():
    ch, _ = _boot()
    ticket = ch.sign_push("orders", sub=0)
    ch.revoke_subject("0")
    assert not _push_ok(ch, ticket)
