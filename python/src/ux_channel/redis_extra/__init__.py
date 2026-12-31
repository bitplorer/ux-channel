"""Redis backends for multi-worker production."""
from __future__ import annotations

import asyncio
import atexit
import json
import logging
import queue as queues
import sys
import threading
import time
import uuid
import weakref
from concurrent.futures import Future
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from ux_channel._version import INSTALL
from ux_channel.host.idempotency import IdempotencyCapacityError, caller_limit
from ux_channel.host.stores import TtlFor, dump_value
from ux_channel.protocol import serde as _serde
from ux_channel.redis_extra.resilience import run_in_forked_child
from ux_channel.security.limits import log_text
from ux_channel.security.ratelimit import RateLimiter
from ux_channel.transport.push import deliver, subscriber_loop

logger = logging.getLogger("ux_channel.redis")


def _client(url: str | Any):
    """A client for *url*, not connected yet. A setting that cannot work is an error here."""
    if not isinstance(url, str):
        return url
    try:
        import redis  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "redis_url= / ChannelConfig.redis_url / REDIS_URL is set, but the redis package "
            f"is missing: {INSTALL.format('redis')}"
        ) from exc
    try:
        # A raw / ? or # ends the host part, and redis-py takes the password for the host or port.
        parts = urlsplit(url)
        if "@" in parts.path + parts.query + parts.fragment:
            raise ValueError
        # A Redis that hangs must not hang the worker. The URL can say otherwise: ?socket_timeout=10
        client = redis.Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2
        )
        # Does not connect. Without it an unknown option looks like an outage later.
        client.connection_pool.connection_class(**client.connection_pool.connection_kwargs)
        return client
    except Exception as exc:
        kind = type(exc).__name__
    # Not inside the except: the text of redis-py can quote the password, and a traceback shows it.
    raise ValueError(
        f"redis_url= / ChannelConfig.redis_url / REDIS_URL is not a usable Redis URL ({kind}). "
        "Check scheme, host, port and options; write special characters in the password as %XX"
    )


# The rule of MemoryRateLimiter on the clock of Redis. One number per key: the
# microsecond at which its bucket is full again. The wait, or 0 when it fits.
_RATE_LUA = """
local t = redis.call('TIME')
local now = t[1] * 1000000 + t[2]
local per_token = 60000000 / ARGV[1]
local full_at = math.max(tonumber(redis.call('GET', KEYS[1]) or 0), now) + ARGV[3] * per_token
local wait = full_at - now - ARGV[2] * per_token
if wait >= 1 then return math.ceil(wait) end -- less is a rounding error
redis.call('SET', KEYS[1], string.format('%.0f', full_at), 'PX', math.ceil((full_at - now) / 1000))
return 0
"""


class RedisRateLimiter(RateLimiter):
    """Token buckets that all workers share. A key expires when its bucket is full."""

    def __init__(
        self,
        redis_url: str | Any,
        *,
        rate_per_minute: float,
        burst: float,
        prefix: str = "uidch:rl:",
    ):
        super().__init__(rate_per_minute=rate_per_minute, burst=burst)
        self.r = _client(redis_url)
        self.prefix = prefix

    def wait(self, key: str, *, cost: float = 1.0) -> float:
        args = (self.rate_per_sec * 60, self.burst, cost)
        return self.r.eval(_RATE_LUA, 1, f"{self.prefix}{key}", *args) / 1_000_000


class RedisNonceStore:
    def __init__(self, redis_url: str | Any, *, prefix: str = "uidch:nonce:"):
        self.r = _client(redis_url)
        self.prefix = prefix

    def use_once(self, key: str, *, ttl_s: float = 3600) -> bool:
        rkey = f"{self.prefix}{key}"
        try:
            # SET NX EX — atomic consume. Connection/store failure refuses
            # (fail closed) rather than allowing a once-cap replay.
            ok = self.r.set(rkey, "1", nx=True, ex=int(ttl_s))
            return bool(ok)
        except Exception:
            return False


# In-flight reservation. Not a stored Result. ``get`` hides it.
# The token is appended so compare-and-delete / compare-and-set need no JSON parser.
_PENDING_PREFIX = "uxidem:v1:pending:"

# SET NX reserves. The ZSET score is the expiry second. Sweep with
# ZREMRANGEBYSCORE before counting. No per-member EXISTS.
_IDEM_CLAIM_LUA = """
local key = KEYS[1]
local index = KEYS[2]
local payload = ARGV[1]
local ttl = tonumber(ARGV[2])
local max_keys = tonumber(ARGV[3])
local pending_prefix = ARGV[4]
local mine = KEYS[3]
local max_mine = tonumber(ARGV[5])
local raw = redis.call('GET', key)
if raw then
  local n = string.len(pending_prefix)
  if string.sub(raw, 1, n) == pending_prefix then
    return {'pending', ''}
  end
  return {'hit', raw}
end
local now_s = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', index, '-inf', now_s)
local count = redis.call('ZCARD', index)
if count >= max_keys then
  return {'full', ''}
end
redis.call('ZREMRANGEBYSCORE', mine, '-inf', now_s)
if redis.call('ZCARD', mine) >= max_mine then
  return {'share', ''}
end
local ok = redis.call('SET', key, payload, 'NX', 'EX', ttl)
if not ok then
  raw = redis.call('GET', key)
  if not raw then
    return {'pending', ''}
  end
  local n = string.len(pending_prefix)
  if string.sub(raw, 1, n) == pending_prefix then
    return {'pending', ''}
  end
  return {'hit', raw}
end
redis.call('ZADD', index, now_s + ttl, key)
redis.call('ZADD', mine, now_s + ttl, key)
redis.call('EXPIRE', mine, math.max(ttl, redis.call('TTL', mine)))
return {'reserved', ''}
"""

# Compare-and-delete. A missing or different token leaves the slot alone.
_IDEM_RELEASE_LUA = """
local key = KEYS[1]
local index = KEYS[2]
local token = ARGV[1]
local pending_prefix = ARGV[2]
if token == '' then
  return 0
end
local raw = redis.call('GET', key)
if not raw then
  return 0
end
if raw ~= (pending_prefix .. token) then
  return 0
end
redis.call('DEL', key)
redis.call('ZREM', index, key)
redis.call('ZREM', KEYS[3], key)
return 1
"""

# Compare-and-set. -1 not owner, -2 lost claim, -3 full, -4 caller's share is
# full, 0 left a finished result alone, 1 wrote.
_IDEM_SET_LUA = """
local key = KEYS[1]
local index = KEYS[2]
local token = ARGV[1]
local payload = ARGV[2]
local ttl = tonumber(ARGV[3])
local max_keys = tonumber(ARGV[4])
local pending_prefix = ARGV[5]
local mine = KEYS[3]
local max_mine = tonumber(ARGV[6])
local function count_it(until_s)
  redis.call('ZADD', index, until_s, key)
  redis.call('ZADD', mine, until_s, key)
  redis.call('EXPIRE', mine, math.max(ttl, redis.call('TTL', mine)))
end
local raw = redis.call('GET', key)
local pending_n = string.len(pending_prefix)
local is_pending = raw
  and string.sub(raw, 1, pending_n) == pending_prefix
if is_pending then
  if token == '' or raw ~= (pending_prefix .. token) then
    return -1
  end
  local now_s = tonumber(redis.call('TIME')[1])
  redis.call('SET', key, payload, 'EX', ttl)
  count_it(now_s + ttl)
  return 1
end
if token ~= '' then
  if raw then
    return 0
  end
  return -2
end
if raw then
  redis.call('SET', key, payload, 'KEEPTTL')
  return 1
end
local now_s = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', index, '-inf', now_s)
local count = redis.call('ZCARD', index)
if count >= max_keys then
  return -3
end
redis.call('ZREMRANGEBYSCORE', mine, '-inf', now_s)
if redis.call('ZCARD', mine) >= max_mine then
  return -4
end
redis.call('SET', key, payload, 'EX', ttl)
count_it(now_s + ttl)
return 1
"""


def _idem_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, str):
        return value
    return str(value)


def _idem_seconds(ttl_s: float) -> int:
    """Whole seconds. Redis EX rejects 0, so a shorter window is one second."""
    seconds = int(ttl_s)
    return seconds if seconds >= 1 else 1


def _idem_index(prefix: str) -> str:
    """Capacity ZSET. Same hash tag as the data key: ``{prefix}``."""
    return "{" + prefix + "}.cap"


def _idem_pair(reply: Any) -> tuple[str, str]:
    if not isinstance(reply, (list, tuple)) or len(reply) < 2:
        raise RuntimeError("idempotency store returned an unexpected reply")
    return _idem_text(reply[0]), _idem_text(reply[1])


def _idem_code(reply: Any) -> int:
    if isinstance(reply, bool):
        return int(reply)
    if isinstance(reply, (bytes, bytearray)):
        reply = reply.decode("utf-8")
    return int(reply)


_MAX_WAITING_BYTES = 32_000_000  # Results that wait for Redis, per store


class RedisIdempotencyStore:
    """Shared idempotency map for workers on one Redis.

    ``claim`` reserves with ``SET NX`` and an in-flight sentinel plus a
    token. ``release`` and ``set`` change that slot only when the token
    matches. ``get`` hides the sentinel. A new key past ``max_keys`` raises
    ``IdempotencyCapacityError`` instead of dropping a live one.

    ``max_keys`` is for the whole prefix; one caller may hold a part of it, see
    ``caller_limit``.

    Residuals. Deploy every worker on this store together: a rolling mix is
    unsafe, because an old worker's ``get`` does not hide the pending
    sentinel and fails when it reads one. Expiry uses Redis ``EX``, which
    has whole-second granularity. A ZSET member whose key was removed
    outside ``release`` stays until its score passes, so the map fails
    closed. ``KEEPTTL`` needs Redis 6 or newer. A failed ``release`` leaves
    the slot pending until its TTL. So does a ``claim`` whose answer is lost, or
    a Result that Redis did not take, when this process ends before Redis answers again.
    """

    def __init__(
        self,
        redis_url: str | Any,
        *,
        prefix: str = "uidch:idem:",
        max_keys: int = 50_000,
        max_per_caller: Optional[int] = None,
    ):
        self.r = _client(redis_url)
        self.prefix = prefix
        self.max_keys = max_keys
        self.max_per_caller = max_per_caller
        self._start_fresh()
        run_in_forked_child(self._start_fresh)

    def _start_fresh(self) -> None:
        # token -> (what to do once Redis answers, the bytes it holds until then).
        # A forked child starts without: the parent repairs its own.
        self._lost: dict[str, tuple[Callable[[], Any], int]] = {}
        self._lost_lock = threading.Lock()
        self._repairer: threading.Thread | None = None

    def _caller_index(self, key: str) -> str:
        return f"{_idem_index(self.prefix)}:{key.partition(':')[0]}"

    def _caller_limit(self, key: str) -> int:
        return caller_limit(key, self.max_keys, self.max_per_caller)

    def _redis_key(self, key: str) -> str:
        # Hash tag matches ``_idem_index`` so the script stays in one slot.
        return "{" + self.prefix + "}" + key

    def get(self, key: str) -> Optional[dict]:
        raw = self.r.get(self._redis_key(key))
        if not raw:
            return None
        text = _idem_text(raw)
        if text.startswith(_PENDING_PREFIX):
            return None
        return _serde.loads(text)

    def claim(
        self, key: str, *, ttl_s: float = 3600
    ) -> tuple[str, Optional[dict[str, Any]], Optional[str]]:
        """Reserve ``key`` before the handler runs.

        Returns ``("hit", result, None)``, ``("pending", None, None)``, or
        ``("reserved", None, token)``. Only that token may release or
        finish the slot.
        """
        token = uuid.uuid4().hex
        try:
            reply = self.r.eval(
                _IDEM_CLAIM_LUA,
                3,
                self._redis_key(key),
                _idem_index(self.prefix),
                self._caller_index(key),
                f"{_PENDING_PREFIX}{token}",
                str(_idem_seconds(ttl_s)),
                str(int(self.max_keys)),
                _PENDING_PREFIX,
                str(self._caller_limit(key)),
            )
        except Exception:
            # Redis may have made the claim, and nobody else knows its token. A broken
            # connection can also deliver it late, so look again for a minute.
            looks = iter(range(60))
            self._later(
                token,
                lambda: not self.release(key, token) and next(looks, None) is not None,
            )
            raise
        status, raw = _idem_pair(reply)
        if status == "reserved":
            return "reserved", None, token
        if status == "pending":
            return "pending", None, None
        if status == "full":
            raise IdempotencyCapacityError(self.max_keys)
        if status == "share":
            raise IdempotencyCapacityError(self._caller_limit(key), one_caller=True)
        if status == "hit":
            body = _serde.loads(raw)
            if not isinstance(body, dict):
                raise RuntimeError("idempotency hit was not an object")
            return "hit", body, None
        raise RuntimeError("idempotency claim returned an unexpected reply")

    def _later(self, token: str, repair: Callable[[], Any], size: int = 0) -> None:
        """Call ``repair`` every second until Redis answers and it returns nothing or False."""
        with self._lost_lock:
            waiting = sum(held for _, held in self._lost.values())
            if token in self._lost or (
                len(self._lost) < 1000 and waiting + size <= _MAX_WAITING_BYTES
            ):
                self._lost[token] = (repair, size)
            else:
                logger.warning("idempotency: too much waits for Redis, a key stays taken until its TTL")
            if self._repairer is None:
                self._repairer = threading.Thread(
                    target=self._repair, name="ux-redis-idem", daemon=True
                )
                self._repairer.start()

    def _repair(self) -> None:
        while True:
            time.sleep(1.0)
            with self._lost_lock:
                lost = list(self._lost.items())
                if not lost:
                    self._repairer = None
                    return
            for token, (repair, _) in lost:
                try:
                    if repair():
                        continue
                except RuntimeError as exc:  # Redis answered: the claim is gone
                    logger.warning("idempotency result not stored: %s", exc)
                except Exception:
                    break  # still down
                with self._lost_lock:
                    del self._lost[token]

    def release(self, key: str, token: str | None = None) -> bool:
        """Drop this call's in-flight reservation; True if there was one.

        A missing or different token does not touch the slot, so a nested
        dispatch cannot release the reservation its parent still owns.
        """
        if not token:
            return False
        reply = self.r.eval(
            _IDEM_RELEASE_LUA,
            3,
            self._redis_key(key),
            _idem_index(self.prefix),
            self._caller_index(key),
            token,
            _PENDING_PREFIX,
        )
        return bool(_idem_code(reply))

    def set(
        self,
        key: str,
        result: dict,
        *,
        ttl_s: float = 3600,
        token: str | None = None,
    ) -> None:
        """Store ``result`` for ``key``.

        A pending claim is overwritten only when ``token`` is the token
        ``claim`` returned. A different token, or a direct ``set`` with no
        token, leaves the pending claim and raises. A token does not
        replace a finished result. ``set`` without a token inserts a
        missing key. On a finished key it replaces the body and keeps the
        existing TTL and capacity score (``KEEPTTL``).

        When Redis fails, this raises and stores the Result of a claim later.
        """
        body = _serde.dumps(result, default=str)
        try:
            self._set(key, body, ttl_s, token)
        except RuntimeError:
            raise
        except Exception:
            if token:
                self._later(
                    token, lambda: self._set(key, body, ttl_s, token), sys.getsizeof(body)
                )
            raise

    def _set(self, key: str, body: Any, ttl_s: float, token: str | None) -> None:
        reply = self.r.eval(
            _IDEM_SET_LUA,
            3,
            self._redis_key(key),
            _idem_index(self.prefix),
            self._caller_index(key),
            token or "",
            body,
            str(_idem_seconds(ttl_s)),
            str(int(self.max_keys)),
            _PENDING_PREFIX,
            str(self._caller_limit(key)),
        )
        code = _idem_code(reply)
        if code in (0, 1):
            return
        if code == -1:
            raise RuntimeError("idempotency set does not own the pending claim")
        if code == -2:
            raise RuntimeError("idempotency set lost its pending claim")
        if code == -3:
            raise IdempotencyCapacityError(self.max_keys)
        if code == -4:
            raise IdempotencyCapacityError(self._caller_limit(key), one_caller=True)
        raise RuntimeError("idempotency set returned an unexpected reply")


class RedisPushBackend:
    """
    Multi-worker push via Redis pub/sub.

    Local subscribers receive messages from a background listener thread
    that redistributes to asyncio queues (best-effort).
    """

    def __init__(
        self,
        redis_url: str | Any,
        *,
        channel_prefix: str = "uidch:push:",
        soft_fail: bool = True,
    ):
        self._url = redis_url
        self._soft_fail = soft_fail
        self.prefix = channel_prefix
        self._local: dict = {}  # topic -> {queue: subscriber loop}
        self._wait_s = 10.0  # a push off the loop waits at most this long
        self._outbound_filter = None
        self._start_fresh()
        self.r = None  # filled on first use
        try:
            self.r = self._rr.client()
        except Exception:
            self.r = None
        run_in_forked_child(self._start_fresh)

    def _start_fresh(self) -> None:
        """What a process has for itself. A forked child gets its own.

        A fork copies no thread, but it copies locks that one held, pushes that the
        parent still sends, and the sender id, under which readers would drop the
        pushes of all but one worker.
        """
        from ux_channel.redis_extra.resilience import ResilientRedis

        self._rr = ResilientRedis(self._url, soft_fail=self._soft_fail)
        self._lock = threading.Lock()
        self._joined = threading.Condition(self._lock)
        self._thread: threading.Thread | None = None
        self._redis_topics: set[str] = set()
        self._unjoined: set[str] = set(self._local)  # wanted here, not subscribed on Redis yet
        self._id = uuid.uuid4().hex
        self._count = 0  # pushes sent, only the publisher thread counts
        self._newest: dict[str, dict[str, int]] = {}  # topic -> {sender: count}
        self._wake_ch = self._ch(f"wake:{self._id}")
        # One wake-up at a time: while Redis hangs, each would hang on a connection of its own.
        self._waking = threading.Lock()
        self._outgoing: queues.Queue = queues.Queue(maxsize=10_000)  # more waits only while Redis hangs
        self._publisher: threading.Thread | None = None
        self._stop = False  # asks the listener to end once there is no reader

    def bind_outbound_filter(self, fn) -> None:
        """Filter messages that arrive on Redis before a local queue sees them."""
        self._outbound_filter = fn

    def _ch(self, topic: str) -> str:
        return f"{self.prefix}{topic}"

    def publish(self, topic: str, payload: dict) -> int:
        """Send to every worker; the pushes of this process keep their order.

        On an event loop this is ``publish_soon``.
        """
        return self._put(topic, payload, soon=subscriber_loop() is not None)

    def publish_soon(self, topic: str, payload: dict) -> int:
        """Do not wait for Redis: return the number of readers in this process. A failure is logged."""
        return self._put(topic, payload, soon=True)

    def _put(self, topic: str, payload: dict, *, soon: bool) -> int:
        data = _serde.dumps(payload, default=str)
        sent: Future = Future()
        try:
            with self._lock:
                if self._publisher is None:
                    # Daemon, so a Redis that hangs does not keep the process; at exit
                    # the last pushes get 2 s.
                    thread = threading.Thread(target=self._send, name="ux-redis-publish", daemon=True)
                    thread.start()
                    self._publisher = thread  # only once it runs: after an error the next push tries again
                    atexit.register(self._flush, 2.0)
                self._outgoing.put_nowait((topic, data, sent))  # with the lock, or the thread may just end
            if not soon:
                # Ends also for a client of the app that has no time limit.
                return sent.result(self._wait_s)
        except (queues.Full, TimeoutError):
            # Taken back if it still waits: a caller that tries again must not send it twice.
            late = "" if sent.cancel() else ", and it may still arrive"
            logger.warning("push publish failed topic=%s: Redis is too slow%s", log_text(topic), late)
            if soon or self._soft_fail:
                return 0
            raise
        with self._lock:
            return len(self._local.get(topic, {}))

    def _send(self) -> None:
        while True:
            topic, data, sent = self._outgoing.get()
            if not sent.set_running_or_notify_cancel():
                continue
            if topic is None:  # from _flush
                with self._lock:
                    ends = self._outgoing.empty()
                    if ends:
                        self._publisher = None
                sent.set_result(0)
                if ends:
                    return
                continue
            try:
                sent.set_result(self._publish(topic, data))
            except Exception as exc:
                logger.warning("push publish failed topic=%s: %s", log_text(topic), exc)
                sent.set_exception(exc)

    def _flush(self, timeout: float) -> None:
        """Send what waits, and end the publisher thread."""
        sent: Future = Future()
        try:
            with self._lock:
                if self._publisher is None:
                    return
                self._outgoing.put_nowait((None, None, sent))
            sent.result(timeout)
        except (queues.Full, TimeoutError):
            # The end marker stands in for the push that is being sent.
            logger.warning("push: Redis did not take the last pushes before exit: %s", self._outgoing.qsize())

    def close(self, timeout: float = 2.0) -> None:
        """Send the waiting pushes, for at most *timeout* seconds, and end the threads.

        The listener ends within about a second, or once the last reader of this
        process has left. The next push or reader starts the threads again.
        """
        with self._lock:
            self._stop = self._thread is not None
        self._flush(timeout)
        with self._lock:
            if self._publisher is None:  # else it still sends, and needs its time at exit
                atexit.unregister(self._flush)

    def _is_newer(self, topic: str, sender: str, count: int) -> bool:
        """False for a push that a stalled Redis ran late, or that readers here already got.

        Call with the lock held, for a topic with readers. The numbers outlive the
        last reader: people reload a page that seems stuck.
        """
        newest = self._newest[topic] = self._newest.pop(topic, {})
        if len(self._newest) > 4096:
            del self._newest[next(iter(self._newest))]
        last = newest.pop(sender, 0)
        newest[sender] = max(last, count)
        if len(newest) > 64:  # each restart is a new sender; forget the quietest
            del newest[next(iter(newest))]
        if count <= last:
            logger.debug("push dropped topic=%s sender=%s: number %s after %s", log_text(topic), sender, count, last)
        return count > last

    def _publish(self, topic: str, data: Any) -> int:
        self._count += 1
        message = f'["{self._id}",{self._count},{data}]'
        n = self._rr.execute(lambda r: int(r.publish(self._ch(topic), message) or 0), default=None)
        with self._lock:
            subs = list(self._local.get(topic, {}).items())
            listener_alive = self._thread is not None and self._thread.is_alive()
            # This process is subscribed on Redis, so the listener echoes the
            # publish back. A second local put would deliver the push twice.
            echo = (
                topic in self._redis_topics
                and listener_alive
                and int(n or 0) > 0
            )
            newer = not echo and bool(subs) and self._is_newer(topic, self._id, self._count)
        if echo:
            return int(n)
        if newer:
            payload = _serde.loads(data)  # as it was when publish was called
            for q, loop in subs:
                deliver(loop, q, payload)
        return int(n) if n else len(subs)

    def subscribe_local(self, topic: str, queue):
        """Register *queue*, and wait until Redis sends *topic* to this process.

        On an event loop this does not wait: it returns a future to await
        before the client is told that it is subscribed.
        """
        loop = subscriber_loop()
        with self._lock:
            self._local.setdefault(topic, {})[queue] = loop
            self._stop = False
            if topic in self._redis_topics:
                return None
            self._unjoined.add(topic)
            if self._thread is None:
                thread = threading.Thread(target=self._listen, name="ux-redis-push", daemon=True)
                thread.start()
                self._thread = thread
        if loop is None:
            try:
                self._join(topic)
            except Exception:
                self.unsubscribe_local(topic, queue)
                raise
            return None

        def drop_if_unjoined(joined) -> None:
            if joined.cancelled() or joined.exception():
                self.unsubscribe_local(topic, queue)

        done: Future = Future()

        def join() -> None:
            error = None
            try:
                self._join(topic, done.cancelled)
            except Exception as exc:
                error = exc
            if not done.set_running_or_notify_cancel():
                return
            if error:
                done.set_exception(error)
            else:
                done.set_result(None)

        # Daemon, not an executor: a process that stops must not wait for a Redis that hangs.
        threading.Thread(target=join, name="ux-redis-join", daemon=True).start()
        joined = asyncio.wrap_future(done, loop=loop)
        joined.add_done_callback(drop_if_unjoined)
        return joined

    def _join(self, topic: str, given_up=lambda: False) -> None:
        while not self._waking.acquire(timeout=1.0):
            if given_up():  # clients that reconnect while Redis hangs must not pile up threads
                return
        try:
            if topic in self._redis_topics:
                return
            # Ends the listener's wait, so it joins the topic now.
            woken = self._rr.execute(lambda r: r.publish(self._wake_ch, "null"), default=None)
        finally:
            self._waking.release()
        if woken is not None:  # None: Redis is down, and the listener joins when it is back
            with self._joined:
                # Longer than the listener's 1 s pause before it reconnects.
                self._joined.wait_for(lambda: topic in self._redis_topics, timeout=5.0)

    def unsubscribe_local(self, topic: str, queue):
        with self._lock:
            if topic in self._local:
                self._local[topic].pop(queue, None)
                if not self._local[topic]:
                    del self._local[topic]

    def _listen(self) -> None:
        # Only this thread touches the PubSub. redis-py reconnects inside a call,
        # and two threads must not do that on one connection.
        pubsub = None
        asked: set[str] = set()  # SUBSCRIBE sent; joined once Redis confirms it
        while True:
            with self._lock:
                stop = self._stop and not self._local
                if stop:
                    self._thread = None
                    self._redis_topics.clear()
                    self._unjoined.clear()
            if stop:
                if pubsub is not None:
                    pubsub.close()
                return
            try:
                if pubsub is None:
                    pubsub = self._rr.client().pubsub()
                    pubsub.subscribe(self._wake_ch)
                with self._lock:
                    topics = list(self._unjoined)
                if topics:
                    pubsub.subscribe(*map(self._ch, topics))
                    asked.update(topics)
                    with self._lock:
                        self._unjoined.difference_update(topics)
                msg = pubsub.get_message(timeout=1.0)
                if msg:  # the first is Redis confirming the subscription
                    self._rr.works()
            except Exception as exc:
                self._rr.failed(exc)
                pubsub = None
                with self._lock:
                    self._unjoined |= asked
                    self._redis_topics.clear()
                time.sleep(1.0)
                continue
            if not msg or msg.get("type") not in ("message", "subscribe"):
                continue
            try:
                ch = msg.get("channel")
                if isinstance(ch, bytes):
                    ch = ch.decode()
                topic = ch[len(self.prefix):] if ch and ch.startswith(self.prefix) else ch
                if msg["type"] == "subscribe":
                    if topic in asked:
                        with self._joined:
                            self._redis_topics.add(topic)
                            self._joined.notify_all()
                    continue
                data = _serde.loads(msg["data"])
                with self._lock:
                    subs = list(self._local.get(topic, {}).items())
                    if isinstance(data, list):  # a bare dict has no sender, it always counts
                        sender, count, data = data
                        if subs and not self._is_newer(topic, sender, count):
                            continue
                filt = self._outbound_filter
                if callable(filt):
                    data = filt(data)
                for q, loop in subs:
                    deliver(loop, q, data)
            except Exception:
                pass


def RedisPushBus(redis_url: str | Any, **kwargs):
    from ux_channel.transport.push import PushBus
    return PushBus(RedisPushBackend(redis_url, **kwargs))


__all__ = [
    "RedisRateLimiter",
    "RedisNonceStore",
    "RedisIdempotencyStore",
    "RedisPushBackend",
    "RedisPushBus",
    "RedisIntentLog"]


_WRITE_TRIES = 16


class RedisStateStore:
    """
    Multi-worker region state (JSON values).

    ::

        ch = Channel.boot(app, redis_url=os.environ["REDIS_URL"])
        # ch.state is RedisStateStore when redis available
    """

    def __init__(self, redis_url: str | Any, *, prefix: str = "uidch:state:", default_ttl_s: int = 0):
        self.r = _client(redis_url)
        self.prefix = prefix
        self.default_ttl_s = int(default_ttl_s or 0)

    def _k(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def get(self, key: str, default: Any = None) -> Any:
        import copy

        raw = self.r.get(self._k(key))
        if raw is None:
            return copy.deepcopy(default)
        return json.loads(raw)

    def _ex(self, ttl_s: float | None) -> int | None:
        """``EX`` of one ``SET``: Redis takes whole seconds from 1, None = never."""
        if ttl_s is None:
            return self.default_ttl_s if self.default_ttl_s > 0 else None
        return max(1, int(ttl_s))

    def set(self, key: str, value: Any, *, ttl_s: float | None = None) -> None:
        self.r.set(self._k(key), dump_value(key, value), ex=self._ex(ttl_s))

    def delete(self, key: str) -> None:
        self.r.delete(self._k(key))

    def set_if_absent(self, key: str, value: Any, *, ttl_s: float) -> bool:
        """``SET NX EX``: write *key* expiring in ``ttl_s`` only if absent. Atomic."""
        payload = dump_value(key, value)
        return bool(self.r.set(self._k(key), payload, nx=True, ex=self._ex(ttl_s)))

    def patch(self, key: str, updates: dict, *, default: Any = None) -> Any:
        """Merge under WATCH/MULTI (retry). Safer than bare get→set."""
        return self.update(
            key,
            lambda base: {**(base if isinstance(base, dict) else {}), **dict(updates)},
            default=default if default is not None else {},
        )

    def update(self, key: str, mutator: Any, *, default: Any = None) -> Any:
        return self.change(key, mutator, default=default)

    def merge(self, key: str, updates: dict, *, default: Any = None) -> Any:
        return self.patch(key, updates, default=default)


    def edit(self, key: str, *, default: Any = None):
        """
        Sync/async context manager (same ``EditSlot`` as memory).

        CAS is content-based: commit fails with ``StateConflict`` if the Redis
        value changed since enter. ``async with`` uses the same path (sync
        Redis client); await only yields the event loop between enter/exit.
        """
        import copy

        from ux_channel.host.stores import EditSlot, StateConflict

        k = self._k(key)
        expected = self.r.get(k)
        value = copy.deepcopy(default) if expected is None else json.loads(expected)

        store = self

        class _Backend:
            def _cas_set(self, _key: str, _ver: int, new_value: Any) -> None:
                def step(raw: Any) -> Any:
                    if raw != expected:
                        raise StateConflict(
                            f"redis state key {key!r} changed during edit; retry"
                        )
                    return new_value

                store._write_from(key, step)

            async def _acas_set(self, _key: str, _ver: int, new_value: Any) -> None:
                # Redis client is sync; run CAS off the event loop if possible.
                import asyncio

                loop = asyncio.get_event_loop()
                await loop.run_in_executor(None, lambda: self._cas_set(_key, _ver, new_value))

        return EditSlot(key=key, value=value, _store=_Backend(), _version=0, _default=default)


    def change(self, key: str, mutator: Any, *, default: Any = None, ttl_s: TtlFor = None) -> Any:
        """
        Optimistic lock RMW via Redis WATCH/MULTI.

        ``mutator`` runs again when another writer got in first. After
        ``_WRITE_TRIES`` lost races it raises ``StateConflict`` and writes nothing.

        For very hot keys prefer a Lua script in the app; this covers common drafts.
        """
        import copy

        def step(raw: Any) -> Any:
            return mutator(copy.deepcopy(default) if raw is None else json.loads(raw))

        return json.loads(self._write_from(key, step, ttl_s))

    def _write_from(self, key: str, step: Any, ttl_s: TtlFor = None) -> str:
        """Write ``step(raw value)`` only if *key* did not change since the read; the text written.

        A connection that breaks raises redis's own error and is never retried:
        the write may already be done.
        """
        import random
        import sys
        import time

        from redis.exceptions import WatchError

        from ux_channel.host.stores import StateConflict

        k = self._k(key)
        handling = sys.exception()  # an error the caller is handling, usually None
        # WATCH holds for one connection, so the read and the write share the
        # pipeline's. ``Redis.watch()`` on the client watches nothing.
        with self.r.pipeline(True) as pipe:
            for attempt in range(_WRITE_TRIES):
                try:
                    pipe.watch(k)
                    new = step(pipe.get(k))
                    payload = dump_value(key, new)
                    ex = self._ex(ttl_s(new) if callable(ttl_s) else ttl_s)
                    pipe.multi()
                    pipe.set(k, payload, ex=ex)
                    pipe.execute()
                    return payload
                except WatchError as exc:
                    # redis-py also raises WatchError while handling a broken connection.
                    if exc.__context__ is not handling:
                        raise exc.__context__
                    time.sleep(random.uniform(0, 0.001 * (attempt + 1)))
        raise StateConflict(
            f"redis state key {key!r} kept changing: {_WRITE_TRIES} tries, nothing written"
        )

    def incr(self, key: str, delta: float = 1, *, default: float = 0) -> float:
        def _mut(cur: Any) -> Any:
            base = default if cur is None else cur
            try:
                nxt = float(base) + float(delta)
            except (TypeError, ValueError) as exc:
                raise TypeError(
                    f"RedisStateStore.incr expects numeric at {key!r}"
                ) from exc
            if isinstance(base, int) and isinstance(delta, int) and not isinstance(delta, bool):
                return int(base) + int(delta)
            return nxt

        return self.update(key, _mut, default=default)


# WebRTC multi-worker signaling


# Compare-and-delete one peer. KEYS: peers hash, inbox list.
# ARGV: peer id, conn id. Optional whitespace around the JSON colon so both
# compact and spaced engines match. Returns 1 when this conn deleted the peer.
_LEAVE_IF_CONN_LUA = """
local key = KEYS[1]
local inbox = KEYS[2]
local peer = ARGV[1]
local conn = ARGV[2]
local raw = redis.call('HGET', key, peer)
if not raw then
  return 0
end
local found = string.match(raw, '"conn_id"%s*:%s*"([^"]*)"')
if found ~= conn then
  return 0
end
redis.call('HDEL', key, peer)
redis.call('DEL', inbox)
return 1
"""


def _rtc_listen(
    store_ref: Callable[[], Any], stopped: threading.Event, client: Any, pattern: str
) -> None:
    """Feed a RedisRtcStore from pub/sub until it is closed or nobody holds it any more."""
    down = False
    while True:
        try:
            with client.pubsub() as pub:
                # pattern subscribe all fan channels
                pub.psubscribe(pattern)
                while True:
                    store = None  # do not keep it alive while waiting
                    # Not listen(): a quiet socket_timeout would end that.
                    msg = pub.get_message(timeout=1.0)
                    store = store_ref()
                    if store is None or stopped.is_set():
                        return
                    if msg and down:  # the first is Redis confirming the subscription
                        down = False
                        logger.warning("Redis is back: WebRTC rooms")
                    store._fan_in(msg)
        except Exception as exc:
            store = store_ref()
            if store is None or stopped.is_set():
                return
            store = None
            if not down:
                down = True
                logger.warning("Redis is down: WebRTC rooms miss signals of other workers: %s", exc)
            time.sleep(1.0)


class RedisRtcStore:
    """
    Shared WebRTC signaling store for multi-worker deploys.

    Layout (TTL via EXPIRE on keys)::

        uidch:rtc:seq:{room}          → last signal id
        uidch:rtc:peers:{room}        → HASH peer_id → JSON {name, last_seen}
        uidch:rtc:inbox:{room}:{peer} → LIST JSON signals (capped)
        uidch:rtc:publisher:{room}    → "peer ticket-id" of the WHIP publisher
        pubsub uidch:rtc:fan:{room}:{peer} → live WS fanout across workers

    Needs the extra ``redis``. Set ``REDIS_URL`` /
    ``ChannelConfig.redis_url``. Enable with ``webrtc_use_redis=True`` (default
    when redis_url is set).
    """

    def __init__(
        self,
        redis_url: str | Any,
        *,
        peer_ttl_s: float = 30.0,
        signal_ttl_s: float = 60.0,
        max_peers: int = 8,
        prefix: str = "uidch:rtc:",
        inbox_max: int = 200,
    ):
        self.r = _client(redis_url)
        self.peer_ttl_s = peer_ttl_s
        self.signal_ttl_s = signal_ttl_s
        self.max_peers = max_peers
        self.prefix = prefix
        self.inbox_max = inbox_max
        # local WS queues still process-local; redis pubsub bridges workers
        self._subs: dict[str, dict[str, list]] = {}
        self._own_client = isinstance(redis_url, str)
        self._start_fresh()
        run_in_forked_child(self._start_fresh)

    def _start_fresh(self) -> None:
        self._lock = threading.RLock()
        self._listen()

    def _listen(self) -> None:
        # An event for each listener: one that is still ending must not go on with the next.
        self._stopped = threading.Event()
        self._pubsub_thread = threading.Thread(
            target=_rtc_listen,
            args=(weakref.ref(self), self._stopped, self.r, f"{self.prefix}fan:*"),
            name="ux-redis-rtc",
            daemon=True,
        )
        self._pubsub_thread.start()

    def _pk(self, room: str) -> str:
        return f"{self.prefix}peers:{room}"

    def _ik(self, room: str, peer: str) -> str:
        return f"{self.prefix}inbox:{room}:{peer}"

    def claim_publisher(self, room: str, peer_id: str, ticket_id: str = "") -> bool:
        """Take or keep the room's one WHIP publisher slot for ``peer_ttl_s``."""
        key = f"{self.prefix}publisher:{room}"

        def take(pipe: Any) -> bool:
            held = pipe.get(key)
            pipe.multi()
            mine = not held or held.partition(" ")[0] == peer_id
            if mine:
                pipe.set(key, f"{peer_id} {ticket_id}", px=int(self.peer_ttl_s * 1000))
            return mine

        return self.r.transaction(take, key, value_from_callable=True)

    def publisher(self, room: str) -> tuple[str, str] | None:
        """``(peer id, ticket id)`` of the room's publisher."""
        held = self.r.get(f"{self.prefix}publisher:{room}")
        return tuple(held.split(" ", 1)) if held else None

    def release_publisher(self, room: str, held: tuple[str, str]) -> bool:
        """Free the slot if ``held`` still has it, under that same ticket."""
        key = f"{self.prefix}publisher:{room}"

        def drop(pipe: Any) -> bool:
            same = pipe.get(key) == " ".join(held)
            pipe.multi()
            if same:
                pipe.delete(key)
            return same

        return self.r.transaction(drop, key, value_from_callable=True)

    def _fan_ch(self, room: str, peer: str) -> str:
        return f"{self.prefix}fan:{room}:{peer}"

    def close(self) -> None:
        """End the listener, and the client if it was made here from a URL.

        The next ``subscribe`` starts them again.
        """
        self._stopped.set()
        if self._own_client:
            self.r.close()

    def _fan_in(self, msg: Any) -> None:
        if msg is None or msg.get("type") not in ("pmessage", "message"):
            return
        try:
            data = _serde.loads(msg["data"])
            room = data.get("room") or ""
            peer = data.get("to") or data.get("peer") or ""
        except Exception:
            return
        with self._lock:
            for q in list((self._subs.get(room) or {}).get(peer) or []):
                try:
                    q.put_nowait(data.get("message") or data)
                except Exception:
                    pass

    def _roster(self, room: str) -> list[dict[str, str]]:
        import json

        raw = self.r.hgetall(self._pk(room)) or {}
        out = []
        for pid, blob in raw.items():
            try:
                rec = _serde.loads(blob)
                out.append({"id": pid, "name": str(rec.get("name") or "")})
            except Exception:
                out.append({"id": pid, "name": ""})
        out.sort(key=lambda x: x["id"])
        return out

    def _join(self, room: str, peer_id: str, name: str, conn_id: str | None) -> None:
        """Drop expired peers and write this one. Starts over if another worker writes the room."""
        import time

        key = self._pk(room)

        def write(pipe: Any) -> None:
            now, live, gone = time.time(), {}, []
            for pid, blob in pipe.hgetall(key).items():
                try:
                    rec = _serde.loads(blob)
                    expired = now - float(rec.get("last_seen") or 0) > self.peer_ttl_s
                except Exception:
                    expired = True
                if expired:
                    gone.append(pid)
                else:
                    live[pid] = rec
            if peer_id not in live and len(live) >= self.max_peers:
                from ux_channel.realtime.webrtc import RoomFull

                raise RoomFull(f"room full (max {self.max_peers} peers)")
            prev = live.get(peer_id, {})
            rec = {
                "name": (name or prev.get("name") or "")[:64],
                "last_seen": now,
                "conn_id": conn_id if conn_id is not None else prev.get("conn_id") or "",
            }
            pipe.multi()
            if gone:
                pipe.hdel(key, *gone)
            pipe.hset(key, peer_id, _serde.dumps(rec))
            pipe.expire(key, max(1, int(self.peer_ttl_s * 3)))

        self.r.transaction(write, key)

    def inbox(self, room: str, peer_id: str, since: int = 0) -> list[dict[str, Any]]:
        """Signals to ``peer_id`` after ``since``, in the order of their ids."""
        out = []
        for blob in self.r.lrange(self._ik(room, peer_id), 0, -1) or []:
            try:
                s = _serde.loads(blob)
            except Exception:
                continue
            if int(s.get("id") or 0) > int(since):
                out.append(
                    {
                        "id": s["id"],
                        "from": s.get("from"),
                        "kind": s.get("kind"),
                        "payload": s.get("payload"),
                    }
                )
        out.sort(key=lambda x: x["id"])
        return out

    def poll(
        self,
        room: str,
        peer_id: str,
        *,
        name: str = "",
        since: int = 0,
        conn_id: str | None = None,
    ) -> dict[str, Any]:
        import time

        from ux_channel.realtime.webrtc import rtc_name

        room, peer_id = rtc_name(room or "default"), rtc_name(peer_id)
        self._join(room, peer_id, name, conn_id)
        roster = self._roster(room)
        inbox = self.inbox(room, peer_id, since)
        # publish roster to others (best-effort)
        for p in roster:
            if p["id"] != peer_id:
                self._publish(
                    room,
                    p["id"],
                    {"type": "roster", "peers": roster, "room": room, "to": p["id"]},
                )
        return {
            "ok": True,
            "room": room,
            "peer": peer_id,
            "peers": roster,
            "signals": inbox,
            "server_time": time.time(),
        }

    def signal(
        self,
        room: str,
        *,
        from_peer: str,
        to_peer: str,
        kind: str,
        payload: Any,
    ) -> dict[str, Any]:
        import time

        from ux_channel.realtime.webrtc import RtcInputError, rtc_name, validate_signal_payload

        room = rtc_name(room or "default")
        from_peer, to_peer = rtc_name(from_peer), rtc_name(to_peer)
        kind = (kind or "").lower().strip()
        if kind not in ("offer", "answer", "ice", "ice-done"):
            raise RtcInputError("kind must be offer|answer|ice|ice-done")
        payload = validate_signal_payload(kind, payload)
        ik = self._ik(room, to_peer)
        seq = f"{self.prefix}seq:{room}"
        ttl = int(self.signal_ttl_s * 2)

        def push(pipe: Any) -> int:
            # The id is written with the signal, so ids rise within an inbox: a poller that
            # has seen a higher one never misses this signal. Not below the clock: Redis may
            # come back without the last ids, and open pages skip the ones they have seen.
            sid = max(int(pipe.get(seq) or 0) + 1, int(time.time() * 1000))
            rec = {
                "id": sid,
                "from": from_peer,
                "kind": kind,
                "payload": payload,
                "ts": time.time(),
            }
            pipe.multi()
            pipe.set(seq, sid, ex=ttl)
            pipe.rpush(ik, _serde.dumps(rec, default=str))
            pipe.ltrim(ik, -self.inbox_max, -1)
            pipe.expire(ik, ttl)
            return sid

        sid = self.r.transaction(push, ik, seq, value_from_callable=True)
        msg = {
            "type": "signal",
            "id": sid,
            "from": from_peer,
            "kind": kind,
            "payload": payload,
            "room": room,
            "to": to_peer,
        }
        self._publish(room, to_peer, msg)
        # local fanout
        with self._lock:
            for q in list((self._subs.get(room) or {}).get(to_peer) or []):
                try:
                    q.put_nowait(msg)
                except Exception:
                    pass
        return {"ok": True, "id": sid}

    def _conn_still_here(self, raw: Any, conn_id: str) -> bool:
        if not raw:
            return False
        try:
            rec = _serde.loads(raw)
        except Exception:
            return False
        return str(rec.get("conn_id") or "") == conn_id

    def _leave_if_conn(self, key: str, peer_id: str, conn_id: str, inbox: str) -> bool:
        """Delete the peer only when its stored conn_id is still ``conn_id``.

        The Lua script is atomic. If ``EVAL`` is unavailable, ``WATCH`` /
        ``MULTI`` retries the compare-and-delete. A changed key aborts the
        transaction.

        Known residual: after eight aborted watches the fallback gives up,
        reports stale, and does not delete. The peer stays in the room until
        its TTL. A busy room can outrun this fallback. The Lua path does not
        have that limit.
        """
        try:
            deleted = self.r.eval(
                _LEAVE_IF_CONN_LUA, 2, key, inbox, peer_id, conn_id
            )
            return int(deleted) == 1
        except Exception:
            pass
        # redis is an optional extra; this module already loads it lazily.
        from redis.exceptions import WatchError

        for _attempt in range(8):
            pipe = self.r.pipeline()
            try:
                pipe.watch(key)
                raw = self.r.hget(key, peer_id)
                if not self._conn_still_here(raw, conn_id):
                    pipe.unwatch()
                    return False
                # The first read can return a value a replace has already
                # overwritten. Confirm before the transaction.
                again = self.r.hget(key, peer_id)
                if not self._conn_still_here(again, conn_id):
                    pipe.unwatch()
                    return False
                pipe.multi()
                pipe.hdel(key, peer_id)
                pipe.delete(inbox)
                executed = pipe.execute()
                if not executed:
                    continue
                return True
            except WatchError:
                continue
            except Exception:
                return False
            finally:
                try:
                    pipe.reset()
                except Exception:
                    pass
        return False

    def leave(
        self, room: str, peer_id: str, conn_id: str | None = None
    ) -> dict[str, Any]:
        from ux_channel.realtime.webrtc import rtc_name

        room, peer_id = rtc_name(room or "default"), rtc_name(peer_id)
        key = self._pk(room)
        inbox = self._ik(room, peer_id)
        if conn_id is not None:
            if not self._leave_if_conn(key, peer_id, conn_id, inbox):
                return {"ok": True, "stale": True}
        else:
            # HTTP leave has no conn_id and still removes the peer.
            self.r.hdel(key, peer_id)
            self.r.delete(inbox)
        roster = self._roster(room)
        for p in roster:
            self._publish(
                room,
                p["id"],
                {
                    "type": "peer_left",
                    "peer": peer_id,
                    "peers": roster,
                    "room": room,
                    "to": p["id"],
                },
            )
        return {"ok": True}

    def subscribe(self, room: str, peer_id: str, q: Any) -> None:
        with self._lock:
            if self._stopped.is_set():
                self._listen()
            self._subs.setdefault(room, {}).setdefault(peer_id, []).append(q)

    def unsubscribe(self, room: str, peer_id: str, q: Any) -> None:
        with self._lock:
            lst = (self._subs.get(room) or {}).get(peer_id) or []
            if q in lst:
                lst.remove(q)

    def _publish(self, room: str, peer: str, message: dict) -> None:
        import json

        try:
            self.r.publish(
                self._fan_ch(room, peer),
                _serde.dumps(
                    {"room": room, "to": peer, "message": message},
                    default=str,
                ),
            )
        except Exception:
            pass


__all__ = [
    "RedisRateLimiter",
    "RedisNonceStore",
    "RedisIdempotencyStore",
    "RedisPushBackend",
    "RedisPushBus",
    "RedisStateStore",
    "RedisRtcStore"]


# Number and store in one step, so list order is seq order and a follower's
# since(seq) never passes an entry that is still to come.
# The body is spliced, not re-encoded: cjson turns an empty list into {}.
_ILOG_APPEND_LUA = """
local seq = redis.call('INCR', KEYS[1])
redis.call('RPUSH', KEYS[2], '{"seq":' .. seq .. ',' .. string.sub(ARGV[1], 2))
redis.call('LTRIM', KEYS[2], -tonumber(ARGV[2]), -1)
return seq
"""


class RedisIntentLog:
    """
    Multi-worker intent log (JSON entries in a Redis list).

    Soft-fails to an in-process buffer when Redis is unavailable
    (``soft_fail=True``, default).
    """

    def __init__(
        self,
        redis_url: str | Any,
        *,
        prefix: str = "uidch:ilog:",
        maxlen: int = 10_000,
        soft_fail: bool = True,
    ) -> None:
        from ux_channel.redis_extra.resilience import ResilientRedis

        self._rr = ResilientRedis(redis_url, soft_fail=soft_fail)
        self.prefix = prefix
        self.maxlen = max(100, int(maxlen))
        self._seq_key = f"{prefix}seq"
        self._list_key = f"{prefix}entries"
        self._soft_fail = soft_fail
        self._local_fallback: list = []
        self._local_seq = 0
        self._lock = threading.Lock()

    def append(
        self,
        intent: Any,
        result: Any,
        *,
        principal: str | None = None,
    ) -> Any:
        import time

        from ux_channel.devtools.intent_log import IntentLogEntry
        from ux_channel.protocol.types import Intent

        if isinstance(intent, Intent):
            action = intent.action
            args = intent.args or {}
            rid = intent.request_id
        else:
            action = str(intent.get("action", "?"))
            args = dict(intent.get("args") or {})
            rid = intent.get("request_id")
        ops = tuple(
            str(o.get("op", "?"))
            for o in (getattr(result, "ops", None) or [])
            if isinstance(o, dict)
        )
        err = None
        if not getattr(result, "ok", True) and getattr(result, "error", None) is not None:
            e = result.error
            err = getattr(e, "code", None) or str(e)

        entry = IntentLogEntry(
            seq=0,
            ts=time.time(),
            action=action,
            args_keys=tuple(sorted(str(k) for k in args.keys())),
            ok=bool(getattr(result, "ok", True)),
            error_code=err,
            op_kinds=ops,
            principal=principal,
            request_id=rid,
        )
        body = entry.to_dict()
        del body["seq"]  # the script numbers the entry
        payload = _serde.dumps(body, default=str)

        def _write(r: Any) -> int:
            return int(
                r.eval(_ILOG_APPEND_LUA, 2, self._seq_key, self._list_key, payload, self.maxlen)
            )

        seq = self._rr.execute(_write, default=None)
        if seq is not None:
            entry.seq = seq
            return entry
        # soft-fail local
        with self._lock:
            self._local_seq += 1
            entry.seq = self._local_seq
            self._local_fallback.append(entry)
            if len(self._local_fallback) > self.maxlen:
                self._local_fallback = self._local_fallback[-self.maxlen :]
            return entry

    def since(self, seq: int = 0) -> list:
        import json

        from ux_channel.devtools.intent_log import IntentLogEntry

        def _read(r: Any) -> list:
            raw = r.lrange(self._list_key, 0, -1) or []
            out = []
            for item in raw:
                d = _serde.loads(item)
                if int(d.get("seq", 0)) > seq:
                    out.append(
                        IntentLogEntry(
                            seq=int(d["seq"]),
                            ts=float(d.get("ts") or 0),
                            action=str(d.get("action") or "?"),
                            args_keys=tuple(d.get("args_keys") or ()),
                            ok=bool(d.get("ok", True)),
                            error_code=d.get("error_code"),
                            op_kinds=tuple(d.get("op_kinds") or ()),
                            principal=d.get("principal"),
                            request_id=d.get("request_id"),
                            meta=dict(d.get("meta") or {}),
                        )
                    )
            return out

        remote = self._rr.execute(_read, default=None)
        if remote is not None:
            return remote
        with self._lock:
            return [e for e in self._local_fallback if e.seq > seq]

    def replay_ops(self, *, from_seq: int = 0, to_seq: int | None = None) -> list[str]:
        out: list[str] = []
        for e in self.since(from_seq):
            if to_seq is not None and e.seq > to_seq:
                break
            out.extend(e.op_kinds)
        return out

    def __len__(self) -> int:
        def _llen(r: Any) -> int:
            return int(r.llen(self._list_key) or 0)

        n = self._rr.execute(_llen, default=None)
        if n is not None:
            return n
        with self._lock:
            return len(self._local_fallback)

    def healthy(self) -> bool:
        return self._rr.ping()
