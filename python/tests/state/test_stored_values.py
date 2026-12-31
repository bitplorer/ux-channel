"""What a state store gives back is equal to what went in, the same in all three (#249)."""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid
from collections import Counter, OrderedDict, defaultdict, deque, namedtuple
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum, IntEnum, StrEnum

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from helpers.channel import as_visitor
from ux_channel import Channel, ChannelConfig, Principal, state
from ux_channel.foundations.quantity import Quantity
from ux_channel.host.regions import RegionContext
from ux_channel.host.stores import FileStateStore, MemoryStateStore

Q = Quantity.from_store(5, "USD", source="db.order.9.amount")


@pytest.fixture(params=["memory", "file", "redis"])
def store(request, tmp_path):
    if request.param == "redis":
        fakeredis = pytest.importorskip("fakeredis")
        from ux_channel.redis_extra import RedisStateStore

        yield RedisStateStore(fakeredis.FakeRedis())
    elif request.param == "file":
        file = FileStateStore(tmp_path / "s.db")
        yield file
        file.close()
    else:
        yield MemoryStateStore()


@pytest.fixture
def ch(store):
    config = ChannelConfig.development(secret="q" * 40, allow_memory_stores=True)
    with as_visitor():
        yield Channel(FastAPI(), config=config, state=store)


@dataclass
class Row:
    a: int = 1


class Model(BaseModel):
    a: int = 1


class Color(Enum):
    RED = "red"


class Size(StrEnum):
    BIG = "big"


class Level(IntEnum):
    LOW = 1


Point = namedtuple("Point", "x y")
LOOP: list = []
LOOP.append(LOOP)

KEPT = {
    "none": None,
    "bool": True,
    "text": 'é "quoted" \U0001f600 </script>',
    "lone surrogate": "\ud800",
    "float": 0.1 + 0.2,
    "integer over 64 bits": -(2**70),
    "nested": {"rows": [{"id": 1, "tags": []}, {}], "on": False},
    "StrEnum": {Size.BIG: Size.BIG},
    "IntEnum": [Level.LOW],
    "defaultdict": defaultdict(int, a=1),
    "Counter": Counter("aab"),
    "OrderedDict": OrderedDict(b=1, a=2),
}
REFUSED = {
    "dataclass": Row(),
    "pydantic model": Model(),
    "deque": deque([1]),
    "set": {1},
    "bytes": b"x",
    "Quantity": Q,
    "Decimal": Decimal("1.50"),
    "UUID": uuid.UUID(int=1),
    "datetime": datetime.datetime(2026, 1, 2),
    "Enum": Color.RED,
    "nan": float("nan"),
    "infinity": float("inf"),
    "integer too long to read back": 10**5000,
    "a list that holds itself": LOOP,
    "int key": {1: "a"},
    "int and text key": {1: "a", "1": "b"},
    "bool key": {True: "a"},
    "None key": {None: "a"},
    "float key": {1.5: "a"},
    "tuple key": {(1, 2): "a"},
    "deep in lists and tuples": {"rows": [({"cells": [[{7: "x"}]]},)]},
}


@pytest.mark.parametrize("value", KEPT.values(), ids=KEPT)
def test_a_value_comes_back_equal(store, value):
    store.set("k", value)
    assert store.get("k") == value
    assert store.change("n", lambda _: value) == value
    assert store.get("n") == value


@pytest.mark.parametrize("value", REFUSED.values(), ids=REFUSED)
def test_any_other_value_is_refused_and_the_old_one_stays(store, value):
    store.set("k", "old")
    with pytest.raises(TypeError, match="state 'k' cannot keep this value"):
        store.set("k", value)
    with pytest.raises(TypeError, match="cannot keep"):
        store.change("k", lambda _: value)
    assert store.get("k") == "old"
    store.set("k", "new")  # no lock or transaction is left behind
    assert store.get("k") == "new"


@pytest.mark.parametrize("value", [(1, (2, 3)), {"at": Point(1, 2)}], ids=["tuple", "namedtuple"])
def test_a_tuple_comes_back_as_a_list_from_every_call(store, value):
    want = json.loads(json.dumps(value))
    store.set("k", value)
    assert store.get("k") == want
    assert store.change("k", lambda _: value) == want
    assert store.merge("m", {"t": value}) == {"t": want}
    if hasattr(store, "edit_retry"):
        assert store.edit_retry("k", lambda _: value) == want


def test_the_store_shares_nothing_with_the_caller(store):
    row = {"tags": ["a"]}
    store.set("k", row)
    row["tags"].append("b")
    store.get("k")["tags"].append("c")
    store.change("k", lambda v: v)["tags"].append("d")
    assert store.get("k") == {"tags": ["a"]}


def _edit(ch, value, key="k"):
    with ch.shared.edit(key) as slot:
        slot.value = value


def _async_edit(ch, value):
    async def run():
        async with ch.shared.edit("k") as slot:
            slot.value = value

    asyncio.run(run())


def _session(ch, key="ui", default=None):
    return state(ch).session(key, default)


WRITES = {
    "state.set": lambda ch, v: ch.state.set("k", v),
    "state.change": lambda ch, v: ch.state.change("k", lambda _: v),
    "state.update": lambda ch, v: ch.state.update("k", lambda _: v),
    "state.merge": lambda ch, v: ch.state.merge("k", {"a": v}),
    "state.patch": lambda ch, v: ch.state.patch("k", {"a": v}),
    "session.set": lambda ch, v: _session(ch).set(v),
    "session.set(fn)": lambda ch, v: _session(ch).set(lambda _: v),
    "session.map": lambda ch, v: _session(ch).map(lambda _: v),
    "session.merge": lambda ch, v: _session(ch).merge(a=v),
    "shared.set": lambda ch, v: state(ch).shared("ui", None).set(v),
    "shared.set": lambda ch, v: ch.shared.set("k", v),
    "shared.change": lambda ch, v: ch.shared.change("k", lambda _: v),
    "shared.merge": lambda ch, v: ch.shared.merge("k", a=v),
    "shared.edit": _edit,
    "async shared.edit": _async_edit,
    "shared.edit_retry": lambda ch, v: ch.shared.edit_retry("k", lambda _: v),
}


@pytest.mark.parametrize("value", [Q, {"rows": [{"w": (1, Q)}]}], ids=["bare", "nested"])
@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
def test_every_write_refuses_a_quantity_and_writes_nothing(ch, write, value):
    with pytest.raises(TypeError, match="type Quantity"):
        write(ch, value)
    assert ch.shared.get("k") is None
    assert _session(ch).peek() is None
    assert state(ch).shared("ui", None).peek() is None


def test_set_if_absent_refuses_it_too(store):
    if not hasattr(store, "set_if_absent"):
        pytest.skip("the memory store has no set_if_absent")
    with pytest.raises(TypeError, match="type Quantity"):
        store.set_if_absent("k", Q, ttl_s=60)
    assert store.set_if_absent("k", 1, ttl_s=60)


@pytest.mark.parametrize("key", ["amount", "cart.count", "order.price", "qty", "vlist.limit", "game.score"])
def test_the_name_of_a_key_does_not_matter(ch, key):
    n = _session(ch, key, 0)
    n.set(1)
    n.add(1)
    assert n.get() == 2
    n.set([{"price": "9.50"}])
    assert n.get() == [{"price": "9.50"}]


def test_the_error_names_the_slot_and_the_type_and_not_the_visitor(ch):
    """The message and its notes land in the log; the store key holds the visitor's id."""
    with as_visitor("ann@example.com"):
        cart = _session(ch, "cart")
        full = cart._write_key()
        by_person = {"ann@example.com": Q}
        for write in (cart.set, lambda v: _edit(ch, v, full)):
            with pytest.raises(TypeError) as err:
                write(by_person)
            assert "'cart'" in str(err.value) and "type Quantity" in str(err.value)
            assert "ann@" not in str(err.value)
            assert not hasattr(err.value, "__notes__") and err.value.__suppress_context__


def test_a_value_nested_too_deep_does_not_name_the_visitor(store):
    value: dict = {}
    for _ in range(100_000):
        value = {"ann@example.com": value}
    with pytest.raises(TypeError, match="state 'k' cannot keep") as err:
        store.set("k", value)
    assert "ann@" not in str(err.value) and not hasattr(err.value, "__notes__")
    assert store.get("k") is None


def test_a_flash_error_does_not_name_the_visitor(store):
    ctx = RegionContext(principal=Principal(id="ann@example.com"), state=store)
    with pytest.raises(TypeError, match="'app.flash'") as err:
        ctx.flash(Q)
    assert "ann@" not in str(err.value)
