"""``revocations.add_kind``: the tickets of an add-on end like those of the Channel."""

from __future__ import annotations

import logging
import math
import queue
import threading
import time

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from itsdangerous import BadSignature, URLSafeTimedSerializer
from redis.exceptions import ConnectionError as RedisDown
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi import add_socket
from ux_channel.devtools.ticket_revoke import PUSH_TICKET_SALT, TicketRevocationList

SECRET, OLD = "dev-secret-key-32chars-minimum!!!!", "an-older-secret-key-32chars-min!!"
DAY = 86400
SEAT = "test-seat-v1"


@pytest.fixture
def server(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "ux_channel.redis_extra._client",
        lambda url: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    return server


def boot(*, secret=SECRET, max_age=300, **config):
    ch = Channel.boot(app := FastAPI(), config=ChannelConfig.development(secret=secret, **config))
    return ch, ch.registry.revocations.add_kind(SEAT, max_age=max_age), app


@pytest.fixture(params=["redis", "file"])
def workers(request, server, monkeypatch, tmp_path):
    """Two workers on one shared store."""
    if request.param == "file":
        monkeypatch.setenv("UXCOMPOSE_STATE_STORE", str(tmp_path / "state.sqlite"))
    url = "redis://cache:6379/0" if request.param == "redis" else None
    return boot(redis_url=url), boot(redis_url=url)


def why(kind, ticket):
    with pytest.raises(PermissionError) as info:
        kind.read(ticket)
    return str(info.value)


def test_read_gives_what_was_signed(server):
    _, seats, _ = boot()
    one, two = (seats.read(seats.sign("ann", room="lobby", jti="mine")) for _ in range(2))
    assert (one["sub"], one["room"]) == ("ann", "lobby")
    assert len({one["jti"], two["jti"], "mine"}) == 3


def test_a_revoke_ends_it_on_every_worker(workers):
    (here, seats, _), (_, there, _) = workers
    one, hers, his, nobodys = (there.sign(sub) for sub in ("ann", "ann", "eve", ""))
    here.revoke_ticket(one)
    assert [why(k, one) for k in (seats, there)] == ["ticket revoked"] * 2
    assert there.read(hers)
    here.revoke_subject("ann")
    for kind in (seats, there):
        assert why(kind, hers) == "ticket revoked"
        assert kind.read(his) and kind.read(nobodys)


def test_only_a_ticket_of_this_kind_gets_in(server):
    ch, seats, _ = boot()
    other = ch.registry.revocations.add_kind("test-door-v1", max_age=300)
    elsewhere = boot(secret=OLD)[1]
    good = seats.sign("ann")
    strangers = [
        other.sign("ann"), ch.sign_push("orders", sub="ann"), ch.webrtc.sign_ticket("lobby", sub="ann"),
        elsewhere.sign("ann"), good + "x", "a.b.c", "", "\ud800", None, 7, {"sub": "ann"},
    ]
    assert {why(seats, ticket) for ticket in strangers} == {"invalid ticket"}
    assert why(other, good) == "invalid ticket"


def test_a_ticket_of_the_secret_before_can_be_read_and_revoked(server):
    old = boot(secret=OLD)[1].sign("ann")
    ch, seats, _ = boot(previous_secrets=(OLD,), cek="off")
    assert seats.read(old)["sub"] == "ann"
    ch.revoke_subject("ann")
    assert why(seats, old) == "ticket revoked"


def test_a_revoke_lasts_as_long_as_the_ticket(server, monkeypatch):
    ch, seats, _ = boot(max_age=90 * DAY)
    one, hers, valid = seats.sign("eve"), seats.sign("ann"), seats.sign("bob")
    ch.revoke_ticket(one)
    ch.revoke_subject("ann")
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 89 * DAY)
    assert [why(seats, one), why(seats, hers)] == ["ticket revoked"] * 2
    assert seats.read(valid)
    monkeypatch.setattr(time, "time", lambda: now + 91 * DAY)
    assert why(seats, valid) == "ticket expired"


def test_a_store_that_is_down_lets_nobody_in(server):
    _, seats, _ = boot(redis_url="redis://cache:6379/0")
    ticket = seats.sign("ann")
    server.connected = False
    with pytest.raises(RedisDown):
        seats.read(ticket)


@pytest.mark.parametrize("name", ["", SEAT])
def test_two_kinds_never_share_a_name(server, name):
    with pytest.raises(ValueError, match="name of its own"):
        boot()[0].registry.revocations.add_kind(name, max_age=300)


@pytest.mark.parametrize("salt", [PUSH_TICKET_SALT, "ux-channel-cap", "ux-channel-mcp-confirm-v1"])
def test_no_name_signs_what_the_channel_signs(server, salt):
    ch, _, _ = boot()
    kind = ch.registry.revocations.add_kind(salt, max_age=300)
    channels = URLSafeTimedSerializer(SECRET, salt=salt)
    assert why(kind, channels.dumps({"sub": "ann"})) == "invalid ticket"
    with pytest.raises(BadSignature):
        channels.loads(kind.sign("ann"))


@pytest.mark.parametrize("max_age", [0, -1, math.inf, math.nan])
def test_a_ticket_has_an_end(max_age):
    with pytest.raises(ValueError, match="max_age"):
        TicketRevocationList().add_kind(SEAT, max_age=max_age)


def test_without_a_config_nothing_is_signed_and_nothing_read(server):
    seats = TicketRevocationList().add_kind(SEAT, max_age=300)
    with pytest.raises(RuntimeError, match="mount it first"):
        seats.sign("ann")
    assert why(seats, boot()[1].sign("ann")) == "invalid ticket"


@pytest.mark.parametrize("sub", [None, 7])
def test_whose_a_ticket_is_is_a_text(server, sub):
    with pytest.raises(TypeError, match="sub must be a text"):
        boot()[1].sign(sub)


def test_revoke_subject_closes_an_open_socket_of_the_add_on(server):
    ch, seats, app = boot()

    async def seat(request):
        seats.read(ticket := request.query_params.get("ticket", ""))
        return ticket

    async def room(socket, address):
        async for message in socket:
            await socket.send(message)

    add_socket(app, ch.registry, "/seat", room, per_minute=60, access=seat)
    with TestClient(app) as http:
        url = f"{ch.path}/seat?ticket="
        with pytest.raises(WebSocketDisconnect) as refused, http.websocket_connect(url + "no"):
            pass
        assert (refused.value.code, refused.value.reason) == (1008, "invalid ticket")
        with http.websocket_connect(url + seats.sign("ann")) as ws:
            ws.send_json({"n": 1})
            assert ws.receive_json() == {"n": 1}
            ch.revoke_subject("ann")
            ws.send_json({"n": 2})  # an answer, not a wait, if the socket is still open
            with pytest.raises(WebSocketDisconnect) as ended:
                ws.receive_json()
        assert (ended.value.code, ended.value.reason) == (1008, "ticket revoked")


DOOR = "test-door-v1"


def told_of(ch, name=DOOR):
    """A kind whose add-on hears of each revoke, and what it heard."""
    heard = queue.Queue()
    return ch.registry.revocations.add_kind(name, max_age=300, on_revoke=heard.put), heard


def test_an_add_on_hears_of_a_revoke(server):
    ch, seats, _ = boot()
    doors, heard = told_of(ch)
    ticket = doors.sign("ann", room="lobby")
    ch.revoke_ticket(seats.sign("ann"))  # of another kind
    ch.revoke_ticket("a.b.c")
    ch.revoke_ticket(ticket)
    assert heard.get(timeout=10) == doors_claims(ch, ticket)
    ch.revoke_subject("ann")
    assert heard.get(timeout=10) == {"sub": "ann"}
    assert heard.empty()


def doors_claims(ch, ticket):
    return URLSafeTimedSerializer(SECRET, salt=f"ux-channel-kind:{DOOR}").loads(ticket)


def test_an_add_on_hears_of_a_ticket_that_is_too_old_to_enter(server, monkeypatch):
    ch, _, _ = boot()
    doors, heard = told_of(ch)
    ticket, now = doors.sign("ann", room="lobby"), time.time()
    monkeypatch.setattr(time, "time", lambda: now + 3600)
    assert why(doors, ticket) == "ticket expired"
    ch.revoke_ticket(ticket)
    assert heard.get(timeout=10)["room"] == "lobby"


def test_the_ticket_is_refused_before_the_add_on_hears(server):
    ch, _, _ = boot()
    seen = queue.Queue()
    doors = ch.registry.revocations.add_kind(DOOR, max_age=300, on_revoke=lambda claims: seen.put(why(doors, ticket)))
    ticket = doors.sign("ann")
    ch.revoke_subject("ann")
    assert seen.get(timeout=10) == "ticket revoked"


def test_only_the_worker_that_revokes_tells_its_add_on(workers):
    (here, _, _), (there, _, _) = workers
    (_, heard_here), (_, heard_there) = told_of(here), told_of(there)
    here.revoke_subject("ann")
    assert heard_here.get(timeout=10) == {"sub": "ann"}
    there.revoke_subject("eve")
    assert heard_there.get(timeout=10) == {"sub": "eve"}  # so nothing of ann came before
    assert heard_here.empty()


def test_a_slow_or_broken_add_on_holds_up_neither_the_revoke_nor_another(server):
    ch, seats, _ = boot()
    go_on, late = threading.Event(), []

    def slow(claims):
        go_on.wait(5)
        late.append(claims)

    try:
        ch.registry.revocations.add_kind("slow", max_age=300, on_revoke=slow)
        ch.registry.revocations.add_kind("broken", max_age=300, on_revoke=lambda claims: 1 / 0)
        _, heard = told_of(ch)
        ticket = seats.sign("ann")
        for _ in range(9):  # more than one add-on has threads
            ch.revoke_subject("ann")
        assert why(seats, ticket) == "ticket revoked"
        assert [heard.get(timeout=4) for _ in range(9)] == [{"sub": "ann"}] * 9
        assert not late
    finally:
        go_on.set()


async def _nobody_awaits(claims): ...


def _leaves(claims):
    raise SystemExit


@pytest.mark.parametrize("wrong", [lambda claims: 1 / 0, _leaves, lambda claims: _nobody_awaits(claims)],
                         ids=["raises", "exits", "async"])
@pytest.mark.filterwarnings("ignore:coroutine:RuntimeWarning")
def test_what_goes_wrong_in_an_add_on_is_logged(server, wrong):
    ch, _, _ = boot()
    logged, handler = queue.Queue(), logging.Handler()
    handler.emit = logged.put
    log = logging.getLogger("ux_channel.ticket_revoke")
    log.addHandler(handler)
    try:
        ch.registry.revocations.add_kind("wrong", max_age=300, on_revoke=wrong)
        ch.revoke_subject("ann")
        assert "'wrong'" in logged.get(timeout=10).getMessage()
    finally:
        log.removeHandler(handler)


def test_an_add_on_hears_also_when_the_store_is_down(server):
    ch, _, _ = boot(redis_url="redis://cache:6379/0")
    _, heard = told_of(ch)
    server.connected = False
    with pytest.raises(RedisDown):
        ch.revoke_subject("ann")
    assert heard.get(timeout=10) == {"sub": "ann"}


@pytest.mark.parametrize("wrong", [_nobody_awaits, "a text"])
def test_what_hears_is_a_plain_function(wrong):
    with pytest.raises(TypeError, match="plain function"):
        TicketRevocationList().add_kind(DOOR, max_age=300, on_revoke=wrong)
