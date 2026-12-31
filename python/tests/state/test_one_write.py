"""A value and its expiry are one write: a store that stops after it leaves no half (#278)."""

from __future__ import annotations

import contextlib
import time

import fakeredis
import pytest

from helpers.channel import as_visitor
from ux_channel import Channel, ChannelConfig, state
from ux_channel.devtools.ticket_revoke import StateRevocationStore
from ux_channel.host.registry import ActionRegistry
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.mcp.sessions import RedisMcpSessionStore
from ux_channel.redis_extra import RedisStateStore


class Stopped(Exception):
    pass


@pytest.fixture(params=["memory", "file", "redis"])
def store(request, tmp_path):
    if request.param == "redis":
        yield RedisStateStore(fakeredis.FakeRedis())
    elif request.param == "file":
        file = FileStateStore(tmp_path / "s.db")
        yield file
        file.close()
    else:
        yield MemoryStateStore()


def _left(store, key):
    """Seconds until ``key`` ends, None if it never does."""
    if isinstance(store, RedisStateStore):
        ttl = store.r.ttl(store._k(key))
        return None if ttl == -1 else ttl
    if isinstance(store, MemoryStateStore):
        return store._exp[key] - time.monotonic() if key in store._exp else None
    ((exp,),) = store._conn.execute("SELECT exp FROM kv WHERE k = ?", (key,)).fetchall()
    return None if exp is None else exp - time.time()


@contextlib.contextmanager
def _stops_after_one_write(store):
    """As when the process ends there: the first write is done, the next one never is."""
    writes = []

    def once(real):
        def write(*args, **kw):
            if writes:
                raise Stopped
            writes.append(real.__name__)
            return real(*args, **kw)

        return write

    names = [n for n in ("set", "change", "set_if_absent", "expire") if hasattr(store, n)]
    for name in names:
        setattr(store, name, once(getattr(store, name)))
    try:
        with contextlib.suppress(Stopped):
            yield
    finally:
        for name in names:
            delattr(store, name)


def test_a_second_revoke_keeps_an_end_and_never_a_shorter_one(store):
    key = StateRevocationStore.PREFIX + "t"
    # What an earlier process left behind without an end gets one too.
    store.set(key, [0, time.time() + 60])
    for ttl_s in (600, 60):
        with _stops_after_one_write(store):
            StateRevocationStore(store).revoke("t", ttl_s=ttl_s)
        left = _left(store, key)
        assert left is not None and 590 < left <= 600


@pytest.mark.parametrize("write", ["set", "add"])
def test_a_visitor_value_is_never_kept_without_an_end(store, write):
    config = ChannelConfig.development(secret="s" * 40, allow_memory_stores=True, session_ttl_s=600)
    ch = Channel(config=config, state=store)
    cell = state(ch).session("n", 0)
    with as_visitor("alice"):
        with _stops_after_one_write(store):
            getattr(cell, write)(5)
        assert cell() == 5
    left = _left(store, "ui.@alice/n")
    assert left is not None and 590 < left <= 600


def test_a_channel_without_a_config_keeps_visitor_values():
    ch = Channel.from_registry(ActionRegistry(secret="s" * 40))
    assert ch.config is None
    with as_visitor("alice"):
        assert state(ch).session("n", 0).add(5) == 5
    assert _left(ch.state, "ui.@alice/n") is None


def test_a_write_whose_end_is_wrong_writes_nothing(store):
    store.set("k", 1, ttl_s=60)
    for write in (
        lambda: store.set("k", 2, ttl_s="soon"),
        lambda: store.change("k", lambda n: n + 1, ttl_s=lambda n: "soon"),
    ):
        with pytest.raises(ValueError):
            write()
        assert store.get("k") == 1 and 50 < _left(store, "k") <= 60


def test_a_revoked_mcp_session_list_always_ends(monkeypatch):
    redis = fakeredis.FakeRedis(decode_responses=True)

    def lost(*_args, **_kw):
        raise Stopped

    monkeypatch.setattr(redis, "expire", lost)
    sessions = RedisMcpSessionStore(redis)
    with contextlib.suppress(Stopped):
        sessions.revoke("not-a-session")
    assert redis.sismember(sessions.revoked_key, "not-a-session")
    assert 0 < redis.ttl(sessions.revoked_key) <= 86400
