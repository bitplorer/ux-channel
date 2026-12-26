"""One caller cannot use up the idempotency store for the others (#118)."""

from __future__ import annotations

import fakeredis
import pytest

from ux_channel import ActionRegistry, Intent, Principal, Result
from ux_channel.host.idempotency import IdempotencyCapacityError, MemoryIdempotencyStore
from ux_channel.redis_extra import RedisIdempotencyStore

ANN, BOB = Principal(id="ann"), Principal(id="bob")
FULL = "idempotency store is full"
SHARE = "too many idempotency keys for one caller"


@pytest.fixture(params=["memory", "redis"])
def store(request):
    if request.param == "memory":
        return MemoryIdempotencyStore(max_keys=20)
    return RedisIdempotencyStore(fakeredis.FakeRedis(decode_responses=True), max_keys=20)


@pytest.fixture
def reg(store):
    reg = ActionRegistry(secret="idempotency-share-secret-32-bytes!!", idempotency_store=store)
    reg.ran = []

    def pay(ok: bool = True):
        reg.ran.append("ran")
        return Result.success() if ok else Result.failure("declined", "no")

    reg.register("pay", pay)
    return reg


def send(reg, who, key, **args):
    cap = reg.mint("pay", args)
    result = reg.dispatch(
        Intent(action="pay", args=args, cap=cap, idempotency_key=key), principal=who
    )
    return "ok" if result.ok else result.error.message


def test_a_caller_with_many_keys_does_not_block_the_others(reg):
    assert [send(reg, ANN, f"k{n}") for n in range(4)] == ["ok", "ok", SHARE, SHARE]
    assert send(reg, BOB, "k0") == "ok"
    assert len(reg.ran) == 3
    # Her stored Results are still there.
    assert send(reg, ANN, "k0") == "ok" and len(reg.ran) == 3


def test_the_tenants_of_one_id_are_separate_callers(reg):
    one, two = (Principal(id="ann", claims={"tenant_id": t}) for t in ("t1", "t2"))
    assert [send(reg, who, f"k{n}") for who in (one, two) for n in range(3)] == [
        "ok", "ok", SHARE, "ok", "ok", SHARE
    ]  # fmt: skip


def test_guests_share_half_of_the_store(reg):
    """Each new page gives a guest a new Cap, so guests cannot be counted one by one."""
    said = [send(reg, None, f"k{n}", ok=True) for n in range(11)]
    assert said == ["ok"] * 10 + [SHARE]
    assert send(reg, ANN, "k0") == "ok"


def test_guests_with_an_id_share_that_half_and_keep_their_own_results(reg):
    guests = [Principal(id=f"anon:{n}", guest=True) for n in range(10)]
    assert [send(reg, who, "k") for who in guests] == ["ok"] * 10
    assert send(reg, Principal(id="anon:new", guest=True), "k") == SHARE
    assert send(reg, None, "k") == SHARE
    assert len(reg.ran) == 10  # one key, ten callers
    assert send(reg, guests[0], "k") == "ok" and len(reg.ran) == 10
    assert send(reg, ANN, "k") == "ok"


def test_only_the_field_makes_a_guest(reg):
    """Claims often come from a token, so a caller may have a say in them."""
    who = Principal(id="ann", claims={"guest": True})
    assert [send(reg, who, f"k{n}") for n in range(3)] == ["ok", "ok", SHARE]


def test_a_failed_call_gives_its_place_back(reg):
    assert [send(reg, ANN, f"bad{n}", ok=False) for n in range(5)] == ["no"] * 5
    assert [send(reg, ANN, f"k{n}") for n in range(2)] == ["ok", "ok"]


def test_a_key_that_stays_taken_counts_and_never_runs_again(reg, store, monkeypatch):
    """Its Result was not stored (#184): the key keeps its place in the caller's share."""

    def fails(*args, **kwargs):
        raise OSError("down")

    with monkeypatch.context() as broken:
        broken.setattr(store, "set", fails)
        assert [send(reg, ANN, key) for key in ("k0", "k1")] == ["ok", "ok"]
    assert "may have run" in send(reg, ANN, "k0")  # also with a full share
    assert send(reg, ANN, "k2") == SHARE
    assert send(reg, BOB, "k0") == "ok"
    assert len(reg.ran) == 3


def test_the_whole_store_still_has_its_limit(reg):
    for n in range(10):
        for key in ("a", "b"):
            assert send(reg, Principal(id=f"u{n}"), key) == "ok"
    assert send(reg, BOB, "k") == FULL


def test_a_direct_set_counts_too(store):
    for n in range(2):
        store.set(f"ann:{n}", {"n": n})
    with pytest.raises(IdempotencyCapacityError, match="one caller"):
        store.set("ann:2", {"n": 2})
    store.set("ann:1", {"n": 3})  # its own entry
    store.set("bob:0", {"n": 0})


def test_an_expired_entry_frees_its_place(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("ux_channel.host.idempotency.time.monotonic", lambda: now[0])
    store = MemoryIdempotencyStore(max_keys=20)
    store.claim("ann:1", ttl_s=10), store.claim("ann:2", ttl_s=20)
    now[0] = 10
    assert store.claim("ann:3")[0] == "reserved"
    with pytest.raises(IdempotencyCapacityError):
        store.claim("ann:4")


def test_the_share_can_be_set():
    store = MemoryIdempotencyStore(max_keys=20, max_per_caller=1)
    store.claim("ann:1")
    with pytest.raises(IdempotencyCapacityError):
        store.claim("ann:2")


def test_redis_forgets_the_count_with_the_entries():
    store = RedisIdempotencyStore(fakeredis.FakeRedis(decode_responses=True))
    _, _, token = store.claim("ann:1", ttl_s=50)
    store.set("ann:1", {"n": 1}, ttl_s=100, token=token)
    store.claim("ann:2", ttl_s=10)
    assert 50 < store.r.ttl(store._caller_index("ann:1")) <= 100
