<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# State — session · client · db

```python
from ux_channel import state
from ux_channel.foundations.quantity import Quantity

st = state(ch, allow=["ui.theme"])   # allow = client persist allowlist

n = st.session("n", 0)               # per visitor (the action's Cap subject)
hits = st.shared("hits", 0)          # one value for every visitor

@st.region
def badge(ctx):
    return f"<b>{n()}</b>"

@st.action
def inc():
    n.add(1)
    return st.done(refresh=["badge"])

st.client("ui.theme", "dark", persist=True)
st.db.guard(intent.args)

q = Quantity.from_store(
    order.amount, order.currency,
    source=f"db.order.{order.id}.amount",
    revision=order.version,
)
st.db.require(amount=float(q.magnitude))
```

## Who a session value belongs to

`st.session`, also `ch.session`, is per visitor. Its key carries the subject of the verified
Cap of the running action (`ctx.verified.subject`), so mint each visitor's
Caps with `sub=` and resolve that visitor as the caller (`auth_resolver`).
ux-compose does both with its visitor cookie. Mark a visitor who is not signed in
with `Principal(id=..., guest=True)`: see the limits in [HOW_TO](../start/HOW_TO.md).

| Where | Read | Write |
|-------|------|-------|
| Action whose Cap has `sub=` | that subject's value | that subject's value |
| Page GET inside `reading_as(subject)` | that subject's value | `NoSessionSubject` |
| No subject (Cap without `sub=` and no `reading_as`; a topic push) | the default | `NoSessionSubject` |
| A task an action started, after that action's dispatch has ended | the default | `NoSessionSubject` |
| A task started inside `reading_as(subject)`, after that block has ended | the default | `NoSessionSubject` |

`from ux_channel.host import reading_as, no_visitor`. Inside `no_visitor()` a read gives the default.

End the `reading_as` block before the answer is sent, if you can. A block that
stays open for a streamed body or a background task can reach the next request
of the same connection, because uvicorn may start that one from inside the task
of the first. Run uvicorn with `reset_contextvars=True` to rule that out.

## What a push shows

Everyone on a topic gets the same HTML. So `ch.live.publish(topic, *uids)`,
`@Region.action(broadcast=...)` and `broadcast_on` paint for nobody, with
nothing of the visitor whose action sent the push:

- `ctx.principal`, `ctx.user_id` and `ctx.verified` are `None`, and session
  values are the defaults.
- A `ContextVar` is unset, also one of your own that a middleware or the action
  set, such as a locale, a tenant or a database session. Pass what the painting
  needs in `scope=`, or open it in `render`. A region whose `render` raises is
  left out of the push and logged; the visitor who acted still gets the Result.
- A control gets a Cap without a visitor: everyone who gets the push can use it.
  Its action must check who may do it (`auth=`, `roles=`).

`render` must not read "no principal" as "may see everything".

For the private topic of one visitor, name that visitor in `scope`. One `render`
serves the visitor's own refresh and the push:

```python
@ch.region("orders")
def orders(ctx):
    return orders_html(ctx.user_id or ctx.scope["user_id"])

ch.live.publish(f"user.{order.user_id}", "orders", scope={"user_id": order.user_id})
```

The topic itself must be private: give its ticket, `ch.sign_push(topic, sub=user_id)`,
only to that visitor's page, and do not allow the topic as a public one.

If you render a push yourself (`result=`, or a bus), the painting has all of the
visitor who acts. For many visitors use `contextvars.Context().run(ch.refresh, "note")`.
Do not publish the Result of an action.

`st.shared` is the explicit app-wide cell: every visitor reads and writes
the same value. Use it only for state that really is global. `ch.shared`, `ch.state` and
a Region's `state_get` / `state_set` are app-wide in the same way.

## Which store holds it

`Channel(app)` picks `ch.state` once. What the code names wins over the environment, and two stores named
in the same place raise `ValueError`:

| | in the code | in the environment |
|---|---|---|
| your own | `state=` passed to `Channel` | |
| `RedisStateStore` | `config.redis_url` | `REDIS_URL` |
| `FileStateStore` | `config.state_file` | `UX_CHANNEL_STATE_FILE` (serve-dev's shared sqlite) |

An empty text in the code, `redis_url=""` or `state_file=""`, means none, also if the variable is set. Without
any of them it is `MemoryStateStore`, one per process. `Channel.from_registry` takes only `state=`, else it is in memory.

- With `state=` or `state_file` in the code, Redis still keeps all the rest, if there is a URL. So `state=` next to
  `config.redis_url` does not raise.
- The file is for the processes of one machine. A write waits up to 8 seconds while another one writes.
   After a power cut the last writes of the app's state (`ch.shared`, `st.shared`,
   `st.session`) can be missing. The records of used Caps, used nonces and revoked
   tickets (keys under `sec/`) are not: each is on the disk before the call returns.
   This is the rule for every library and app: a record whose loss would let something
   happen again, or undo a sign-out or a ban, needs a key under `sec/`.
   Idempotency keys are never in this file. Without Redis they are in the memory of one
   process, so any restart forgets them, and a repeated call runs its action again.

Every store of a Channel is on that one Redis: used once-Caps, idempotency keys,
ticket revokes, rate limits, push, MCP sessions, WebRTC rooms and
`attach_outbox`, however you start it (`Channel(app)` or
`mount_channel` with a registry). A store you pass yourself is kept. The URL is in
`ch.registry.redis_url`. A set `REDIS_URL` is used, also when it is there
for something else such as a job queue: give the Channel its own `redis_url` then, or `""`. The
URL is settled with the config of the registry: a later `mount_channel` or `Channel`
whose config names another one raises `ValueError`, as for every other setting.

Two apps on one Redis server need a different `ChannelConfig.redis_prefix` (or
`UX_CHANNEL_REDIS_PREFIX`): every key and pub/sub channel starts with it. Two apps
that both keep the default `uidch` share rooms, state and pushes, as two workers of one
app do. For pushes that also means who can read them: each app lets in visitors by its
own push settings (`push_public_prefixes`, `push_token`, …), so the most open one decides
for both. Two apps, or two Channels for different visitors, need two prefixes. The start
warns when it sees both in one process; across processes nothing does. Another database
number (`/1`) is not enough: Redis sends pub/sub messages across all of them. All workers of one app need the same prefix. Changing it on a
running app is like an empty Redis: used once-Caps and revoked tickets that have not
expired work again, and waiting outbox items stay behind. A store you pass yourself
keeps the `prefix=` you gave it. `redis_url=` takes a
URL only; pass stores made with a Redis client of your own, such as
`nonce_store=RedisNonceStore(client)`.

`ChannelConfig.from_env()` fills `config.redis_url` from `REDIS_URL` first,
then `UX_CHANNEL_REDIS_URL`.

If the Redis store cannot be built, `Channel(app)` raises `RuntimeError`, also in
development. In production it pings Redis too (2 s timeout), so an unreachable
server fails at boot rather than on the first request. The message carries the
error type only, never the URL.

### When a write fails

`change`, `merge`, `incr` and `edit` on `RedisStateStore` raise:

- `StateConflict`: another writer kept winning, or changed the key during
  `edit`. Nothing was written, so trying again is safe.
- a redis `ConnectionError` or `TimeoutError`: the connection broke. The write
  may or may not have happened, and nobody can tell from the error. Read the
  value before you repeat an `incr`.

### What a store keeps

What comes back is equal to what went in, the same in all three stores. The one
exception is a tuple, which comes back as a list.

Text, numbers of any size, `True`, `False`, `None`, lists, and dicts whose keys are
text can be stored, and so can types that are equal to one of these (`StrEnum`,
`IntEnum`, `defaultdict`, `Counter`). Any other value raises `TypeError` at the write,
at any depth, and the old value stays: a dataclass, a pydantic model, a `Decimal`,
a `datetime`, a `set`, `nan`, and a dict with a number as key.

```python
seen.set({str(user_id): 1})              # not {user_id: 1}
due.set(order.due.isoformat())           # not a datetime
form.set(model.model_dump(mode="json"))  # not the model
```

The error names the type and the part of the store key after its last `/`, because the part
before it names the visitor. In a shared key of your own, put the visitor before a `/` too:
`shared.set(f"{user}/cart", ...)`. Two halves of one emoji (surrogates) next to each other
come back as that emoji. A state store of your own keeps the same rule with
`ux_channel.host.stores.dump_value(key, value)`: it returns the JSON text or raises.

### When a value ends

```python
ch.state.set("code", "123", ttl_s=60)
ch.state.change("tries", lambda n: (n or 0) + 1, ttl_s=60)
```

The value and its end are one write, so a crash cannot leave one without the other. A
write without `ttl_s` keeps the value for good, also when it had an end before. For
`change`, `ttl_s` can be a function of the new value. `st.session` values use
`session_ttl_s`. A state store of your own takes `ttl_s=` in `set` and `change` too.

## Rules

| Kind | Holds | Must not hold |
|------|--------|----------------|
| session | ids, steps, counters, wizard chrome | `Quantity` objects, the amount to charge, passwords, tokens |
| client | theme, UI prefs (allowlisted) | durable quantity paths / `Quantity` type |
| db guards | validation only | your data — **you** load from store |

Every write refuses a `Quantity`, a direct `ch.state.set`, `change` or `merge` too.

| Prefer | Avoid |
|--------|--------|
| `Quantity.from_store` after load | client `signal.set` of amounts |
| `st.db.guard` / `require` | trusting client-supplied magnitudes |

See [state-planes](../../../docs/reference/state-planes.md) · [FOUNDATIONS.md](../foundations/FOUNDATIONS.md).
