"""A WebSocket rate limiter that raises refuses the socket; it never allows.

The client gets close code 1013 and a generic reason, never the limiter's
own error text (which can hold a Redis URL with its password).
"""

from __future__ import annotations

import time

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.host.context import Principal
from ux_channel.host.factory import create_channel
from ux_channel.host.registry import ActionRegistry
from ux_channel.protocol.capability import CapError
from ux_channel.transport.ws_limits import WsRateLimiter, ws_limiter_from_config

SECRET = "dev-secret-key-32chars-minimum!!!!"
LEAK = "redis://:hunter2@cache:6379/0"


class _LimiterDown(ConnectionError):
    pass


class _BrokenLimiter:
    def __init__(self, *, connect: bool, message: bool) -> None:
        self.connect, self.message = connect, message

    def allow_connect(self, key):
        if self.connect:
            raise _LimiterDown(f"Error connecting to {LEAK}")
        return True, "ok"

    def allow_message(self, key):
        if self.message:
            raise _LimiterDown(f"Error connecting to {LEAK}")
        return True, "ok"


@pytest.fixture
def make_client():
    def make(registry=None, limiter=None):
        cfg = ChannelConfig.development(
            secret=SECRET, enforce_same_origin=False, rate_limit_per_minute=0
        )
        app = FastAPI()
        registry = registry or ActionRegistry.from_config(cfg)
        registry.ws_limiter = limiter
        mount_channel(app, registry, config=cfg)
        return TestClient(app)

    return make


def test_connect_limiter_error_closes_1013_without_detail(make_client):
    client = make_client(limiter=_BrokenLimiter(connect=True, message=False))
    with pytest.raises(WebSocketDisconnect) as info:
        with client.websocket_connect("/ux-channel/ws") as ws:
            ws.receive_json()
    assert info.value.code == 1013
    assert "hunter2" not in (info.value.reason or "")


def test_message_limiter_error_closes_1013_without_detail(make_client):
    client = make_client(limiter=_BrokenLimiter(connect=False, message=True))
    with client.websocket_connect("/ux-channel/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect) as info:
            while True:
                ws.receive_json()
    assert info.value.code == 1013
    assert "hunter2" not in (info.value.reason or "")


def test_dispatch_error_text_never_reaches_the_client(make_client):
    class _Raising(ActionRegistry):
        async def async_dispatch(self, intent):
            raise _LimiterDown(f"Error connecting to {LEAK}")

    cfg = ChannelConfig.development(
        secret=SECRET, enforce_same_origin=False, rate_limit_per_minute=0
    )
    client = make_client(_Raising.from_config(cfg))
    with client.websocket_connect("/ux-channel/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "intent", "action": "x.y", "args": {}})
        msg = ws.receive_json()
    assert msg["type"] == "error"
    assert "hunter2" not in str(msg)


@pytest.mark.parametrize("error", [_LimiterDown, ValueError, OverflowError])
def test_rtc_store_error_text_never_reaches_the_client(monkeypatch, error):
    from ux_channel.realtime.webrtc import get_rtc_store

    cfg = ChannelConfig.development(
        secret=SECRET, enforce_same_origin=False, require_channel_header=False,
        allow_memory_stores=True, webrtc_enabled=True, rate_limit_per_minute=0,
    )
    app = FastAPI()
    registry = ActionRegistry.from_config(cfg)
    mount_channel(app, registry, config=cfg)
    client = TestClient(app)
    store = get_rtc_store(registry)

    def down(*a, **kw):
        raise error(f"Error connecting to {LEAK}")

    with client.websocket_connect("/ux-channel/rtc/ws?room=r&peer=p1") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"op": "signal", "to": "p2", "kind": "nope", "payload": {}})
        assert "kind must be one of" in ws.receive_json()["error"]  # input errors still explain
        monkeypatch.setattr(store, "poll", down)
        monkeypatch.setattr(store, "signal", down)
        ws.send_json({"op": "poll"})
        polled = ws.receive_json()
        ws.send_json({"op": "signal", "to": "p2", "kind": "offer", "payload": {}})
        signalled = ws.receive_json()
    assert polled == {"type": "error", "error": "store unavailable"}
    assert signalled == {"type": "error", "error": "store unavailable"}
    http = TestClient(app, raise_server_exceptions=False)  # what a client of the real server sees
    for answer in (
        http.get("/ux-channel/rtc?room=r&peer=p1"),
        http.post("/ux-channel/rtc", json={"op": "signal", "room": "r", "from": "p1", "to": "p2", "kind": "ice-done"}),
    ):
        assert answer.status_code == 500 and "hunter2" not in answer.text


@pytest.mark.parametrize("error", [KeyError, RuntimeError])
def test_a_failed_sfu_token_is_logged(monkeypatch, caplog, error):
    from ux_channel.realtime import sfu

    def broken(config):
        raise error(LEAK)

    monkeypatch.setattr(sfu, "get_sfu", broken)
    cfg = ChannelConfig.development(
        secret=SECRET, enforce_same_origin=False, allow_memory_stores=True, sfu_provider="livekit",
        sfu_url="wss://sfu.test", sfu_api_key="k", sfu_api_secret="s",
    )
    status, body = sfu.handle_sfu_token(cfg, {"room": "r"})
    assert (status, body["error"]) == (500, "sfu token mint failed")
    assert "hunter2" in caplog.text


@pytest.mark.parametrize("error", [PermissionError, ValueError])
def test_mcp_session_store_error_text_never_reaches_the_client(monkeypatch, error):
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development(
        secret=SECRET, allow_memory_stores=True, mount_agent_mcp=True, agent_token="tok",
        agent_principal=Principal(id="bot"),
    ))

    def down(**kw):
        raise error(LEAK)

    monkeypatch.setattr(ch.registry.mcp_sessions, "create", down)
    client = TestClient(app, raise_server_exceptions=False)
    answer = client.post("/ux-channel/mcp/session", headers={"Authorization": "Bearer tok"}, json={})
    assert answer.status_code == 500 and "hunter2" not in answer.text


def test_an_unexpected_error_of_the_cap_check_is_logged(monkeypatch, caplog):
    from ux_channel.cek.host_adapter import CekHostCapService

    caps = CekHostCapService(SECRET)
    cap = caps.mint("cart.add", {})
    with pytest.raises(CapError, match="^action mismatch$"):  # a refusal still explains
        caps.verify(cap, "cart.del", {})
    with pytest.raises(CapError, match="^malformed cap$"):
        caps.verify(cap + "\u00e9", "cart.add", {})
    assert not caplog.records  # what a stranger sends is no error of ours

    def down(*a, **kw):
        raise OSError(LEAK)

    monkeypatch.setattr(type(caps.host.caps), "verify", down)
    with pytest.raises(CapError, match="^capability could not be checked$"):
        caps.verify(cap, "cart.add", {})
    assert "hunter2" in caplog.text


def test_a_room_store_that_cannot_be_built_refuses_the_socket(monkeypatch):
    from ux_channel.realtime import webrtc

    def broken(config, *, redis_url):
        raise ValueError("REDIS_URL is not usable")  # a setting, not for the peer to read

    cfg = ChannelConfig.development(
        secret=SECRET, enforce_same_origin=False, require_channel_header=False,
        allow_memory_stores=True, webrtc_enabled=True, rate_limit_per_minute=0,
    )
    app = FastAPI()
    mount_channel(app, ActionRegistry.from_config(cfg), config=cfg)
    monkeypatch.setattr(webrtc, "rtc_store_from_config", broken)
    sent = []

    async def recorded(scope, receive, send):
        async def record(message):
            sent.append(message["type"])
            await send(message)

        await app(scope, receive, record)

    with pytest.raises(ValueError, match="REDIS_URL"):  # the server logs it
        with TestClient(recorded).websocket_connect("/ux-channel/rtc/ws?room=r&peer=p1"):
            pass
    assert sent == []  # not even accepted


def test_rtc_room_full_still_tells_the_peer():
    cfg = ChannelConfig.development(
        secret=SECRET, enforce_same_origin=False, require_channel_header=False,
        allow_memory_stores=True, webrtc_enabled=True, rate_limit_per_minute=0,
        webrtc_max_peers=1,
    )
    app = FastAPI()
    mount_channel(app, ActionRegistry.from_config(cfg), config=cfg)
    client = TestClient(app)
    with client.websocket_connect("/ux-channel/rtc/ws?room=r&peer=p1") as ws1:
        assert ws1.receive_json()["type"] == "hello"
        with client.websocket_connect("/ux-channel/rtc/ws?room=r&peer=p2") as ws2:
            msg = ws2.receive_json()
            with pytest.raises(WebSocketDisconnect) as info:
                ws2.receive_json()
    assert msg == {"type": "error", "error": "room full (max 1 peers)"}
    assert info.value.code == 1000


def _boot(**limits):
    app = FastAPI()
    cfg = ChannelConfig.development(secret=SECRET, enforce_same_origin=False, **limits)
    Channel.boot(app, config=cfg)
    return TestClient(app)


def test_a_later_boot_keeps_this_channels_connect_limit():
    strict = _boot(ws_connect_per_minute=1)
    _boot()
    with strict.websocket_connect("/ux-channel/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
    with pytest.raises(WebSocketDisconnect) as info:
        with strict.websocket_connect("/ux-channel/ws") as ws:
            ws.receive_json()
    assert info.value.reason == "ws connect rate limit"


def _create_then_mount(app, cfg):
    registry, _ = create_channel(config=cfg, app=None)
    mount_channel(app, registry)


STARTS = {
    "boot": lambda app, cfg: Channel.boot(app, config=cfg),
    "create_channel": lambda app, cfg: create_channel(config=cfg, app=app),
    "create_channel, mounted later": _create_then_mount,
    "from_config": lambda app, cfg: mount_channel(
        app, ActionRegistry.from_config(cfg), config=cfg
    ),
    "from_config, config only on the registry": lambda app, cfg: mount_channel(
        app, ActionRegistry.from_config(cfg)
    ),
    "config only on the mount": lambda app, cfg: mount_channel(
        app, ActionRegistry(SECRET), config=cfg
    ),
}


def _refused_connect(client):
    """How many sockets connect before one is refused."""
    for n in range(9):
        try:
            with client.websocket_connect(
                "/ux-channel/ws", headers={"origin": "http://testserver"}
            ) as ws:
                ws.receive_json()
        except WebSocketDisconnect as exc:
            assert "rate limit" in exc.reason
            return n


@pytest.mark.parametrize("start", STARTS.values(), ids=STARTS)
def test_every_way_to_mount_uses_the_limits_of_the_config(start):
    app = FastAPI()
    start(app, ChannelConfig.development(
        secret=SECRET, ws_connect_per_minute=2, ws_messages_per_minute=1,
        webrtc_rate_per_minute=1, webrtc_rate_burst=1,
    ))
    client = TestClient(app)
    with client.websocket_connect("/ux-channel/ws", headers={"origin": "http://testserver"}) as ws:
        ws.receive_json()
        answers = []
        for _ in range(2):
            ws.send_json({"type": "ping"})
            answers.append(ws.receive_json())
    assert [a["type"] for a in answers] == ["pong", "error"]
    assert answers[1]["code"] == "rate"
    assert _refused_connect(client) == 1
    assert [client.get("/ux-channel/rtc/ice").status_code for _ in range(2)] == [200, 429]


@pytest.mark.parametrize("trusted_proxy, other", [(True, "pong"), (False, "ws connect rate limit")])
def test_visitors_behind_a_proxy_count_apart_only_when_it_is_trusted(trusted_proxy, other):
    app = FastAPI()
    cfg = ChannelConfig.development(
        secret=SECRET, enforce_same_origin=False, ws_connect_per_minute=2, ws_messages_per_minute=1
    )
    Channel.boot(app, config=cfg, trusted_proxy=trusted_proxy)
    client = TestClient(app)

    def visit(address):
        try:
            with client.websocket_connect("/ux-channel/ws", headers={"x-forwarded-for": address}) as ws:
                ws.receive_json()
                ws.send_json({"type": "ping"})
                return ws.receive_json()["type"]
        except WebSocketDisconnect as exc:
            return exc.reason

    seen = [visit("192.0.2.1") for _ in range(3)]
    assert seen == ["pong", "error", "ws connect rate limit"]
    assert visit("192.0.2.2") == other  # without a trusted proxy the header may be forged


def test_without_a_config_the_default_limits_hold():
    bare = ActionRegistry(SECRET)
    mount_channel(FastAPI(), bare)
    created, _ = create_channel(SECRET, app=FastAPI())
    for limiter in (bare.ws_limiter, created.ws_limiter):
        assert (limiter.max_connect, limiter.max_messages) == (60, 600)


def test_a_bare_mount_shares_the_limits_through_the_redis_of_the_config(monkeypatch):
    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: redis)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)  # stay inside one window
    cfg = ChannelConfig.development(
        secret=SECRET, ws_connect_per_minute=1, redis_url="redis://cache:6379/0",
        webrtc_rate_per_minute=1, webrtc_rate_burst=1,
    )
    counts, room_requests = [], []
    for _worker in "ab":
        app = FastAPI()
        mount_channel(app, ActionRegistry.from_config(cfg), config=cfg)
        client = TestClient(app)
        counts.append(_refused_connect(client))
        room_requests += [client.get("/ux-channel/rtc/ice").status_code for _ in range(2)]
    assert counts == [1, 0]
    assert room_requests == [200, 429, 429, 429]


def test_idle_addresses_are_forgotten(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "time", lambda: now[0])
    lim = WsRateLimiter()
    for i in range(100):
        assert lim.allow_connect(f"old{i}")[0] and lim.allow_message(f"old{i}")[0]
    now[0] += 3600
    for i in range(50):
        assert lim.allow_connect(f"new{i}")[0] and lim.allow_message(f"new{i}")[0]
    for table in (lim._connect, lim._msgs):
        keys = getattr(table, "_buckets", table)
        assert len(keys) == 50 and not any(k.startswith("old") for k in keys)


def test_another_channels_dead_redis_limiter_does_not_refuse_this_socket(make_client, monkeypatch):
    """#67: a boot against an unreachable Redis broke every later /ws in the process."""
    client = make_client()
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    _boot()
    with client.websocket_connect("/ux-channel/ws") as ws:
        assert ws.receive_json()["type"] == "hello"


def test_redis_limiter_that_cannot_be_built_raises(monkeypatch):
    def broken_client(url):
        raise ImportError("redis package required")

    monkeypatch.setattr("ux_channel.redis_extra._client", broken_client)
    with pytest.raises(ImportError):
        WsRateLimiter(redis_url="redis://cache:6379/0")


def test_channels_sharing_a_redis_count_apart_and_workers_count_together(monkeypatch):
    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr("ux_channel.redis_extra._client", lambda url: redis)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)  # stay inside one window

    def limiter(path):
        cfg = ChannelConfig.development(secret=SECRET, path=path, ws_connect_per_minute=1)
        return ws_limiter_from_config(cfg, redis_url="redis://cache:6379/0")

    busy, worker_1, worker_2 = limiter("/b"), limiter("/a"), limiter("/a")
    assert busy.allow_connect("ip")[0]
    assert worker_1.allow_connect("ip")[0]
    assert not worker_2.allow_connect("ip")[0]
