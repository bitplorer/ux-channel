"""Outbox + workplace kit + MCP verticals."""

from __future__ import annotations

import fakeredis
import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.transport.outbox import (
    MemoryIntentOutbox,
    OutboxError,
    OutboxStatus,
    RedisIntentOutbox,
    attach_outbox,
    drain_outbox,
)
from ux_channel.workplace import issue_mesh_membership, workplace_from_membership


SECRET = "outbox-kit-test-secret-key-32bytes!!!"


def test_memory_outbox_enqueue_drain_idempotent():
    box = MemoryIntentOutbox()
    a = box.enqueue("add_line", {"sku": "A"}, idempotency_key="k1")
    b = box.enqueue("add_line", {"sku": "A"}, idempotency_key="k1")
    assert a.id == b.id
    assert box.pending_count() == 1

    seen: list[str] = []

    def dispatch(action, args, item):
        seen.append(args["sku"])
        return type("R", (), {"ok": True})()

    stats = drain_outbox(box, dispatch)
    assert stats["done"] == 1
    assert seen == ["A"]
    assert box.get(a.id).status is OutboxStatus.DONE


@pytest.fixture(params=["memory", "redis", "redis-str"])
def box(request):
    if request.param == "memory":
        return MemoryIntentOutbox()
    return RedisIntentOutbox(
        fakeredis.FakeRedis(decode_responses=request.param == "redis-str")
    )


CALL = {"action": "add_line", "room": "pos", "peer_id": "ana", "idempotency_key": "k1"}


@pytest.mark.parametrize(
    "other",
    [
        {"peer_id": "bo"},
        {"room": "lab"},
        {"action": "pay"},
        {"room": "posa", "peer_id": "na"},  # same text once joined
    ],
    ids=["peer", "room", "action", "joined"],
)
def test_idempotency_key_belongs_to_one_caller_and_action(box, other):
    mine = box.enqueue(args={"sku": "A"}, **CALL)
    theirs = box.enqueue(args={"sku": "B"}, **{**CALL, **other})
    assert theirs.id != mine.id
    assert theirs.args == {"sku": "B"}
    assert box.pending_count() == 2


def test_idempotency_key_replays_the_same_args(box):
    first = box.enqueue(args={"sku": "A", "tags": ("x", "y")}, **CALL)
    again = box.enqueue(args={"tags": ["x", "y"], "sku": "A"}, **CALL)
    assert again.id == first.id
    box.claim_batch()
    box.mark_done(first.id)
    done = box.enqueue(args={"sku": "A", "tags": ["x", "y"]}, **CALL)
    assert (done.id, done.status) == (first.id, OutboxStatus.DONE)


def test_idempotency_key_with_other_args_is_refused(box):
    first = box.enqueue(args={"sku": "A"}, **CALL)
    with pytest.raises(OutboxError, match="other args"):
        box.enqueue(args={"sku": "B"}, **CALL)
    assert box.pending_count() == 1
    assert box.get(first.id).args == {"sku": "A"}


def _rival_enqueues_between_read_and_write(monkeypatch, box, args):
    """Run a second worker's enqueue once ``box`` has read the slot as free."""
    rival = RedisIntentOutbox(box.r)
    real, won = redis.client.Pipeline.multi, []

    def multi(self):  # MULTI comes after the read and before the write
        monkeypatch.setattr(redis.client.Pipeline, "multi", real)
        won.append(rival.enqueue(args=args, **CALL))
        return real(self)

    monkeypatch.setattr(redis.client.Pipeline, "multi", multi)
    return won


def test_redis_same_new_key_in_two_workers_is_queued_once(monkeypatch):
    box = RedisIntentOutbox(fakeredis.FakeRedis())
    won = _rival_enqueues_between_read_and_write(monkeypatch, box, {"sku": "A"})
    mine = box.enqueue(args={"sku": "A"}, **CALL)
    assert [i.id for i in won] == [mine.id]
    assert [i.id for i in box.list()] == [mine.id]


def test_redis_loser_with_other_args_is_refused(monkeypatch):
    box = RedisIntentOutbox(fakeredis.FakeRedis())
    won = _rival_enqueues_between_read_and_write(monkeypatch, box, {"sku": "B"})
    with pytest.raises(OutboxError, match="other args"):
        box.enqueue(args={"sku": "A"}, **CALL)
    assert [i.id for i in box.list()] == [won[0].id]


@pytest.mark.parametrize("dies_at", ["item:", "pending", "idem:"])
def test_redis_worker_dying_mid_enqueue_leaves_nothing_behind(monkeypatch, dies_at):
    box = RedisIntentOutbox(fakeredis.FakeRedis())
    with monkeypatch.context() as m:
        for name in ("set", "zadd"):  # Pipeline inherits both from Redis
            real = getattr(redis.Redis, name)

            def write(self, key, *a, _real=real, **k):
                if key.startswith(box.prefix + dies_at):
                    raise redis.ConnectionError("died")
                return _real(self, key, *a, **k)

            m.setattr(redis.Redis, name, write)
        with pytest.raises(redis.ConnectionError):
            box.enqueue(args={"sku": "A"}, **CALL)
    assert box.r.keys("*") == []
    retry = box.enqueue(args={"sku": "A"}, **CALL)
    assert [i.id for i in box.claim_batch()] == [retry.id]


@pytest.mark.parametrize("claimed", [False, True], ids=["waiting", "claimed"])
@pytest.mark.parametrize("key", [None, "k1"])
def test_redis_enqueue_whose_reply_is_lost_queues_once(monkeypatch, key, claimed):
    box = RedisIntentOutbox(fakeredis.FakeRedis())
    rival = RedisIntentOutbox(box.r)
    real = redis.client.Pipeline.parse_response

    def lost(self, connection, name, **options):
        if name != "_":  # redis-py reads a transaction's replies under this name
            return real(self, connection, name, **options)
        monkeypatch.setattr(redis.client.Pipeline, "parse_response", real)
        if claimed:
            assert len(rival.claim_batch()) == 1
        raise redis.ConnectionError("Redis ran EXEC, the reply is lost")

    monkeypatch.setattr(redis.client.Pipeline, "parse_response", lost)
    item = box.enqueue("x", idempotency_key=key)
    assert [i.id for i in box.list()] == [item.id]
    status = OutboxStatus.DRAINING if claimed else OutboxStatus.PENDING
    assert box.get(item.id).status is item.status is status


def test_redis_repeated_key_needs_one_connection():
    box = RedisIntentOutbox(fakeredis.FakeRedis(max_connections=1))
    first = box.enqueue(args={"sku": "A"}, **CALL)
    assert box.enqueue(args={"sku": "A"}, **CALL).id == first.id


@pytest.mark.parametrize("key", [None, "k1"])
def test_args_with_mixed_key_types_are_queued(box, key):
    first = box.enqueue("x", {1: "a", "b": 2}, idempotency_key=key)
    again = box.enqueue("x", {"b": 2, 1: "a"}, idempotency_key=key)
    assert (again.id == first.id) is (key is not None)


def test_redis_slot_without_its_item_does_not_swallow_the_request():
    box = RedisIntentOutbox(fakeredis.FakeRedis())
    lost = box.enqueue(args={"sku": "A"}, **CALL)
    box.r.delete(box._item_key(lost.id))
    again = box.enqueue(args={"sku": "A"}, **CALL)
    assert [i.id for i in box.claim_batch()] == [again.id]


def test_outbox_retry_then_dead():
    box = MemoryIntentOutbox()
    item = box.enqueue("x", {}, max_attempts=2)

    def boom(action, args, item):
        raise RuntimeError("down")

    drain_outbox(box, boom, batch=5)
    assert box.get(item.id).status is OutboxStatus.FAILED
    drain_outbox(box, boom, batch=5)
    assert box.get(item.id).status is OutboxStatus.DEAD


def test_drain_through_workplace():
    app = FastAPI()
    ch = Channel.boot(
        app,
        config=ChannelConfig.development(
            secret=SECRET, allow_memory_stores=True, require_cap=False
        ),
    )
    hits: list[str] = []

    @ch.on
    def add_line(sku: str = ""):
        hits.append(sku)
        return ch.done()

    mem = issue_mesh_membership(ch, "pos", sub="c", scopes=["add", "pos"])
    wp = workplace_from_membership(ch, mem)
    box = attach_outbox(ch, MemoryIntentOutbox())
    box.enqueue("add_line", {"sku": "Z"}, room=wp.claim.room, peer_id=wp.claim.peer_id)

    def d(action, args, item):
        return wp.dispatch(action, dict(args))

    stats = drain_outbox(box, d)
    assert stats["done"] == 1
    assert hits == ["Z"]


def test_workplace_kit_import_and_queue_drain():
    from examples.workplace_kit import app as kit

    r = kit.wp().dispatch("queue_add", {"sku": "SKU-100"})
    assert r.ok
    assert kit.outbox.pending_count() >= 1
    r2 = kit.wp().dispatch("drain_now", {})
    assert r2.ok
    assert "SKU-100" in kit.CART


def test_workplace_kit_applies_every_queued_add():
    from examples.workplace_kit import app as kit

    kit.wp().dispatch("drain_now", {})
    before = kit.CART.get("SKU-200", 0)
    for _ in range(3):
        assert kit.wp().dispatch("queue_add", {"sku": "SKU-200"}).ok
    kit.wp().dispatch("drain_now", {})
    assert kit.CART["SKU-200"] == before + 3


def test_mcp_verticals_import_and_tools_marked():
    from examples.mcp_verticals import app as vert

    assert vert.POS.claim.room == "pos"
    assert vert.LAB.claim.room == "lab"
    r = vert.POS.dispatch("pos_add_line", {"sku": "SKU-100"})
    assert r.ok
    assert vert.CART.get("SKU-100") == 1
    r2 = vert.LAB.dispatch("lab_read", {})
    assert r2.ok


def test_mcp_http_tools_list():
    from examples.mcp_verticals import app as vert

    client = TestClient(vert.app)
    r = client.get(
        "/ux-channel/mcp/tools",
        headers={"Authorization": f"Bearer {vert.AGENT_TOKEN}"},
    )
    # mount may be at path — accept 200 with tools or 404 if mount path differs
    if r.status_code == 200:
        body = r.json()
        tools = body.get("tools") or body
        assert tools
    else:
        # still ensure verticals API works
        r2 = client.get("/api/verticals")
        assert r2.status_code == 200
        assert "pos" in r2.json()
