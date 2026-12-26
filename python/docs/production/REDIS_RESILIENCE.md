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

A push that ran out of time may also run later: after a stall an older push can arrive after a newer one,
and the page shows the older state until the next push.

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
| WebRTC signals of other workers | the listener subscribes again, with a warning in the log |
| Intent log | falls back to process-local buffer |
| Intent sync publish | returns 0, local handlers still fire |
| Push publish | local queues still receive; other workers miss it, logged as `push publish failed topic=...` |
| Push subscribe | joins other workers' pushes when Redis is back |

Redis pub/sub keeps nothing: pushes of other workers during the outage are lost, and
no reader is told. Load the page's state again if it must be exact.

On an event loop a push does not wait for Redis. One thread per process sends the
pushes in order, so `publish` returns the number of readers in this process there, and
off the loop the number that Redis reports. While Redis hangs, up to 10,000 pushes
wait; more are dropped and logged. Off the loop a push waits at most 10 seconds. At exit the
waiting ones get 2 seconds, but not when a signal ends the process, as uvicorn does after
SIGTERM. Push only after a server forked its workers: the thread does not exist in the child.

## Health

```python
log = RedisIntentLog(url)
assert log.healthy()  # ping via ResilientRedis
```
