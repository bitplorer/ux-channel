"""A Quantity is loaded for one use; no session or draft write stores it (#226)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI

from helpers.channel import as_visitor
from ux_channel import Channel, ChannelConfig, state
from ux_channel.foundations.quantity import Quantity, QuantityError, refuse_session_quantity
from ux_channel.host.stores import FileStateStore, MemoryStateStore

Q = Quantity.from_store(5, "USD", source="db.order.9.amount")


@pytest.fixture(params=["memory", "file", "redis"])
def ch(request, tmp_path):
    if request.param == "redis":
        fakeredis = pytest.importorskip("fakeredis")
        from ux_channel.redis_extra import RedisStateStore

        store = RedisStateStore(fakeredis.FakeRedis())
    elif request.param == "file":
        store = FileStateStore(tmp_path / "s.db")
    else:
        store = MemoryStateStore()
    config = ChannelConfig.development(secret="q" * 40, allow_memory_stores=True)
    with as_visitor():
        yield Channel.boot(FastAPI(), config=config, state=store)
    if request.param == "file":
        store.close()


def _session(ch, key="ui", default=None):
    return state(ch).session(key, default)


def _edit(ch, value, key="k"):
    with ch.draft.edit(key) as slot:
        slot.value = value


def _async_edit(ch, value):
    async def run():
        async with ch.draft.edit("k") as slot:
            slot.value = value

    asyncio.run(run())


WRITES = {
    "session.set": lambda ch, v: _session(ch).set(v),
    "session.set(fn)": lambda ch, v: _session(ch).set(lambda _: v),
    "session.map": lambda ch, v: _session(ch).map(lambda _: v),
    "session.merge": lambda ch, v: _session(ch).merge(a=v),
    "shared.set": lambda ch, v: state(ch).shared("ui", None).set(v),
    "draft.set": lambda ch, v: ch.draft.set("k", v),
    "draft.change": lambda ch, v: ch.draft.change("k", lambda _: v),
    "draft.merge": lambda ch, v: ch.draft.merge("k", a=v),
    "draft.edit": _edit,
    "async draft.edit": _async_edit,
    "draft.edit_retry": lambda ch, v: ch.draft.edit_retry("k", lambda _: v),
}


@pytest.mark.parametrize("value", [Q, {"rows": [{"w": (1, Q)}]}], ids=["bare", "nested"])
@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
def test_a_quantity_is_refused_and_nothing_is_written(ch, write, value):
    with pytest.raises(QuantityError, match="must not be stored"):
        write(ch, value)
    assert ch.draft.get("k") is None
    assert _session(ch).peek() is None
    assert state(ch).shared("ui", None).peek() is None


class _Plus:
    """Its sum is a Quantity, so that ``add`` has one to write."""

    def __radd__(self, _other):
        return Q


def test_add_refuses_a_quantity(ch):
    n = _session(ch, "n", 0)
    with pytest.raises(QuantityError, match="must not be stored"):
        n.add(_Plus())
    assert n.peek() == 0


@pytest.mark.parametrize("key", ["amount", "cart.count", "order.price", "qty", "vlist.limit", "game.score"])
def test_the_name_of_a_key_does_not_matter(ch, key):
    n = _session(ch, key, 0)
    n.set(1)
    n.add(1)
    assert n.get() == 2
    n.set([{"price": "9.50"}])
    assert n.get() == [{"price": "9.50"}]


def test_a_value_that_holds_itself_does_not_hang():
    loop: list = []
    loop.extend([loop] * 6)
    refuse_session_quantity("k", loop)
    loop.append(Q)
    with pytest.raises(QuantityError):
        refuse_session_quantity("k", loop)


def test_the_error_names_the_slot_and_not_the_visitor(ch):
    """The message lands in the log; the store key holds the visitor's id."""
    with as_visitor("ann@example.com"):
        cart = _session(ch, "cart")
        full = cart._write_key()
        for write in (cart.set, lambda v: _edit(ch, v, full)):
            with pytest.raises(QuantityError) as err:
                write(Q)
            assert "'cart'" in str(err.value)
            assert "ann" not in str(err.value)
