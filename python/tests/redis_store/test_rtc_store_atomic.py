"""RedisRtcStore with two workers on one Redis; the second runs inside the first one's gap."""

from __future__ import annotations

import fakeredis
import pytest

from ux_channel.redis_extra import RedisRtcStore


def _in_gap(monkeypatch, store, commands, rival, *, before=False):
    """Run ``rival(n)`` once per command, at the first call by ``store``'s client or a pipeline of it."""
    fired = []

    def hook(target):
        for name in commands:
            real = getattr(target, name)

            def call(*args, _name=name, _real=real, **kw):
                first = _name not in fired
                if first and before:
                    fired.append(_name)
                    rival(len(fired))
                out = _real(*args, **kw)
                if first and not before:
                    fired.append(_name)
                    rival(len(fired))
                return out

            monkeypatch.setattr(target, name, call)
        return target

    pipeline = store.r.pipeline
    hook(store.r)
    monkeypatch.setattr(store.r, "pipeline", lambda *a, **kw: hook(pipeline(*a, **kw)))
    return fired


@pytest.fixture
def workers():
    server = fakeredis.FakeServer()

    def make(**kw):
        return RedisRtcStore(fakeredis.FakeRedis(server=server, decode_responses=True), **kw)

    return make


def test_a_poller_never_skips_a_signal(monkeypatch, workers):
    one, two = workers(), workers()
    seen = []

    def rival(_n):
        two.signal("room", from_peer="c", to_peer="b", kind="ice-done", payload=None)
        seen.extend(two.poll("room", "b")["signals"])

    assert _in_gap(monkeypatch, one, ["rpush"], rival, before=True) == []
    one.signal("room", from_peer="a", to_peer="b", kind="ice-done", payload=None)
    assert [s["from"] for s in seen] == ["c"]
    later = two.poll("room", "b", since=seen[-1]["id"])["signals"]
    assert [s["from"] for s in later] == ["a"]


def test_a_poll_keeps_the_conn_id_of_a_reconnect(monkeypatch, workers):
    one, two = workers(), workers()
    two.poll("room", "p", conn_id="old")
    fired = _in_gap(
        monkeypatch, one, ["hget", "hgetall"],
        lambda n: two.poll("room", "p", conn_id=f"new{n}"),
    )
    one.poll("room", "p")
    assert two.leave("room", "p", conn_id=f"new{len(fired)}") == {"ok": True}


def test_cleaning_up_keeps_a_peer_that_just_came_back(monkeypatch, workers):
    one, two = workers(), workers()
    now = [1000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    two.poll("room", "p")
    now[0] += two.peer_ttl_s + 1
    _in_gap(monkeypatch, one, ["hgetall"], lambda _n: two.poll("room", "p"))
    assert [p["id"] for p in one.poll("room", "q")["peers"]] == ["p", "q"]


def test_an_expired_peer_leaves_and_frees_its_place(monkeypatch, workers):
    store = workers(max_peers=1)
    now = [1000.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    store.poll("room", "p")
    with pytest.raises(OverflowError):
        store.poll("room", "q")
    now[0] += store.peer_ttl_s + 1
    assert [p["id"] for p in store.poll("room", "q")["peers"]] == ["q"]


def test_max_peers_holds_across_workers_without_eval(monkeypatch, workers):
    one, two = workers(max_peers=2), workers(max_peers=2)

    def no_eval(*_a, **_kw):
        raise RuntimeError("EVAL is not allowed here")

    for store in (one, two):
        monkeypatch.setattr(store.r, "eval", no_eval)
    _in_gap(monkeypatch, one, ["hgetall", "hlen"], lambda n: two.poll("room", f"rival{n}"))
    one.poll("room", "a")
    assert two.r.hlen(two._pk("room")) == 2