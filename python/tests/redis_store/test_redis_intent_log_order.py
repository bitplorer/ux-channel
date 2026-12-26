"""Two workers append to one Redis intent log: list order is seq order."""

from __future__ import annotations

import fakeredis
import pytest

from ux_channel.protocol.types import Intent, Result
from ux_channel.redis_extra import RedisIntentLog


class _RivalBeforeEachCommand:
    """Client that runs *rival* once before each Redis command."""

    def __init__(self, r, rival):
        self._r, self._rival = r, rival

    def __getattr__(self, name):
        command = getattr(self._r, name)

        def call(*args, **kwargs):
            if name != "ping":
                self._rival()
            return command(*args, **kwargs)

        return call


@pytest.fixture(params=[True, False], ids=["str", "bytes"])
def r(request):
    return fakeredis.FakeRedis(decode_responses=request.param)


def test_append_of_another_worker_never_lands_out_of_order(r) -> None:
    follower, seen = RedisIntentLog(r), []

    def rival() -> None:
        follower.append({"action": "rival"}, Result.success({"op": "B"}))
        seen.extend(follower.since(seen[-1].seq if seen else 0))

    log = RedisIntentLog(_RivalBeforeEachCommand(r, rival))
    mine = log.append({"action": "mine"}, Result.success({"op": "A"}))

    stored = follower.since(0)
    assert [e.seq for e in stored] == list(range(1, len(stored) + 1))
    assert follower.replay_ops(from_seq=mine.seq - 1, to_seq=mine.seq) == ["A"]
    seen.extend(follower.since(seen[-1].seq))
    assert [e.seq for e in seen] == [e.seq for e in stored]


def test_stored_entry_equals_the_returned_one(r) -> None:
    log = RedisIntentLog(r)
    failed = log.append(Intent(action="a", args={}, request_id='r"1'), Result.failure("bad", "no"))
    done = log.append(
        {"action": "b", "args": {"y": 1, "x": 2}}, Result.success({"op": "morph"}), principal="ü"
    )
    assert log.since(0) == [failed, done]
    assert (failed.seq, done.seq) == (1, 2)


def test_append_keeps_the_newest_maxlen_entries(r) -> None:
    log = RedisIntentLog(r, maxlen=100)
    for _ in range(103):
        log.append({"action": "a"}, Result.success())
    assert [e.seq for e in log.since(0)] == list(range(4, 104))
