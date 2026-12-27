"""MemoryRateLimiter keeps serving new keys after the table was full once."""

from __future__ import annotations

from collections import OrderedDict

import pytest

from ux_channel.security import ratelimit
from ux_channel.security.ratelimit import MemoryRateLimiter


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now[0])
    return now


def _limiter(max_keys=3):
    return MemoryRateLimiter(rate_per_minute=60, burst=10, max_keys=max_keys)  # 1 token a second


def test_a_refilled_key_makes_room_for_a_new_one(clock):
    lim = _limiter()
    assert [lim.allow(k) for k in "abc"] == [True] * 3
    assert lim.allow("d") is False  # nobody has refilled yet
    clock[0] += 1
    assert lim.allow("d") is True
    assert len(lim._buckets) <= 3


def test_a_spent_key_is_not_forgotten(clock):
    lim = _limiter()
    assert lim.allow("spent", cost=10) is True
    clock[0] += 5
    assert lim.allow("b") and lim.allow("c")
    clock[0] += 1
    assert lim.allow("d") is False  # the oldest key still owes tokens
    assert lim.allow("spent", cost=7) is False
    assert lim.allow("spent", cost=6) is True


def test_a_key_in_use_does_not_block_the_others(clock):
    lim = _limiter()
    assert [lim.allow(k) for k in "abc"] == [True] * 3
    clock[0] += 1
    assert lim.allow("a", cost=10) is True  # used last, so "b" is now the oldest
    assert lim.allow("d") is True


def test_a_flood_of_new_keys_looks_at_few_buckets(clock):
    looked = 0

    class Buckets(OrderedDict):
        def __getitem__(self, key):
            nonlocal looked
            looked += 1
            return super().__getitem__(key)

        def items(self):
            raise AssertionError("full scan")

        values = items

    lim = _limiter(max_keys=1000)
    lim._buckets = Buckets()
    for i in range(1000):
        assert lim.allow(f"old{i}")
    looked = 0
    assert not any(lim.allow(f"new{i}") for i in range(1000))
    clock[0] += 3600
    assert all(lim.allow(f"late{i}") for i in range(1000))
    assert looked <= 2 * 2000
