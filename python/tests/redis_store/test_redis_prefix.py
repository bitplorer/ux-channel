"""``redis_prefix`` keeps two apps on one Redis apart (#222); with one prefix two Channels are one app (#235)."""

from __future__ import annotations

import asyncio
import queue
from urllib.parse import urlparse

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Intent, Principal
from ux_channel.devtools import doctor
from ux_channel.devtools.intent_log import attach_intent_log
from ux_channel.realtime.webrtc import get_rtc_store
from ux_channel.transport.intent_sync import attach_intent_sync
from ux_channel.transport.outbox import attach_outbox

SECRET = "dev-secret-key-32chars-minimum!!!!"
KINDS = {
    "state", "nonce", "idem", "revoke", "rl", "rtcrl", "wsrl", "rtc", "outbox", "mcp", "ilog", "intent", "push",
}


@pytest.fixture
def redis_at(monkeypatch):
    """A client for a URL; all of them talk to one server."""
    server = fakeredis.FakeServer()

    def client(url):
        return fakeredis.FakeRedis(server=server, db=int(urlparse(url).path[1:] or 0), decode_responses=True)

    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr("ux_channel.redis_extra._client", client)
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)
    return client


def _app(url, app=None, **config):
    return Channel.boot(app or FastAPI(), config=ChannelConfig.production(
        SECRET, redis_url=url, mount_agent_mcp=True, agent_token="t" * 32,
        agent_principal=Principal(id="agent"), require_cap=False, **config,
    ))


def _use_everything(ch, url):
    reg = ch.registry
    reg.register("act", lambda: None)
    log = attach_intent_log(ch, redis_url=url)
    attach_intent_sync(ch, redis_url=url)
    assert reg.dispatch(Intent(action="act", idempotency_key="k")).ok
    assert len(log)
    assert reg.nonce_store.use_once("j")
    reg.revocations.revoke("t", ttl_s=60)
    assert reg.action_limiter.allow("x") and reg.rtc_limiter.allow("x")
    assert reg.ws_limiter.allow_connect("x")[0]
    reg.mcp_sessions.create(agent_id="agent", room="r", sub="agent", scopes=[])
    ch.state.set("cart", 1)
    attach_outbox(ch).enqueue("act", room="r")
    rtc = get_rtc_store(reg)
    rtc.poll("r", "ann")
    rtc.signal("r", from_peer="ann", to_peer="bob", kind="offer", payload={"type": "offer", "sdp": "v=0"})
    reg.push_bus.publish("news", {"ok": True, "ops": []})
    reg.push_bus.close()
    rtc.close()


def _used(heard):
    """Every channel used and every key written, also one that has expired since."""
    names = [m["channel"].removeprefix("__keyspace@0__:") for m in iter(heard.get_message, None)]
    return {n.strip("{").split("}")[0] for n in names if not n.startswith("__key")}


@pytest.mark.parametrize("prefix", ["uidch", "shop"])
def test_every_key_and_every_message_starts_with_the_prefix(redis_at, prefix):
    client = redis_at(url := "redis://cache/0")
    heard = client.pubsub()
    heard.psubscribe("*")
    assert heard.get_message(timeout=5)["type"] == "psubscribe"
    _use_everything(_app(url, redis_prefix=prefix), url)
    used = _used(heard)
    assert {name.split(":")[0] for name in used} == {prefix}
    assert {name.split(":")[1] for name in used} == KINDS


def test_two_apps_with_their_own_prefix_do_not_meet(redis_at):
    url = "redis://cache/0"
    ours, theirs = _app(url), _app(url, redis_prefix="shop")
    ours.state.set("cart", 1)
    get_rtc_store(ours.registry).poll("r", "ann")
    attach_outbox(ours).enqueue("act", room="r")
    assert theirs.state.get("cart") is None
    assert [p["id"] for p in get_rtc_store(theirs.registry).poll("r", "bob")["peers"]] == ["bob"]
    assert attach_outbox(theirs).pending_count() == 0
    for ch in ours, theirs:
        get_rtc_store(ch.registry).close()


# Redis sends pub/sub messages across database numbers, so the prefix alone keeps these apart.
def _on_two_databases():
    ours = _app("redis://cache/0")
    return ours, _app("redis://cache/0", redis_prefix="shop"), _app("redis://cache/1", redis_prefix="shop")


def test_a_push_stays_in_its_app(redis_at):
    ours, worker, reader = (ch.registry.push_bus for ch in _on_two_databases())

    async def main():
        inbox = asyncio.Queue()
        await reader.subscribe("news", inbox)
        await asyncio.to_thread(ours.publish, "news", {"ok": True, "ops": [], "meta": {"from": "ours"}})
        await asyncio.to_thread(worker.publish, "news", {"ok": True, "ops": [], "meta": {"from": "shop"}})
        assert (await asyncio.wait_for(inbox.get(), 15))["meta"]["from"] == "shop"
        reader.unsubscribe("news", inbox)

    asyncio.run(main())
    for bus in ours, worker, reader:
        bus.close()


def test_closing_one_channel_leaves_the_bus_of_the_other(redis_at):
    url, app = "redis://cache/0", FastAPI()
    gone, stays, reader = _app(url, app), _app(url), _app(url)
    with TestClient(app):
        gone.push_bus.publish("news", {"ok": True, "ops": []})
        assert gone.push_bus.backend._publisher is not None
    assert gone.push_bus.backend._publisher is None

    async def main():
        inbox = asyncio.Queue()
        await reader.push_bus.subscribe("news", inbox)
        await asyncio.to_thread(stays.push_bus.publish, "news", {"ok": True, "ops": []})
        assert (await asyncio.wait_for(inbox.get(), 15))["ok"]
        reader.push_bus.unsubscribe("news", inbox)

    asyncio.run(main())
    for ch in stays, reader:
        ch.push_bus.close()


def _start_warnings(caplog, url, **config):
    """What the start of a second Channel on ``url`` logs about the first, which has the defaults."""
    doctor._started.clear()  # Channels of other tests that are not collected yet
    first = Channel.boot(config=ChannelConfig.development(SECRET, redis_url="redis://:pw@one-server/0"))
    caplog.clear()
    second = Channel.boot(config=ChannelConfig.development(SECRET, redis_url=url, **config))
    doctor.check_start(second.registry)  # the start of another app with this registry says it only once
    assert first.push_bus is not second.push_bus
    return [r.getMessage() for r in caplog.records if "another Channel" in r.getMessage()]


@pytest.mark.parametrize("url, shared", [
    ("redis://one-server:6379", "state, rooms, pushes"),
    ("redis://one-server/1", "pushes and live WebRTC signals,"),
])
def test_the_start_says_what_two_channels_share(redis_at, caplog, url, shared):
    (said,) = _start_warnings(caplog, url)
    assert "redis_prefix 'uidch'" in said and f"they share {shared}" in said
    assert "They differ" not in said


def test_this_machine_is_one_server_under_each_of_its_names(redis_at, caplog):
    doctor._started.clear()
    for host in "localhost", "127.0.0.1", "[::1]":
        ch = Channel.boot(config=ChannelConfig.development(SECRET, redis_url=f"redis://{host}/0"))
        doctor._started.intersection_update([ch.registry])
    assert caplog.text.count("another Channel in this process") == 2


def test_the_start_names_the_push_rules_that_differ(redis_at, caplog):
    (said,) = _start_warnings(
        caplog, "redis://one-server/0", push_public_prefixes=("board.",), push_token="hunter2pw", push_open=True,
    )
    assert "They differ in push_open, push_public_prefixes, push_token: the most open rule decides" in said
    assert "hunter2pw" not in said and "board." not in said


@pytest.mark.parametrize("url, prefix", [("redis://one-server/0", "shop"), ("redis://other-server/0", None)])
def test_the_start_is_silent_when_nothing_is_shared(redis_at, caplog, url, prefix):
    assert _start_warnings(caplog, url, redis_prefix=prefix) == []


def test_a_live_webrtc_signal_stays_in_its_app(redis_at):
    ours, worker, reader = (get_rtc_store(ch.registry) for ch in _on_two_databases())
    inbox = queue.Queue()
    reader.subscribe("r", "bob", inbox)

    def signal(store, sender):
        store.signal("r", from_peer=sender, to_peer="bob", kind="ice-done", payload=None)

    for _ in range(150):  # until the listener of the reader is there
        signal(worker, "early")
        try:
            inbox.get(timeout=0.1)
            break
        except queue.Empty:
            pass
    signal(ours, "ours")
    signal(worker, "last")
    heard = [inbox.get(timeout=15)["from"]]
    while heard[-1] != "last":
        heard.append(inbox.get(timeout=15)["from"])
    assert "ours" not in heard
    for store in ours, worker, reader:
        store.close()


def test_the_config_wins_over_the_environment(redis_at, monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_REDIS_PREFIX", "shop")
    assert _app("redis://cache/0", redis_prefix="blog").registry.redis_prefix == "blog"
    monkeypatch.setenv("UX_CHANNEL_SECRET", SECRET)
    monkeypatch.setenv("UX_CHANNEL_ENV", "development")
    assert ChannelConfig.from_env().redis_prefix == "shop"


@pytest.mark.parametrize("prefix", ["", "a:b", "a*", "{a}", "a b", "a\n"])
def test_a_prefix_that_would_mix_keys_is_refused(redis_at, monkeypatch, prefix):
    with pytest.raises(ValueError, match="^redis_prefix must be"):
        _app("redis://cache/0", redis_prefix=prefix)
    monkeypatch.setenv("UX_CHANNEL_REDIS_PREFIX", "a:b")
    with pytest.raises(ValueError, match="^redis_prefix must be"):
        _app("redis://cache/0")


def test_the_doctor_names_the_prefix(redis_at):
    checks = _app("redis://cache/0", redis_prefix="shop").doctor()["checks"]
    (row,) = [r for r in checks if r["name"] == "redis_or_opt_in"]
    assert row["ok"] and "starts with shop:" in row["detail"] and "second app" in row["detail"]
