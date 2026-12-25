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

### Limits

- With a key, the memory store refuses args that the JSON engine can't store, such as
  integers above 64 bits. The Redis store always did, with or without a key.

## Statuses

`pending` → `draining` → `done` | `failed` → (retry) | `dead` (max attempts)

## Delivery: at least once

One worker holds an item at a time, but an item can **run more than once**. A
claim is a lease (`lease_s`, 300 seconds by default). When a worker dies, or
takes longer than the lease, the item goes to another worker, and nobody can know
how much of the first run already happened. A claim that runs out on the last
attempt leaves the item `dead`; it may have run.

What the app must do:

- Make the action safe to repeat. `item.id` is the same on every run, so use it as
  the key of the payment, the row or the message. `idempotency_key` on `enqueue`
  only stops the item from being queued twice.
- Set `lease_s` longer than a whole `batch` takes: all items of a batch are
  claimed at its start. Give every worker the same value, and keep their clocks in
  step to well within it.

`mark_done(item)` and `mark_failed(item, error)` take the item that `claim_batch`
returned. They return `False` and change nothing once another worker has claimed it.

## Kit demo

`examples/workplace_kit` — **Queue add** then **Drain outbox**.

## MCP

Outbox tools are annotated via vertical packs (`annotations.ux_channel.outbox`). See [MCP_VERTICALS.md](../agents/MCP_VERTICALS.md).
