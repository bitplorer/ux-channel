"""``redis_prefix`` keeps two apps on one Redis apart (#222)."""

from __future__ import annotations

import asyncio
import queue
from urllib.parse import urlparse

import fakeredis
import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig, Intent, Principal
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
        return fakeredis.FakeRedis(server=server, db=int(urlparse(url).path[1:]), decode_responses=True)

    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr("ux_channel.redis_extra._client", client)
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)
    # Each app is a process of its own; within one, only the first Channel pushes over Redis (#235).
    monkeypatch.setattr("ux_channel.transport.push._live_buses", list)
    return client


def _app(url, **config):
    return Channel.boot(FastAPI(), config=ChannelConfig.production(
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


def _used(heard, client):
    names = [m["channel"] for m in iter(heard.get_message, None)]
    return {n.strip("{").split("}")[0] for n in [*names, *client.keys("*")] if not n.startswith("__key")}


@pytest.mark.parametrize("prefix", ["uidch", "shop"])
def test_every_key_and_every_message_starts_with_the_prefix(redis_at, prefix):
    client = redis_at(url := "redis://cache/0")
    heard = client.pubsub()
    heard.psubscribe("*")
    assert heard.get_message(timeout=5)["type"] == "psubscribe"
    _use_everything(_app(url, redis_prefix=prefix), url)
    used = _used(heard, client)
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
