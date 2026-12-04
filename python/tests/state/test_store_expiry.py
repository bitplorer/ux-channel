"""Store expiry: per-visitor session values cannot pile up forever.

``expire(key, ttl_s)`` sets a deadline. Any write clears it (as Redis ``SET``
does). An expired key reads as missing, and a sweep deletes it, so visitors
who never return do not grow the store without bound.
"""

from __future__ import annotations

import sqlite3
import types

import pytest

from ux_channel import Channel, ChannelConfig, state
from ux_channel.host import stores
from ux_channel.host.stores import FileStateStore, MemoryStateStore

from helpers.channel import as_visitor


@pytest.fixture
def clock(monkeypatch):
    """One fake clock for both monotonic (memory) and wall time (file)."""
    now = [1_000_000.0]
    fake = types.SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])
    monkeypatch.setattr(stores, "time", fake)
    return now


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path):
    if request.param == "memory":
        yield MemoryStateStore()
    else:
        s = FileStateStore(tmp_path / "state.sqlite")
        yield s
        s.close()


def _stored(store) -> list[str]:
    """Keys physically held, expired or not."""
    if isinstance(store, MemoryStateStore):
        return list(store._data)
    return [r[0] for r in store._conn.execute("SELECT k FROM kv")]


def test_expired_key_reads_as_missing(store, clock):
    store.set("k", 1)
    store.expire("k", 10)
    clock[0] += 9
    assert store.get("k", "gone") == 1
    clock[0] += 2
    assert store.get("k", "gone") == "gone"
    assert "k" not in store.keys()
    assert store.change("k", lambda v: (v or 0) + 1, default=None) == 1


def test_a_write_clears_the_expiry(store, clock):
    store.set("k", 1)
    store.expire("k", 10)
    store.set("k", 2)
    clock[0] += 100
    assert store.get("k") == 2


def test_edit_over_an_expired_key_commits(store, clock):
    store.set("k", 5)
    store.expire("k", 1)
    clock[0] += 2
    with store.edit("k", default=0) as slot:
        assert slot.value == 0
        slot.value = 7
    assert store.get("k") == 7


def test_sweep_deletes_expired_keys(store, clock):
    store.set("keep", "app-wide")  # never given an expiry
    n = stores._SWEEP_EVERY * 2
    for i in range(n):
        store.set(f"v{i}", i)
        store.expire(f"v{i}", 1)
    clock[0] += 5
    # Later visitors' writes trigger the sweep (no read of the old keys needed).
    for i in range(n * 2):
        store.set(f"w{i}", i)
        store.expire(f"w{i}", 1)
    # Every expired v* key is gone from storage, not only hidden.
    assert not [k for k in _stored(store) if k.startswith("v")]
    assert store.get("keep") == "app-wide"


def test_file_store_opens_a_file_from_before_expiry(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY NOT NULL, v TEXT NOT NULL, ver INTEGER NOT NULL)")
    conn.execute("INSERT INTO kv VALUES ('k', '41', 1)")
    conn.commit()
    conn.close()
    s = FileStateStore(path)
    try:
        assert s.get("k") == 41
        s.expire("k", 60)
        assert s.get("k") == 41
    finally:
        s.close()


def _boot(**config):
    ch = Channel.boot(
        config=ChannelConfig.development(secret="s" * 40, allow_memory_stores=True, **config)
    )
    assert isinstance(ch.state, MemoryStateStore)
    return ch, state(ch)


def test_session_writes_expire_and_shared_writes_do_not():
    ch, st = _boot(session_ttl_s=60)
    with as_visitor("alice"):
        st.session("n", 0).add(1)
    st.shared("hits", 0).add(1)
    expiring = list(ch.state._exp)
    assert len(expiring) == 1 and "alice" in expiring[0], expiring
    assert not any("hits" in k for k in expiring)


def test_session_ttl_zero_keeps_values_forever():
    ch, st = _boot(session_ttl_s=0)
    with as_visitor("alice"):
        st.session("n", 0).add(1)
    assert ch.state._exp == {}
