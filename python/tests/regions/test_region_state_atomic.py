"""Region.state_set and state_change keep every write (#139)."""
from __future__ import annotations

import threading

import fakeredis
import pytest

from ux_channel import Channel, Region
from ux_channel.host.config import ChannelConfig
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.redis_extra import RedisStateStore

SECRET = "dev-secret-key-32chars-minimum!!!!"


class Box(Region):
    def render(self, ctx):
        return "<i></i>"


@pytest.fixture(params=["memory", "file", "redis"])
def box(request, tmp_path):
    if request.param == "memory":
        store = MemoryStateStore()
    elif request.param == "file":
        store = FileStateStore(tmp_path / "s.db")
    else:
        store = RedisStateStore(fakeredis.FakeRedis(decode_responses=True))
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET), state=store)
    return ch.use(Box)


def _both(box, other):
    """Run ``other`` in a thread while the first ``state_change`` is between read and write."""
    thread = threading.Thread(target=other)
    started = []

    def add_one(n):
        if not started:  # Redis runs the function again after a conflict
            started.append(1)
            thread.start()
            thread.join(1)  # a store with a lock lets it finish only later
        return n + 1

    result = box.state_change("n", add_one, default=0)
    thread.join()
    return result


def test_two_changes_at_once_both_count(box):
    _both(box, lambda: box.state_change("n", lambda n: n + 1, default=0))
    assert box.state_get("n") == 2


def test_two_sets_at_once_keep_both_keys(box, monkeypatch):
    """The other key is written right after ``state_set`` has read, if it reads first."""
    store = box.ch.state
    get, calls = store.get, []

    def get_then_other_write(key, default=None):
        value = get(key, default)
        if not calls:
            calls.append(key)
            box.state_set("other", "kept")
        return value

    monkeypatch.setattr(store, "get", get_then_other_write)
    box.state_set("n", 1)
    assert (box.state_get("n"), box.state_get("other")) == (1, "kept")


def test_state_change_returns_the_new_value_and_leaves_other_keys(box):
    box.state_set("other", "kept")
    assert box.state_change("n", lambda n: n + 1, default=4) == 5
    assert (box.state_get("n"), box.state_get("other")) == (5, "kept")


def test_each_run_gets_a_fresh_default(box):
    """Redis runs the function again when another worker wrote first."""
    store, runs = box.ch.state, []

    def add(items):
        runs.append(1)
        if len(runs) == 1 and isinstance(store, RedisStateStore):
            store.set(box.state_key, {"other": "kept"})
        items.append("x")
        return items

    assert box.state_change("items", add, default=[]) == ["x"]
    assert len(runs) == (2 if isinstance(store, RedisStateStore) else 1)


@pytest.mark.parametrize("write", ["state_set", "state_change"])
def test_a_function_that_writes_state_itself_is_refused(box, write):
    box.state_set("n", 1)

    def bad(n):
        getattr(box, write)("inner", lambda _old: 5)
        return n + 1

    with pytest.raises(RuntimeError, match="only return the new value"):
        box.state_change("n", bad)
    assert (box.state_get("n"), box.state_get("inner")) == (1, None)
    assert box.state_change("n", lambda n: n + 1) == 2
