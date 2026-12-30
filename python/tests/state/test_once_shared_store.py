"""Once-Caps are single-use across workers that share a state store (ADR 0006)."""
from __future__ import annotations

import logging
import time
from multiprocessing import get_context

import fakeredis
import pytest

from ux_channel import Channel
from ux_channel.cek.runtime_host import StateStoreOnceBackend
from ux_channel.devtools.ticket_revoke import StateRevocationStore
from ux_channel.host.config import ChannelConfig
from ux_channel.host.nonce import StateNonceStore
from ux_channel.host.stores import _SWEEP_EVERY, FileStateStore, MemoryStateStore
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


@pytest.mark.parametrize(
    "write",
    [
        lambda store: StateStoreOnceBackend(store, ttl_s=60).commit("id"),
        lambda store: StateRevocationStore(store).revoke("id"),
        lambda store: StateNonceStore(store).use_once("id"),
    ],
    ids=["once", "revoked", "nonce"],
)
def test_a_security_record_is_under_sec(tmp_path, write):
    store = FileStateStore(tmp_path / "s.sqlite")
    try:
        write(store)
        assert [key.split("/")[0] for key in store.keys()] == ["sec"]
    finally:
        store.close()


def test_only_a_security_record_waits_for_the_disk(tmp_path):
    store = FileStateStore(tmp_path / "s.sqlite")

    def level_after(write):
        write()
        return store._conn.execute("PRAGMA synchronous").fetchone()[0]

    def edit():
        with store.edit("n") as slot:
            slot.value = 1

    normal, full = 1, 2
    app = [
        lambda: store.set("n", 1),
        lambda: store.change("n", lambda n: n + 1),
        lambda: store.set_if_absent("other", 1, ttl_s=60),
        edit,
    ]
    security = [
        lambda: StateStoreOnceBackend(store, ttl_s=60).commit("id"),
        lambda: StateRevocationStore(store).revoke("id"),
        lambda: StateNonceStore(store).use_once("id"),
    ]
    try:
        for record in security:
            assert level_after(record) == full
            for write in app:
                assert level_after(write) == normal
    finally:
        store.close()


def _record_exp(store, ch, cap):
    jti = ch.registry._caps.host.caps.decode(cap)["jti"]
    row = store._conn.execute(
        "SELECT exp FROM kv WHERE k = ?", (f"sec/once/{jti}",)
    ).fetchone()
    return row[0]


def test_once_record_outlives_the_cap(tmp_path):
    store = FileStateStore(tmp_path / "s.sqlite")
    try:
        ch = _worker(store)
        cap = ch.registry.mint("pay", {}, once=True)
        not_after = ch.registry._caps.host.caps.decode(cap)["not_after"]
        assert _pay(ch, cap).ok
        # The Cap's own expiry plus the skew margin, and never forever.
        assert _record_exp(store, ch, cap) >= not_after + 60
        assert _record_exp(store, ch, cap) <= not_after + 3600
    finally:
        store.close()


def test_once_cap_with_long_not_after_keeps_its_record(tmp_path):
    store = FileStateStore(tmp_path / "s.sqlite")
    try:
        ch = _worker(store)
        not_after = time.time() + 10 * 86400  # longer than max_cap_age
        cap = ch.registry._caps.host.mint("pay", once=True, not_after=not_after)
        assert _pay(ch, cap).ok
        assert _record_exp(store, ch, cap) >= not_after
    finally:
        store.close()


def test_backend_commit_refuses_a_second_commit(tmp_path):
    from cek_host import OnceUsed

    from ux_channel.cek.runtime_host import StateStoreOnceBackend

    store = FileStateStore(tmp_path / "s.sqlite")
    try:
        once = StateStoreOnceBackend(store, ttl_s=3600)
        once.commit("j1")  # a racer that passed ensure_available too
        with pytest.raises(OnceUsed):
            once.commit("j1")
        exp = store._conn.execute(
            "SELECT exp FROM kv WHERE k = ?", ("sec/once/j1",)
        ).fetchone()[0]
        assert exp >= time.time() + 3600  # cek_host's commit(jti): ttl_s + skew
    finally:
        store.close()


def _race(path: str, n: int, out) -> None:
    """Spawn target: claim keys k0..k{n-1}; report which this process won."""
    store = FileStateStore(path)
    try:
        out.put([i for i in range(n) if store.set_if_absent(f"k{i}", 1, ttl_s=60)])
    finally:
        store.close()


def test_two_processes_exactly_one_wins_each_key(tmp_path):
    path = str(tmp_path / "race.sqlite")
    FileStateStore(path).close()  # create the file before the race
    ctx = get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=_race, args=(path, 200, out)) for _ in range(2)]
    for p in procs:
        p.start()
    wins = [out.get(timeout=120) for _ in procs]
    for p in procs:
        p.join(timeout=120)
    assert sorted(wins[0] + wins[1]) == list(range(200))  # each key won exactly once


def test_set_if_absent_sweeps_expired_rows(tmp_path):
    s = FileStateStore(tmp_path / "s.sqlite")
    try:
        for i in range(300):  # once records already past their expiry
            assert s.set_if_absent(f"old{i}", 1, ttl_s=-1)
        for i in range(300):  # no other expiring write
            assert s.set_if_absent(f"new{i}", 1, ttl_s=60)
        expired = s._conn.execute(
            "SELECT COUNT(*) FROM kv WHERE exp IS NOT NULL AND exp <= ?", (time.time(),)
        ).fetchone()[0]
        assert expired < _SWEEP_EVERY
    finally:
        s.close()


def test_once_key_cannot_collide_with_shared_state(tmp_path):
    store = FileStateStore(tmp_path / "s.sqlite")
    try:
        ch = _worker(store)
        cap = ch.registry.mint("pay", {}, once=True)
        assert _pay(ch, cap).ok
        jti = ch.registry._caps.host.caps.decode(cap)["jti"]
        assert store.get(f"sec/once/{jti}") is not None
        assert all(not k.startswith("cek.once.") for k in store.keys())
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
        s.set("k", 1, ttl_s=-1)  # expired reads as missing, so it can be claimed again
        assert s.set_if_absent("k", 3, ttl_s=60) is True
    finally:
        s.close()


def test_redis_set_if_absent_sets_ttl():
    r = fakeredis.FakeRedis()
    s = RedisStateStore(r)
    assert s.set_if_absent("k", 1, ttl_s=60) is True
    assert s.set_if_absent("k", 2, ttl_s=60) is False
    assert 0 < r.ttl("uidch:state:k") <= 60


class _CustomSharedStore:
    """A custom shared store without set_if_absent (delegates the rest)."""

    def __init__(self):
        self._inner = MemoryStateStore()

    def __getattr__(self, name):
        if name == "set_if_absent":
            raise AttributeError(name)
        return getattr(self._inner, name)


def test_production_warns_when_custom_store_cannot_record_once(caplog, monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    cfg = ChannelConfig.production(SECRET, allow_memory_stores=True)
    with caplog.at_level(logging.WARNING, logger="ux_channel.boot"):
        ch = Channel.boot(config=cfg, state=_CustomSharedStore())
    assert ch.registry._caps.host.once_label() == "memory"
    assert any("set_if_absent" in r.getMessage() for r in caplog.records)
