"""A stored idempotent Result goes only to the caller and the request that made it (#105)."""

from __future__ import annotations

import asyncio
import threading

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Intent, Principal, Result
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession
from ux_channel.devtools.enterprise import ActionPolicy
from ux_channel.host.idempotency import MemoryIdempotencyStore
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.redis_extra import RedisIdempotencyStore, RedisStateStore

SECRET = "idempotent-replay-secret-key-32bytes!!"
ARGS = {"order": "7"}
ANN = Principal.of("ann", scopes=("orders:read",), claims={"tenant_id": "t1"})
BOB = Principal.of("bob", scopes=("orders:read",), claims={"tenant_id": "t1"})


def _stores(kind, tmp_path):
    """(state store, which records once use on cek; idempotency store)."""
    if kind == "redis":
        fake = fakeredis.FakeRedis(decode_responses=True)
        return RedisStateStore(fake), RedisIdempotencyStore(fake)
    state = FileStateStore(tmp_path / "s.sqlite") if kind == "file" else MemoryStateStore()
    return state, MemoryIdempotencyStore()


@pytest.fixture(params=["memory", "file", "redis"])
def stores(request, tmp_path):
    state, idem = _stores(request.param, tmp_path)
    yield state, idem
    if request.param == "file":
        state.close()


@pytest.fixture(params=["require", "off"])
def ch(request, stores):
    state, idem = stores
    config = ChannelConfig.development(
        secret=SECRET, allow_memory_stores=True, cek=request.param, require_channel_header=False
    )
    app = FastAPI()
    ch = Channel.boot(app, config=config, state=state)
    ch.registry.idempotency_store = idem
    ch.app, ch.ran = app, []

    def show(ctx, order: str = "", note: str = ""):
        who = ctx.principal.id if ctx.principal else "anonymous"
        ch.ran.append(who)
        return ch.notice(f"run {len(ch.ran)} for {who}")

    ch.registry.register("Order.show", show)
    ch.registry.register("Order.other", show)
    return ch


def send(ch, who=None, *, cap=None, key="k1", action="Order.show", args=ARGS, **fields):
    if cap is None:
        cap = ch.mint(action, args)
    intent = Intent(action=action, args=args, cap=cap, idempotency_key=key, **fields)
    return ch.registry.dispatch(intent, principal=who)


def said(result):
    assert result.ok, result.error
    return result.ops[0]["message"]


def refusal(result):
    assert not result.ok and not result.ops
    return result.error.code, result.error.message


# --- only the same caller gets it


def test_same_caller_gets_the_stored_result(ch):
    first = said(send(ch, ANN))
    assert first == "run 1 for ann"
    # Another Cap for the same request: the page was rendered again.
    assert said(send(ch, ANN)) == first
    assert ch.ran == ["ann"]


@pytest.mark.parametrize("cap", ["", "forged"])
def test_a_key_without_a_valid_cap_gets_nothing(ch, cap):
    send(ch, ANN)
    for action in ("Order.show", "Order.other"):
        used, unused = (
            refusal(send(ch, cap=cap, key=k, action=action)) for k in ("k1", "never-used")
        )
        assert used == unused and used[0] == "unauthorized"
    assert ch.ran == ["ann"]


@pytest.mark.parametrize("ch", ["require", "off", "adapt"], indirect=True)
@pytest.mark.parametrize(
    "other",
    [None, BOB, Principal.of("ann", scopes=("orders:read",), claims={"tenant_id": "t2"})],
    ids=["anonymous", "bob", "ann of another tenant"],
)
def test_another_caller_runs_the_action_for_itself(ch, other):
    cap = ch.mint("Order.show", ARGS)
    assert said(send(ch, ANN, cap=cap)) == "run 1 for ann"
    mine = said(send(ch, other, cap=cap))
    assert mine == f"run 2 for {other.id if other else 'anonymous'}"
    assert said(send(ch, other, cap=cap)) == mine
    assert said(send(ch, ANN, cap=cap)) == "run 1 for ann"


def test_another_action_runs_for_itself(ch):
    send(ch, ANN)
    assert said(send(ch, ANN, action="Order.other")) == "run 2 for ann"


def test_two_anonymous_visitors_do_not_share(ch):
    """Their Caps come from two paints of one page, maybe in the same second."""
    a, b = ch.mint("Order.show", ARGS), ch.mint("Order.show", ARGS)
    assert said(send(ch, cap=a)) == "run 1 for anonymous"
    assert said(send(ch, cap=b)) == "run 2 for anonymous"
    assert said(send(ch, cap=a)) == "run 1 for anonymous"


def test_an_action_that_needs_sign_in_gives_an_anonymous_caller_nothing(ch):
    ch.on("Pay.show", auth=True)(lambda: ch.notice("balance 42"))
    cap = ch.mint("Pay.show")
    assert said(send(ch, ANN, cap=cap, action="Pay.show", args={})) == "balance 42"
    used, unused = (
        refusal(send(ch, cap=cap, key=k, action="Pay.show", args={})) for k in ("k1", "never-used")
    )
    assert used == unused and used[0] == "unauthorized"


# --- every check runs again before a replay


def test_a_replay_needs_the_policy_scope_now(ch):
    ch.policies.set("Order.show", ActionPolicy(scopes=("orders:read",)))
    assert send(ch, ANN).ok
    demoted = Principal.of("ann", claims={"tenant_id": "t1"})
    assert refusal(send(ch, demoted))[0] == "forbidden"


def test_a_replay_passes_the_before_hooks(ch):
    assert send(ch, ANN).ok
    ch.before(lambda intent, args: Result.failure("rate_limited", "slow down"))
    assert refusal(send(ch, ANN))[0] == "rate_limited"


def test_a_role_change_is_a_conflict(ch):
    """The handler may check the role itself, so the old Result is not replayed."""
    admin, clerk = (
        Principal(id="ann", claims={"tenant_id": "t1", "roles": [r]}) for r in ("admin", "clerk")
    )
    assert send(ch, admin).ok
    assert refusal(send(ch, clerk))[0] == "conflict"


def _signed_in(**claims):
    return Principal(id="ann", claims={"groups": {"a", "b"}, **claims})


def test_any_other_claim_that_differs_is_a_conflict(ch):
    """The tenant may be in a claim that is not named ``*_id``."""
    first = said(send(ch, _signed_in(tenant="t1")))
    assert refusal(send(ch, _signed_in(tenant="t2")))[0] == "conflict"
    assert refusal(send(ch, _signed_in()))[0] == "conflict"
    assert said(send(ch, _signed_in(tenant="t1"))) == first
    assert ch.ran == ["ann"]


def test_a_renewed_token_gets_the_stored_result(ch):
    old, new = ({"iat": n, "nbf": n, "exp": n + 60, "jti": f"token-{n}"} for n in (1, 2))
    first = said(send(ch, _signed_in(tenant="t1", **old)))
    assert said(send(ch, _signed_in(tenant="t1", **new))) == first
    assert ch.ran == ["ann"]


# --- a changed request is a conflict


@pytest.mark.parametrize(
    "changed", [{"args": {"order": "8"}}, {"form": {"note": "x"}}, {"target": "#other"}]
)
def test_a_changed_request_is_a_conflict(ch, changed):
    assert send(ch, ANN).ok
    assert refusal(send(ch, ANN, **changed))[0] == "conflict"
    assert ch.ran == ["ann"]


def test_another_signed_extra_is_a_conflict(ch):
    """A handler can read the Cap's extra, so a narrower Cap does not get the old Result."""
    assert send(ch, ANN, cap=ch.mint("Order.show", ARGS, extra={"full": True})).ok
    narrow = ch.mint("Order.show", ARGS, extra={"full": False})
    assert refusal(send(ch, ANN, cap=narrow))[0] == "conflict"


def test_other_cap_scopes_are_a_conflict(ch):
    assert send(ch, ANN, cap=ch.mint("Order.show", ARGS, scopes=["*"])).ok
    narrow = ch.mint("Order.show", ARGS, scopes=["Order.show"])
    assert refusal(send(ch, ANN, cap=narrow))[0] == "conflict"
    assert ch.ran == ["ann"]


@pytest.mark.parametrize("field", ["args", "form"])
def test_keys_of_mixed_types_do_not_raise(ch, field):
    ch.registry.require_cap = False
    ch.registry.register("Order.any", lambda: ch.notice("ok"))
    mixed = {1: "x", "b": "y"}
    call = {"action": "Order.any", "cap": "", "args": {}, field: mixed}
    assert said(send(ch, ANN, **call)) == said(send(ch, ANN, **call)) == "ok"
    assert refusal(send(ch, ANN, **{**call, field: {**mixed, 1: "z"}}))[0] == "conflict"


# --- a spent once-Cap


@pytest.mark.parametrize("who", [ANN, None], ids=["ann", "anonymous"])
def test_a_retry_with_a_spent_once_cap_gets_the_stored_result(ch, who):
    cap = ch.mint("Order.show", ARGS, once=True)
    first = said(send(ch, who, cap=cap))
    assert said(send(ch, who, cap=cap)) == first
    assert len(ch.ran) == 1


@pytest.mark.parametrize("ch", ["require", "off", "adapt"], indirect=True)
def test_a_spent_once_cap_never_runs_the_action_again(ch):
    cap = ch.mint("Order.show", ARGS, once=True)
    assert send(ch, ANN, cap=cap).ok
    replayed = refusal(send(ch, ANN, cap=cap, key=None))
    assert replayed[0] == "unauthorized"
    assert refusal(send(ch, ANN, cap=cap, key="k2")) == replayed
    # Someone else who has the Cap and the key learns only that the Cap is spent.
    for who in (BOB, None):
        assert refusal(send(ch, who, cap=cap)) == refusal(send(ch, who, cap=cap, key="k2")) == replayed
    assert ch.ran == ["ann"]


def test_a_replay_does_not_spend_a_new_once_cap(ch):
    assert send(ch, ANN, cap=ch.mint("Order.show", ARGS, once=True)).ok
    fresh = ch.mint("Order.show", ARGS, once=True)
    assert said(send(ch, ANN, cap=fresh)) == "run 1 for ann"
    assert said(send(ch, ANN, cap=fresh, key="k2")) == "run 2 for ann"


def test_a_failure_is_not_stored(ch):
    outcomes = [Result.failure("conflict", "sold out"), Result.success()]
    ch.registry.register("Order.buy", lambda: outcomes.pop(0))
    assert not send(ch, ANN, action="Order.buy", args={}).ok
    assert send(ch, ANN, action="Order.buy", args={}).ok
    assert send(ch, ANN, action="Order.buy", args={}).ok and not outcomes


def _too_large(ch):
    ch.registry.max_result_bytes = 10
    return Result.success()


def _not_encodable(ch):
    return object()


def _hook_raises(ch):
    @ch.after
    def hook(intent, result):
        raise RuntimeError("hook")

    return Result.success()


def _hook_refuses(ch):
    ch.after(lambda intent, result: Result.failure("conflict", "hook"))
    return Result.success()


@pytest.mark.parametrize("use_async", [False, True])
@pytest.mark.parametrize("answer", [_too_large, _not_encodable, _hook_raises, _hook_refuses])
def test_work_that_succeeded_never_runs_again(ch, answer, use_async):
    def buy():
        ch.ran.append(1)
        return answer(ch)

    ch.registry.register("Order.buy", buy)
    intent = Intent(action="Order.buy", args={}, cap=ch.mint("Order.buy"), idempotency_key="k1")

    def call():
        try:
            if use_async:
                return asyncio.run(ch.registry.async_dispatch(intent, principal=ANN))
            return ch.registry.dispatch(intent, principal=ANN)
        except RuntimeError as exc:
            assert str(exc) == "hook"

    first = call()
    assert first is None or not first.ok
    call()
    assert ch.ran == [1]
    ch.registry.hooks.after.clear()
    ch.registry.max_result_bytes = 10**6
    assert refusal(call()) == ("unavailable", IN_PROGRESS)


# --- duplicates in flight

IN_PROGRESS = "idempotency key in progress; if this lasts, the action may have run"


def test_concurrent_duplicates_sync(ch):
    entered, release, out = threading.Event(), threading.Event(), {}

    def slow(ctx):
        ch.ran.append(ctx.principal.id)
        if ctx.principal.id == "ann":
            entered.set()
            assert release.wait(30)

    ch.registry.sync_lock_timeout_s = 0  # the handler's lock is not what this is about
    ch.registry.register("Order.slow", slow)
    call = {"action": "Order.slow", "args": {}, "cap": ch.mint("Order.slow", once=True)}
    worker = threading.Thread(target=lambda: out.update(first=send(ch, ANN, **call)))
    worker.start()
    try:
        assert entered.wait(30)
        assert refusal(send(ch, ANN, **call)) == ("unavailable", IN_PROGRESS)
        # Bob is not told that Ann's call is in flight: he gets as far as the busy handler.
        assert refusal(send(ch, BOB, action="Order.slow", args={}))[0] == "timeout"
    finally:
        release.set()
        worker.join(30)
    assert out["first"].ok and send(ch, ANN, **call).ok
    assert ch.ran == ["ann"]


def test_concurrent_duplicates_async(ch):
    async def main():
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(ctx):
            ch.ran.append(ctx.principal.id)
            if ctx.principal.id == "ann":
                entered.set()
                await release.wait()

        ch.registry.register("Order.slow", slow)
        cap = ch.mint("Order.slow", once=True)

        def call(who, cap):
            intent = Intent(action="Order.slow", args={}, cap=cap, idempotency_key="k1")
            return ch.registry.async_dispatch(intent, principal=who)

        first = asyncio.create_task(call(ANN, cap))
        await entered.wait()
        assert refusal(await call(ANN, cap)) == ("unavailable", IN_PROGRESS)
        assert (await call(BOB, ch.mint("Order.slow"))).ok
        release.set()
        assert (await first).ok and (await call(ANN, cap)).ok

    asyncio.run(main())
    assert ch.ran == ["ann", "bob"]


# --- every transport


def _http(client, body):
    return client.post("/ux-channel/action", json=body).json()


def _batch(client, body):
    return client.post("/ux-channel/batch", json={"intents": [body]}).json()["batch"][0]


def _ws(client, body):
    with client.websocket_connect("/ux-channel/ws") as ws:
        ws.send_json({"type": "intent", **body})
        while (msg := ws.receive_json())["type"] != "result":
            pass
    return msg.get("result", msg)


@pytest.mark.parametrize("post", [_http, _batch, _ws])
def test_every_transport_keeps_callers_apart(ch, post):
    who = [ANN]
    ch.registry.auth_resolver = lambda _request: who[0]
    client = TestClient(ch.app)
    cap = ch.mint("Order.show", ARGS, once=True)
    body = {"v": "1", "action": "Order.show", "args": ARGS, "cap": cap, "idempotency_key": "k1"}
    first, retry = post(client, body), post(client, body)
    assert first["ok"] and retry["ok"] and first["ops"] == retry["ops"]
    for who[0] in (None, BOB):
        for used in (post(client, body), post(client, {**body, "cap": None})):
            assert used["ok"] is False and used["error"]["code"] == "unauthorized", used
            assert not used.get("ops")
    assert ch.ran == ["ann"]


@pytest.mark.parametrize("sync", [True, False])
def test_agents_keep_callers_apart(ch, sync):
    ch.policies.set("Order.show", ActionPolicy(once=True))
    call = {"name": "Order.show", "arguments": ARGS, "idempotency_key": "k1"}

    def tool(who):
        session = AgentSession("bot", AgentPolicy.development("Order.show"), principal=who)
        runner = AgentRunner(ch.registry, session)
        return said(runner.call_tool(call) if sync else asyncio.run(runner.call_tool_async(call)))

    assert [tool(w) for w in (ANN, BOB, ANN)] == ["run 1 for ann", "run 2 for bob", "run 1 for ann"]
