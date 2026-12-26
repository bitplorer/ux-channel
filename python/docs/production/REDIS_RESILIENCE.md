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
| Push publish | local queues still receive |
| Push subscribe | joins other workers' pushes when Redis is back |

Redis pub/sub keeps nothing: pushes of other workers during the outage are lost, and
no reader is told. Load the page's state again if it must be exact.

## Health

```python
log = RedisIntentLog(url)
assert log.healthy()  # ping via ResilientRedis
```
