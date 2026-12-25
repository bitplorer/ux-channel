"""RedisStateStore read-modify-write is atomic: a rival write is never overwritten.

The rival is forced in right after the store reads the key, so every case hits
the same interleaving on every run.
"""

from __future__ import annotations

import asyncio

import fakeredis
import pytest
import redis

from ux_channel.host.stores import StateConflict
from ux_channel.redis_extra import RedisStateStore

KEY = "k"
RAW = "uidch:state:k"


@pytest.fixture
def server():
    return fakeredis.FakeServer()


@pytest.fixture
def store(server):
    return RedisStateStore(fakeredis.FakeRedis(server=server, decode_responses=True))


@pytest.fixture
def rival(server, monkeypatch):
    """``rival(*values)``: write the next value right after each read of the key."""
    other = fakeredis.FakeRedis(server=server, decode_responses=True)
    real_get = redis.Redis.get

    def arm(*values):
        left = list(values)

        def get(self, name):
            raw = real_get(self, name)
            if left:
                other.set(RAW, left.pop(0))
            return raw

        monkeypatch.setattr(redis.Redis, "get", get)

    return arm


@pytest.mark.parametrize(
    "write, start, rival_value, want",
    [
        (lambda s: s.change(KEY, lambda n: n + 1), 0, "10", 11),
        (lambda s: s.update(KEY, lambda n: n + 1), 0, "10", 11),
        (lambda s: s.incr(KEY), 0, "10", 11),
        (lambda s: s.merge(KEY, {"b": 2}), {}, '{"a":1}', {"a": 1, "b": 2}),
        (lambda s: s.patch(KEY, {"b": 2}), {}, '{"a":1}', {"a": 1, "b": 2}),
    ],
    ids=["change", "update", "incr", "merge", "patch"],
)
def test_rival_write_is_kept(store, rival, write, start, rival_value, want):
    store.set(KEY, start)
    rival(rival_value)
    assert write(store) == want
    assert store.get(KEY) == want


def test_rival_create_is_kept(store, rival):
    rival("10")
    assert store.incr(KEY) == 11


def test_change_gives_up_with_an_error(store, rival):
    store.set(KEY, 0)
    rival(*(str(n) for n in range(1, 1000)))
    calls = []
    with pytest.raises(StateConflict):
        store.change(KEY, lambda n: calls.append(n) or -1)
    # Every try started from the value it read, and none of them was written.
    assert calls == list(range(len(calls)))
    assert store.get(KEY) == len(calls)


def _edit(store, before_commit):
    with store.edit(KEY, default=0) as slot:
        slot.value += 1
        before_commit()


def _async_edit(store, before_commit):
    async def run():
        async with store.edit(KEY, default=0) as slot:
            slot.value += 1
            before_commit()

    asyncio.run(run())


@pytest.mark.parametrize("edit", [_edit, _async_edit], ids=["with", "async with"])
def test_edit_refuses_a_rival_write_during_commit(store, rival, edit):
    store.set(KEY, 0)
    with pytest.raises(StateConflict):
        edit(store, lambda: rival("10"))
    assert store.get(KEY) == 10


def test_a_failing_mutator_writes_nothing(store):
    store.set(KEY, 1)
    with pytest.raises(ZeroDivisionError):
        store.change(KEY, lambda n: n / 0)
    assert store.get(KEY) == 1
    assert store.incr(KEY) == 2


@pytest.mark.parametrize(
    "write",
    [lambda s: s.incr(KEY), lambda s: _edit(s, lambda: None)],
    ids=["incr", "edit"],
)
def test_default_ttl_is_set_again_by_each_write(server, write):
    r = fakeredis.FakeRedis(server=server, decode_responses=True)
    store = RedisStateStore(r, default_ttl_s=60)
    write(store)
    r.persist(RAW)
    write(store)
    assert 0 < r.ttl(RAW) <= 60
