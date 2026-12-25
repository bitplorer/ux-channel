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

## Kit demo

`examples/workplace_kit` — **Queue add** then **Drain outbox**.

## MCP

Outbox tools are annotated via vertical packs (`annotations.ux_channel.outbox`). See [MCP_VERTICALS.md](../agents/MCP_VERTICALS.md).
