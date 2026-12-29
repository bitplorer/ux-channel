<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Intent outbox

**Power module:** `from ux_channel.transport.outbox import MemoryIntentOutbox, drain_outbox, attach_outbox`

## Law

Queued work is still **Intent-shaped**. Drain uses the same
`Workplace.dispatch` / registry path — no second mutation door.

```text
offline / partition → enqueue(action, args)
online              → drain_outbox → dispatch → Result
```

## API

```python
from ux_channel.transport.outbox import attach_outbox, drain_outbox, MemoryIntentOutbox

box = attach_outbox(ch, MemoryIntentOutbox())
# or RedisIntentOutbox(redis_url) multi-worker

item = box.enqueue(
    "add_line", {"sku": "SKU-100"},
    room=wp.claim.room, peer_id=wp.claim.peer_id,
    scopes=tuple(wp.claim.scopes),
    idempotency_key="…",
)

def dispatch(action, args, item):
    return wp.dispatch(action, dict(args))

stats = drain_outbox(box, dispatch, batch=20)
```

`idempotency_key` names one request of one caller: it is kept per `room`,
`peer_id` and `action`. Repeating it with the same `args` returns the first item,
also once that item is `done` or `dead`, so a dead item needs a new key to run
again. With other `args` it raises `OutboxError`; `1` and `1.0` are different. Pass the
key the client made for the request, and pass `peer_id`: calls without one share
their keys.

A `done` or `dead` item is kept for `keep_s` (7 days by default, on both stores) and is
then deleted; `box.get(item.id)` returns `None` from then on. Its key is remembered for
four times as long (28 days). A client that was away and repeats its request in that time
gets `OutboxExpired`, a kind of `OutboxError`: the work finished, but the result is no
longer known. Tell the user that, and don't queue it again under a new key by yourself:

```python
from ux_channel.transport.outbox import OutboxExpired

try:
    item = box.enqueue("add_line", args, peer_id=peer_id, idempotency_key=key)
except OutboxExpired:
    return ch.done(notice="This request was already handled some time ago.")
```

After that time nothing is left, and the same key queues the work again. Set `keep_s` so
that a client never repeats a request that is older than four times `keep_s`, and give
every worker the same value. It must be above 0 and at most 100 years; both stores
refuse anything else.

### Limits

- Items that are not finished never expire, however long nothing drains them. Limit how
  much a peer may enqueue in the action that calls `enqueue`.
- With a key, the memory store refuses args that the JSON engine can't store, such as
  integers above 64 bits. The Redis store always did, with or without a key.

## Statuses

`pending` → `draining` → `done` | `failed` → (retry) | `dead` (max attempts)

## Delivery: at least once

One worker holds an item at a time, but an item can **run more than once**. A
claim is a lease (`lease_s`, 300 seconds by default). When a worker dies, or
takes longer than the lease, the item goes to another worker, and nobody can know
how much of the first run already happened. A claim that runs out on the last
attempt leaves the item `dead`; it may have run. The same holds when Redis drops out
between the end of a run and `mark_done`: `drain_outbox` raises that error, and the item
runs again after its lease.

What the app must do:

- Make the action safe to repeat. `item.id` is the same on every run, so use it as
  the key of the payment, the row or the message. `idempotency_key` on `enqueue`
  only stops the item from being queued twice.
- `wp.dispatch` takes no idempotency key. With
  `ch.registry.dispatch(Intent(action, dict(args), idempotency_key=item.id), principal=principal)`
  (and a `cap=`, if the action needs one) a handler that succeeded does not run again
  within one hour. It needs the same `principal` and `args` on every run. The key of
  the payment stays necessary: a run that was cut off is not covered.
- Set `lease_s` longer than one item takes. Each item is claimed right before it
  runs, so the size of a `batch` does not matter.
- Give every worker the same `lease_s`, and keep their clocks in step to well within
  it: a clock that runs ahead takes over items that are still running, or delays the
  recovery of its own.
- Watch for dead items. Each one is logged as a warning, and
  `box.list(status=OutboxStatus.DEAD)` returns the oldest 100 (raise `limit` for more).
- Expect an error when Redis goes silent: a call waits at most 2 seconds. For another limit
  put `?socket_timeout=10` in the Channel's Redis URL. See
  [REDIS_RESILIENCE.md](../production/REDIS_RESILIENCE.md).

Without `drain_outbox`, loop over `box.claim(n)`: it claims an item each time the
loop asks for the next one. `mark_done(item)` and `mark_failed(item, error)` take
that item. They return `False` and change nothing once another worker has claimed it.

## Kit demo

`examples/workplace_kit` — **Queue add** then **Drain outbox**.

## MCP

Outbox tools are annotated via vertical packs (`annotations.ux_channel.outbox`). See [MCP_VERTICALS.md](../agents/MCP_VERTICALS.md).
