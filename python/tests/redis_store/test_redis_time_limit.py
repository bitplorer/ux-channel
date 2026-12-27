"""A Redis that hangs ends a call after a time limit, also when it did run the command."""

from __future__ import annotations

import asyncio
import queue
import socketserver
import threading
from concurrent.futures import Future

import fakeredis
import pytest
import redis

from ux_channel import ActionRegistry
from ux_channel.redis_extra import (
    RedisIdempotencyStore,
    RedisNonceStore,
    RedisRateLimiter,
    RedisRtcStore,
    _IDEM_CLAIM_LUA,
    _IDEM_RELEASE_LUA,
    _IDEM_SET_LUA,
    _RATE_LUA,
    _client,
)

HANG = 30  # only decides when a hang fails


class LosesAnswers(fakeredis.FakeRedis):
    """Runs every command, but the answer to a command or script in ``lost`` never arrives."""

    lost: tuple[str, ...] = ()

    def execute_command(self, *args, **kwargs):
        answer = super().execute_command(*args, **kwargs)
        if any(name in self.lost for name in args[:2]):
            raise redis.TimeoutError("Timeout reading from socket")
        return answer


@pytest.fixture
def r():
    return LosesAnswers(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture
def silent_server():
    """Takes connections and says OK to the greeting, then never answers."""
    asked: queue.Queue = queue.Queue()

    class Silent(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            while head := self.rfile.readline():
                words = []
                for _ in range(int(head[1:])):
                    size = int(self.rfile.readline()[1:])
                    words.append(self.rfile.read(size + 2)[:-2].decode())
                if words[0] == "CLIENT":
                    self.wfile.write(b"+OK\r\n")
                else:
                    asked.put(words[0])

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    with Server(("127.0.0.1", 0), Silent) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"redis://127.0.0.1:{server.server_address[1]}/0", asked
        server.shutdown()


def test_a_call_ends_and_is_sent_once(silent_server) -> None:
    url, asked = silent_server
    ended: Future = Future()

    def call() -> None:
        try:
            ended.set_result(RedisRateLimiter(url, rate_per_minute=60, burst=5).allow("k"))
        except Exception as exc:
            ended.set_exception(exc)

    threading.Thread(target=call, daemon=True).start()
    with pytest.raises(redis.TimeoutError):
        ended.result(HANG)
    assert asked.get_nowait() == "EVAL"
    assert asked.empty()


def test_the_url_and_a_client_of_the_app_keep_their_own_limit() -> None:
    def limits(client) -> tuple:
        kwargs = client.connection_pool.connection_kwargs
        return kwargs.get("socket_connect_timeout"), kwargs.get("socket_timeout")

    assert limits(_client("redis://h/0")) == (2, 2)
    assert limits(_client("redis://h/0?socket_timeout=10")) == (2, 10)
    own = redis.Redis(host="h")
    before = limits(own)
    assert _client(own) is own and limits(own) == before


def test_a_nonce_with_a_lost_answer_is_refused_for_good(r) -> None:
    store = RedisNonceStore(r)
    r.lost = ("SET",)
    assert store.use_once("n") is False
    r.lost = ()
    assert store.use_once("n") is False


def _registry(r) -> tuple[ActionRegistry, list]:
    store = RedisIdempotencyStore(r, max_keys=2)  # a guest's share is one key, so a kept claim shows
    reg = ActionRegistry(secret="x" * 40, nonce_store=RedisNonceStore(r), idempotency_store=store)
    reg.action_limiter = RedisRateLimiter(r, rate_per_minute=60, burst=5)
    ran: list = []

    @reg.action("pay")
    async def pay() -> None:
        ran.append(1)

    return reg, ran


@pytest.mark.parametrize("lost", [_RATE_LUA, _IDEM_CLAIM_LUA], ids=["limit", "claim"])
def test_a_lost_answer_before_the_handler_can_be_repeated(r, monkeypatch, lost) -> None:
    reg, ran = _registry(r)
    released = threading.Event()
    release = reg.idempotency_store.release

    def release_and_tell(key, token=None):
        found = release(key, token)
        released.set()
        return found

    monkeypatch.setattr(reg.idempotency_store, "release", release_and_tell)
    call = {"action": "pay", "args": {}, "idempotency_key": "k", "cap": reg.mint("pay", {}, once=True)}

    r.lost = (lost,)
    result = asyncio.run(reg.async_dispatch(call, client="192.0.2.1"))
    assert (result.error.code, result.error.retryable, ran) == ("unavailable", True, [])

    r.lost = ()
    if lost == _IDEM_CLAIM_LUA:  # Redis holds the claim until the store gives it back
        assert released.wait(HANG)
    result = asyncio.run(reg.async_dispatch(call, client="192.0.2.1"))
    assert (result.ok, ran) == (True, [1]), result.error


def test_a_claim_that_arrives_after_its_release_is_released_too(r, monkeypatch) -> None:
    reg, ran = _registry(r)
    script, late, released = r.eval, [], threading.Event()

    def network(lua, *args):
        if lua == _IDEM_CLAIM_LUA and not late:
            late.append(args)
            raise redis.TimeoutError("Timeout reading from socket")
        answer = script(lua, *args)
        if lua == _IDEM_RELEASE_LUA:
            if answer:
                released.set()
            elif len(late) == 1:
                late.append(script(_IDEM_CLAIM_LUA, *late[0]))
        return answer

    monkeypatch.setattr(r, "eval", network)
    call = {"action": "pay", "args": {}, "idempotency_key": "k", "cap": reg.mint("pay", {})}
    assert asyncio.run(reg.async_dispatch(call)).error.code == "unavailable"
    assert released.wait(HANG)
    assert asyncio.run(reg.async_dispatch(call)).ok
    assert ran == [1]


@pytest.mark.parametrize("failures", [1, 2])
def test_work_that_ran_does_not_run_again_when_its_result_is_not_stored(r, monkeypatch, failures) -> None:
    reg, ran = _registry(r)
    store, stored = reg.idempotency_store, threading.Event()
    left, script = [failures], r.eval

    def breaks(lua, *args):
        if lua == _IDEM_SET_LUA:
            if left[0]:
                left[0] -= 1
                raise redis.ConnectionError("Connection closed by server.")
            stored.set()
        return script(lua, *args)

    monkeypatch.setattr(r, "eval", breaks)
    monkeypatch.setattr(store, "_repair", lambda: None)  # by hand below
    call = {"action": "pay", "args": {}, "idempotency_key": "k", "cap": reg.mint("pay", {})}

    assert asyncio.run(reg.async_dispatch(call)).ok
    repeat = asyncio.run(reg.async_dispatch(call))
    if failures == 2:  # nobody has the Result yet
        assert repeat.error.code == "unavailable" and "may have run" in repeat.error.message
        monkeypatch.undo()
        store._repairer = None
        store._later("other", stored.set)
        assert stored.wait(HANG)
        repeat = asyncio.run(reg.async_dispatch(call))
    assert repeat.ok, repeat.error
    assert ran == [1]


def test_a_result_that_no_longer_fits_keeps_its_key_taken(r, monkeypatch, caplog) -> None:
    reg, ran = _registry(r)
    reg.idempotency_store.max_keys = 4  # two keys for the one guest
    store, script = reg.idempotency_store, r.eval

    def down(lua, *args):
        if lua == _IDEM_SET_LUA:
            raise redis.ConnectionError("Connection closed by server.")
        return script(lua, *args)

    cap = reg.mint("pay", {})  # the same caller each time

    def call(key):
        return asyncio.run(
            reg.async_dispatch({"action": "pay", "args": {}, "idempotency_key": key, "cap": cap})
        )

    monkeypatch.setattr(r, "eval", down)
    monkeypatch.setattr(store, "_repair", lambda: None)  # by hand below
    assert call("fits").ok
    ((_, size),) = store._lost.values()
    monkeypatch.setattr("ux_channel.redis_extra._MAX_WAITING_BYTES", size + 1)
    assert call("too much").ok
    assert "too much waits for Redis" in caplog.text

    monkeypatch.undo()
    stored = threading.Event()
    store._repairer = None
    store._later("other", stored.set)
    assert stored.wait(HANG)
    assert call("fits").ok
    assert "may have run" in call("too much").error.message
    assert ran == [1, 1]


def test_the_rtc_listener_outlives_a_quiet_time_and_a_lost_connection(r, monkeypatch) -> None:
    class Quiet(fakeredis.FakeRedis):
        """The first subscription ends the way a quiet ``socket_timeout`` ends it."""

        subscribed = 0

        def pubsub(self, **kwargs):
            pub = super().pubsub(**kwargs)
            Quiet.subscribed += 1
            if Quiet.subscribed == 1:

                def quiet(*args, **kwargs):
                    raise redis.TimeoutError("Timeout reading from socket")

                pub.parse_response = quiet
            else:
                again.set()
            return pub

    again = threading.Event()
    server = fakeredis.FakeServer()
    store = RedisRtcStore(Quiet(server=server, decode_responses=True))
    assert again.wait(HANG)
    assert store._pubsub_thread.is_alive()
