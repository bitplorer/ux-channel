<!-- pyramid -->
Read [../../../START_HERE.md](../../../START_HERE.md) first if you are new. This is Layer 2 (encyclopedia), not the intro.

# Redis connection failure handling

## Time limit

A client that ux-channel makes from a URL waits at most 2 seconds to connect and 2 seconds
for an answer, and does not repeat the command. Set other values in the URL:
`redis://host:6379/0?socket_timeout=10` (also `socket_connect_timeout`).

A client that you pass in stays as you made it. Give it both limits, and no retry:

```python
redis.Redis(host="...", socket_connect_timeout=2, socket_timeout=2, retry=Retry(NoBackoff(), 0))
```

Without a limit, a Redis that takes the connection but does not answer stops the worker.
With retries, a command whose answer was lost runs twice.

A command that ran out of time may still have run. A call then goes like this:

| Step | What the caller gets | If the command did run |
|-------|----------------------|------------------------|
| Rate limit | 503 `unavailable`, the handler does not run | the call is counted, and counted again when it is repeated |
| Claiming an `idempotency_key` | 503 `unavailable`, the handler does not run | the worker releases the key as soon as Redis answers again; until then a repeat is told that the call is in progress |
| Storing the Result of a keyed action | its Result, because the action ran | nothing changes. If it did not run, a repeat within the hour is refused with "in progress", and gets the Result once Redis answers this worker again. A worker keeps up to 1,000 of them, 32 MB in all; for a Result past that, the key stays taken for the hour and a repeat is told that the action may have run |
| once-Cap | refused | the Cap is used up; mint a new one |

A push that ran out of time may also run later. See [What a push promises](#what-a-push-promises).

## What waits meanwhile

While one action waits for Redis, the worker goes on with the others. On an event loop the rate limit,
the idempotency key and the once-Cap of an action are checked in a thread, 32 at a time per process.
The entries of `attach_intent_log` and `attach_intent_sync` are written there too.
Only the stores in memory run on the loop; `FileStateStore` and a store of your own get a thread too.
A cancelled call still ends its store call, then frees its key. If the cancel comes while a once-Cap is being
spent, the Cap is used up and the action does not run: the visitor needs a new one.

More calls wait in line for a thread. Set `max_in_flight` to bound them: a call beyond it gets
`rate_limited` at once, and does not count against the visitor's rate limit. A refused call is logged
too, so with an intent log or intent sync its answer waits for that entry. These
entries have 4 threads of their own: many refused calls wait for each other, not the good calls for them.
For the entry of a guest or of a refused call, `auth_resolver` can run in that thread.

The tickets and limits of `/push`, `/ws`, `/rtc/ice` and `/sfu/token` are checked in threads of their own:
32 for requests and 32 for streams and sockets that are open already. An open one checks its ticket
before every item, so a push to 1,000 readers is 1,000 checks, 32 at a time. New connections do not wait for them.
Your topic policy and your sinks for security events can run in these threads.

These still wait on the event loop: WebRTC rooms, MCP sessions, both with their tickets, and what an async
handler itself reads or paints. The refresh after it runs in a thread.

## A wrong setting is not an outage

When a Redis URL is set and cannot be used (not a Redis URL, an unknown option, the redis
package is missing), building the store raises an error that names the setting. It never uses
memory instead. The error does not show the URL, because that can hold the password.

## ResilientRedis

```python
from ux_channel.redis_extra.resilience import ResilientRedis, RedisUnavailable

rr = ResilientRedis(url, soft_fail=True, cooldown_s=2, max_failures=3)
rr.execute(lambda r: r.ping(), default=False)
```

| Behavior | Default |
|----------|---------|
| Connection error | count failure, clear client |
| ≥ max_failures | circuit open for `cooldown_s` |
| soft_fail | return `default` instead of raise |
| Log | one warning `Redis is down` when an outage starts, one `Redis is back` when it is over: calls and the listener both work again. After a failed call that takes the next call, so on a quiet app the second line comes late |
| WebRTC signals of other workers | the listener subscribes again, with the same two log lines |
| Intent log | falls back to process-local buffer |
| Intent sync publish | returns 0, local handlers still fire |
| Push publish | local queues still receive; other workers miss it. The log says `Redis is down` once, and `push publish failed topic=...` for each push that a slow Redis did not take |
| Push subscribe | joins other workers' pushes when Redis is back |

Redis pub/sub keeps nothing: pushes of other workers during the outage are lost, and
no reader is told. Load the page's state again if it must be exact.

On an event loop a push does not wait for Redis. One thread per process sends the
pushes in order, so `publish` returns the number of readers in this process there, and
off the loop the number that Redis reports. While Redis hangs, up to 10,000 pushes
wait; more are dropped and logged. Off the loop a push waits at most 10 seconds.

When the app shuts down, also after SIGTERM or for `uvicorn --reload`, the waiting pushes get 2 seconds
and the threads end. The Channel's WebRTC store closes too; a Redis client that you passed in stays open.
`mount_channel` adds this to the app's lifespan, after your own shutdown code. If several apps mount one
registry, the last one that shuts down does it.

An app mounted inside another app does not start or stop by itself: FastAPI and Starlette run only the
lifespan of the outer one. Run the inner one there:

```python
@asynccontextmanager
async def lifespan(outer):
    async with inner.router.lifespan_context(inner):
        yield

outer = FastAPI(lifespan=lifespan)
outer.mount("/shop", inner)
```

Without it nothing closes, and what the start checks (regions, audit, a shared `redis_prefix`) is checked
at the first action.

A forked worker (`gunicorn --preload`) starts its own threads for push, intent sync and WebRTC, and the
parent sends what was waiting there. Intent sync adds the process id to `worker_id` in the child.

## What a push promises

A push carries a state, not an event: the newest one counts.

- On one topic, a reader never gets a push of a worker after a newer push of that same worker. One
  that a stalled Redis runs late is dropped, and logged at debug level as `push dropped topic=...`.
  Pushes of different workers have no fixed order.
- If pushes on one topic refresh different regions, a dropped one leaves its region old until that
  region's next push. Refresh such regions together, or give each its own topic.
- A push arrives at most once, and it can be lost: while Redis is down, while the reader is
  disconnected, or when it comes late. Keep an event that must not be lost, such as an order, in your
  own store, and push the state that contains it.
- `publish` off the loop reports a push that is still waiting after 10 seconds as failed, and does not
  send it. One that was already on its way to Redis may still arrive, so trying again can bring it twice;
  the log line then says `it may still arrive`.

## Health

```python
log = RedisIntentLog(url)
assert log.healthy()  # ping via ResilientRedis
```
