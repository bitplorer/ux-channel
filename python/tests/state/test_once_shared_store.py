"""Once-Caps are single-use across workers that share a state store (ADR 0006)."""
from __future__ import annotations

import fakeredis

from ux_channel import Channel
from ux_channel.host.config import ChannelConfig
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.protocol.types import Intent
from ux_channel.redis_extra import RedisStateStore

SECRET = "dev-secret-key-32chars-minimum!!!!"


def _worker(state):
    """One "worker": its own Channel and Host, the given store. Default cek=require."""
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET), state=state)

    @ch.on
    def pay():
        return ch.done()

    return ch


def _pay(ch, cap):
    return ch.registry.dispatch(Intent(action="pay", args={}, cap=cap))


def test_once_cap_refused_on_second_worker_sharing_file_store(tmp_path):
    path = tmp_path / "shared.sqlite"
    a_store, b_store = FileStateStore(path), FileStateStore(path)
    try:
        a, b = _worker(a_store), _worker(b_store)
        cap = a.registry.mint("pay", {}, once=True)
        assert _pay(a, cap).ok
        replay = _pay(b, cap)
        assert replay.ok is False
        assert replay.error.code == "unauthorized"
        assert _pay(a, cap).ok is False
    finally:
        a_store.close()
        b_store.close()


def test_once_cap_refused_after_restart_on_file_store(tmp_path):
    path = tmp_path / "shared.sqlite"
    first = FileStateStore(path)
    cap = _worker(first).registry.mint("pay", {}, once=True)
    try:
        assert _pay(_worker(first), cap).ok
    finally:
        first.close()
    again = FileStateStore(path)  # the process restarted
    try:
        assert _pay(_worker(again), cap).ok is False
    finally:
        again.close()


def test_once_cap_refused_on_second_worker_sharing_redis():
    server = fakeredis.FakeServer()
    a = _worker(RedisStateStore(fakeredis.FakeRedis(server=server)))
    b = _worker(RedisStateStore(fakeredis.FakeRedis(server=server)))
    cap = a.registry.mint("pay", {}, once=True)
    assert _pay(b, cap).ok
    assert _pay(a, cap).ok is False


def test_once_record_expires_with_cap_lifetime(tmp_path):
    store = FileStateStore(tmp_path / "s.sqlite")
    try:
        ch = _worker(store)
        cap = ch.registry.mint("pay", {}, once=True)
        assert _pay(ch, cap).ok
        jti = ch.registry._caps.host.caps.decode(cap)["jti"]
        exp = store._conn.execute(
            "SELECT exp FROM kv WHERE k = ?", (f"cek.once.{jti}",)
        ).fetchone()[0]
        assert exp is not None  # the record does not live forever
    finally:
        store.close()


def test_memory_store_keeps_memory_once(monkeypatch):
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    ch = _worker(MemoryStateStore())
    assert ch.registry._caps.host.once_label() == "memory"
    cap = ch.registry.mint("pay", {}, once=True)
    assert _pay(ch, cap).ok
    assert _pay(ch, cap).ok is False


def test_store_down_refuses_once_cap(tmp_path):
    store = FileStateStore(tmp_path / "s.sqlite")
    ch = _worker(store)
    cap = ch.registry.mint("pay", {}, once=True)
    store.close()  # every store call now raises
    r = _pay(ch, cap)
    assert r.ok is False


def test_file_set_if_absent_is_insert_if_absent(tmp_path):
    s = FileStateStore(tmp_path / "s.sqlite")
    try:
        assert s.set_if_absent("k", 1, ttl_s=60) is True
        assert s.set_if_absent("k", 2, ttl_s=60) is False
        assert s.get("k") == 1
        s.expire("k", -1)  # expired reads as missing, so it can be claimed again
        assert s.set_if_absent("k", 3, ttl_s=60) is True
    finally:
        s.close()


def test_redis_set_if_absent_sets_ttl():
    r = fakeredis.FakeRedis()
    s = RedisStateStore(r)
    assert s.set_if_absent("k", 1, ttl_s=60) is True
    assert s.set_if_absent("k", 2, ttl_s=60) is False
    assert 0 < r.ttl("uidch:state:k") <= 60
