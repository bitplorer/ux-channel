"""An ActionPolicy holds where the action runs: for every Cap, on every transport (#104)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import functools
import gc
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import ActionError, Channel, ChannelConfig, Intent, Principal, Result, agents
from ux_channel.agent_runtime import AgentPolicy, AgentRunner, AgentSession, agent_tool
from ux_channel.devtools.audit import attach_audit
from ux_channel.devtools.enterprise import ActionPolicy, AuditLog, attach_enterprise
from ux_channel.host.region_component import Region
from ux_channel.host.ssr_state import ssr_state
from ux_channel.host.testing import ChannelTest
from ux_channel.security.attenuate import attenuate
from ux_channel.transport.batch import dispatch_batch
from ux_channel.workplace import workplace
from ux_channel_ux_dom.tree import attenuate_control

SECRET = "action-policy-dispatch-secret-32bytes!!"
ARGS = {"sku": "X"}
WRITER = Principal.of("ann", scopes=("orders:write",))
READER = Principal.of("ann", scopes=("orders:read", "orders:write:own", "add_line"))
WRITE = ActionPolicy(scopes=("orders:write",))


class Orders(Region):
    uid = "orders"

    def render(self, ctx):
        return "<ul></ul>"

    @Region.action
    def add(self, sku: str):
        self.ch.ran.append(sku)


def make(cek="require", **config):
    app = FastAPI()
    cfg = ChannelConfig.development(
        secret=SECRET,
        allow_memory_stores=True,
        cek=cek,
        **{"require_cap": True, "require_channel_header": False, **config},
    )
    ch = Channel.boot(app, config=cfg)
    ch.app, ch.ran = app, []

    def add_line(sku: str = ""):
        ch.ran.append(sku)
        return ch.done()

    ch.registry.register("add_line", add_line)
    ch.registry.register("kv.write", lambda key: add_line(key))
    ch.orders = Orders(ch).mount()
    return ch


@pytest.fixture(params=["require", "off"])
def ch(request):
    return make(request.param)


def run(ch, cap, principal=None, action="add_line", args=ARGS):
    return ch.registry.dispatch(Intent(action=action, args=args, cap=cap), principal=principal)


def refused(result, code):
    return not result.ok and result.error.code == code


def _cap(attrs):
    return attrs.as_dict()["data-channel-cap"]


def _child(ch, once=False):
    parent = ch.registry._caps.mint("add_line", ARGS, once=once)
    return attenuate_control(ch, "add_line", parent_cap=parent, trust_sku="X")["data_channel_cap"]


def _root(ch):
    return attenuate(ch.registry._caps, "add_line", ARGS)


def _tool_cap(ch):
    (tool,) = agents(ch).tools_for(include=["add_line"])
    return tool["cap"]


# Each door: how the Cap is made, the action and the args it seals.
DOORS = {
    "ch.mint": (lambda ch: ch.mint("add_line", ARGS), "add_line", ARGS),
    "ch.control": (lambda ch: _cap(ch.control("add_line", trust=ARGS)), "add_line", ARGS),
    "registry.mint": (lambda ch: ch.registry.mint("add_line", ARGS), "add_line", ARGS),
    "mint_loose": (lambda ch: ch.registry.mint_loose("add_line"), "add_line", {}),
    "Cap service": (lambda ch: ch.registry._caps.mint("add_line", ARGS), "add_line", ARGS),
    "state.bind": (lambda ch: ssr_state(ch).bind("add_line", trust=ARGS)["data_channel_cap"], "add_line", ARGS),
    "region.control": (lambda ch: _cap(ch.orders.control("add", trust=ARGS)), "orders.add", ARGS),
    "continuation": (
        lambda ch: ch.enhance.mint_continuation(event="e", action="add_line", args=ARGS).cap,
        "add_line",
        ARGS,
    ),
    "attenuate root": (_root, "add_line", ARGS),
    "attenuate child": (_child, "add_line", ARGS),
    "tools_for": (_tool_cap, "add_line", {}),
    # A room Cap signs the scope as extra["claim_scopes"]. It is no grant: the caller must hold it.
    "Workplace.control": (
        lambda ch: _cap(
            workplace(ch, ticket={"room": "pos", "peer_id": "ann", "scopes": ["*"]})
            .control("add_line", trust=ARGS, scopes=["add_line", "orders:write"])
        ),
        "add_line",
        ARGS,
    ),
}


# --- scopes: every Cap


@pytest.mark.parametrize("policy_first", [True, False], ids=["policy-first", "cap-first"])
@pytest.mark.parametrize("door", DOORS)
def test_scope_is_checked_for_every_cap(ch, door, policy_first):
    mint, action, args = DOORS[door]
    caps = [] if policy_first else [mint(ch), mint(ch), mint(ch)]
    ch.policies.set(action, WRITE)
    caps = caps or [mint(ch), mint(ch), mint(ch)]
    assert refused(run(ch, caps[0], None, action, args), "unauthorized")
    assert refused(run(ch, caps[1], READER, action, args), "forbidden")
    assert ch.ran == []
    assert run(ch, caps[2], WRITER, action, args).ok
    assert len(ch.ran) == 1


def test_scope_is_not_a_resource_selector(ch):
    """A kv key with the scope's name grants nothing, and the Cap carries no policy scope."""
    ch.policies.set("kv.write", WRITE)
    args = {"key": "orders:write"}
    cap = ch.mint("kv.write", args)
    assert not ch.registry._caps.verify(cap, "kv.write", args).get("scopes")
    assert refused(run(ch, cap, READER, "kv.write", args), "forbidden")
    assert run(ch, ch.mint("kv.write", args), WRITER, "kv.write", args).ok


def test_every_scope_is_needed_and_star_has_all(ch):
    ch.policies.set("add_line", ActionPolicy(scopes=("orders:write", "pay")))
    assert refused(run(ch, ch.mint("add_line", ARGS), WRITER), "forbidden")
    both = Principal.of("ann", scopes=("pay", "orders:write"))
    assert run(ch, ch.mint("add_line", ARGS), both).ok
    assert run(ch, ch.mint("add_line", ARGS), Principal.of("root", scopes=("*",))).ok


# --- scopes: every dispatch path


def _over_http(ch, cap):
    body = {"v": "1", "action": "add_line", "args": ARGS, "cap": cap}
    return TestClient(ch.app).post("/ux-channel/action", json=body).json()


def _over_http_batch(ch, cap):
    body = {"intents": [{"v": "1", "action": "add_line", "args": ARGS, "cap": cap}]}
    return TestClient(ch.app).post("/ux-channel/batch", json=body).json()["batch"][0]


def _over_ws(ch, cap):
    with TestClient(ch.app).websocket_connect("/ux-channel/ws") as ws:
        ws.send_json({"type": "intent", "v": "1", "action": "add_line", "args": ARGS, "cap": cap})
        while (msg := ws.receive_json())["type"] != "result":
            pass
    return msg.get("result", msg)


def _sync(ch, cap):
    return run(ch, cap).to_dict()


def _async(ch, cap):
    intent = Intent(action="add_line", args=ARGS, cap=cap)
    return asyncio.run(ch.registry.async_dispatch(intent)).to_dict()


def _batch(ch, cap):
    (item,) = dispatch_batch(ch.registry, [{"action": "add_line", "args": ARGS, "cap": cap}])["batch"]
    return item


@pytest.mark.parametrize("send", [_sync, _async, _batch, _over_http, _over_http_batch, _over_ws])
def test_scope_is_checked_on_every_transport(ch, send):
    who = [READER]
    ch.registry.auth_resolver = lambda _request: who[0]
    ch.policies.set("add_line", WRITE)
    out = send(ch, ch.control("add_line", trust=ARGS).as_dict()["data-channel-cap"])
    assert out["ok"] is False and out["error"]["code"] == "forbidden", out
    assert ch.ran == []
    who[0] = WRITER
    assert send(ch, ch.control("add_line", trust=ARGS).as_dict()["data-channel-cap"])["ok"]
    assert ch.ran == ["X"]


def _runner(ch, principal):
    policy = AgentPolicy.development("add_line", "slow")
    return AgentRunner(ch.registry, AgentSession("bot", policy, principal=principal))


@pytest.mark.parametrize("sync", [True, False])
def test_scope_is_checked_for_agents(ch, sync):
    ch.policies.set("add_line", WRITE)

    def results(principal):
        call = {"name": "add_line", "arguments": ARGS}
        ag, runner = agents(ch), _runner(ch, principal)
        if sync:
            return [ag.dispatch("add_line", ARGS, principal=principal), runner.call_tool(call)]

        async def both():
            first = await ag.async_dispatch("add_line", ARGS, principal=principal)
            return [first, await runner.call_tool_async(call)]

        return asyncio.run(both())

    assert all(refused(r, "forbidden") for r in results(READER)) and ch.ran == []
    assert all(r.ok for r in results(WRITER)) and ch.ran == ["X", "X"]


def test_a_running_agent_does_not_lend_its_principal(ch):
    """The runner used to swap the shared auth_resolver while its call ran."""

    async def main():
        started, release = asyncio.Event(), asyncio.Event()

        async def slow():
            started.set()
            await release.wait()

        ch.registry.register("slow", slow)
        ch.registry.auth_resolver = lambda _request: READER
        ch.policies.set("add_line", WRITE)
        cap = ch.mint("add_line", ARGS)
        call = asyncio.create_task(_runner(ch, WRITER).call_tool_async({"name": "slow"}))
        await started.wait()
        other = await ch.registry.async_dispatch(Intent(action="add_line", args=ARGS, cap=cap))
        release.set()
        assert (await call).ok
        return other

    assert refused(asyncio.run(main()), "forbidden") and ch.ran == []


# --- once


@pytest.mark.parametrize("door", [d for d in DOORS if not d.startswith(("attenuate", "Cap "))])
def test_policy_once_makes_every_minted_cap_single_use(ch, door):
    mint, action, args = DOORS[door]
    ch.policies.set(action, ActionPolicy(once=True))
    cap = mint(ch)
    first, second = run(ch, cap, WRITER, action, args), run(ch, cap, WRITER, action, args)
    assert first.ok and refused(second, "unauthorized")
    assert len(ch.ran) == 1


def test_policy_once_refuses_a_reusable_cap(ch):
    caps = [ch.mint("add_line", ARGS), _root(ch), _child(ch)]
    ch.policies.set("add_line", ActionPolicy(once=True))
    assert all(refused(run(ch, cap), "unauthorized") for cap in [*caps, _child(ch)])
    assert ch.ran == []
    assert run(ch, ch.mint("add_line", ARGS, once=False)).ok
    assert run(ch, _child(ch, once=True)).ok


@pytest.mark.parametrize("cek", ["require", "off"])
def test_policy_once_needs_a_cap_on_an_open_registry(cek):
    ch = make(cek, require_cap=False)
    assert run(ch, None).ok
    ch.policies.set("add_line", ActionPolicy(once=True))
    assert refused(run(ch, None), "unauthorized") and ch.ran == ["X"]


def _agent_tool(ch, sync):
    call = {"name": "add_line", "arguments": ARGS}
    runner = _runner(ch, WRITER)
    return runner.call_tool(call) if sync else asyncio.run(runner.call_tool_async(call))


def _listed_tool(ch):
    (tool,) = agents(ch).tools_for(WRITER, include=["add_line"])
    return run(ch, tool.get("cap"), WRITER, args={})


def _mcp_tool(ch):
    agent_tool("Add a line")(ch.registry.get("add_line"))
    out = TestClient(ch.app).post(
        "/ux-channel/mcp/tools/call",
        headers={"authorization": "Bearer agent-token"},
        json={"name": "add_line", "arguments": ARGS},
    )
    return Result.success() if out.status_code == 200 else Result.failure("x", out.text)


CALLERS = {
    "peer": lambda ch: agents(ch).dispatch("add_line", ARGS),
    "peer for ann": lambda ch: agents(ch).dispatch("add_line", ARGS, principal=WRITER),
    "peer async": lambda ch: asyncio.run(agents(ch).async_dispatch("add_line", ARGS)),
    "runner": lambda ch: _agent_tool(ch, sync=True),
    "runner async": lambda ch: _agent_tool(ch, sync=False),
    "tools_for": _listed_tool,
    "mcp": _mcp_tool,
    "ChannelTest": lambda ch: ChannelTest(ch).call("add_line", ARGS).result,
}


@pytest.mark.parametrize("cek", ["require", "off"])
@pytest.mark.parametrize("caller", CALLERS)
def test_callers_that_mint_run_a_once_action_on_an_open_registry(cek, caller):
    ch = make(
        cek, require_cap=False, mount_agent_mcp=True, agent_token="agent-token", agent_principal=WRITER
    )
    ch.policies.set("add_line", ActionPolicy(once=True))
    for ran in (1, 2):
        result = CALLERS[caller](ch)
        assert result.ok, result.error
        assert len(ch.ran) == ran


# --- roles and audit


def test_policy_roles_are_checked_without_ch_on(ch):
    ch.policies.set("add_line", ActionPolicy(roles=("admin", "finance")))
    cap = ch.mint("add_line", ARGS)
    assert refused(run(ch, cap), "unauthorized")
    assert refused(run(ch, cap, Principal.of("bob", roles=["buyer"])), "forbidden")
    assert ch.ran == []
    assert run(ch, cap, Principal.of("bob", roles=["finance"])).ok


def test_policy_audit_records_each_run(ch):
    async def pay():
        return ch.done()

    ch.registry.register("pay", pay)
    ch.registry.register("broken", lambda: 1 / 0)
    for action in ("add_line", "pay", "broken"):
        ch.policies.set(action, ActionPolicy(audit=True))
    assert run(ch, ch.mint("add_line", ARGS), WRITER).ok
    for action in ("pay", "broken"):
        intent = Intent(action=action, args={}, cap=ch.mint(action))
        asyncio.run(ch.registry.async_dispatch(intent, principal=WRITER))
    assert refused(run(ch, "forged", WRITER), "unauthorized")
    assert [(e.action, e.actor, e.detail["status"]) for e in ch.audit_log.list()] == [
        ("add_line", "ann", "ok"), ("pay", "ann", "ok"), ("broken", "ann", "failed"),
    ]


def _raise(error):
    raise error


PATHS = pytest.mark.parametrize(
    "dispatch, handler", [("sync", "sync"), ("async", "sync"), ("async", "async")]
)

ENDS = {
    "ok": lambda: Result.success(),
    "a plain value": lambda: "done",
    "failed": lambda: Result.failure("conflict", "Already paid"),
    "a refusal it raises": lambda: _raise(ActionError("conflict", "Already paid")),
    "an error": lambda: _raise(RuntimeError("boom")),
    "cancelled": lambda: _raise(asyncio.CancelledError()),
}


@PATHS
@pytest.mark.parametrize("end", ENDS)
def test_a_record_says_how_the_action_ended(ch, dispatch, handler, end):
    async def later():
        return ENDS[end]()

    ch.on("Pay.go", audit=True)(later if handler == "async" else ENDS[end])
    intent = Intent(action="Pay.go", args={}, cap=ch.mint("Pay.go"))
    with contextlib.suppress(asyncio.CancelledError):
        ch.registry.dispatch(intent) if dispatch == "sync" else asyncio.run(ch.registry.async_dispatch(intent))
    status = {"a plain value": "ok", "ok": "ok", "cancelled": "cancelled"}.get(end, "failed")
    assert [e.detail["status"] for e in ch.audit_log.list()] == [status]


@pytest.mark.parametrize("end, status", [("ok", "ok"), ("failed", "failed")])
@pytest.mark.parametrize("broadcast", [None, "public.till"])
def test_the_painting_after_an_action_does_not_change_its_status(ch, broadcast, end, status):
    class Till(Region):
        def render(self, ctx):
            return "<b>till</b>"

        @Region.action(broadcast=broadcast, audit=True)
        async def pay(self):
            return ENDS[end]()

    till = ch.use(Till)
    intent = Intent(action="till.pay", args={}, cap=_cap(till.control("pay")))
    assert asyncio.run(ch.registry.async_dispatch(intent)).ok is (end == "ok")
    assert [e.detail["status"] for e in ch.audit_log.list()] == [status]


@pytest.mark.parametrize("stopped_by, status", [("our timeout", "failed"), ("the caller", "cancelled")])
def test_an_action_that_is_stopped_is_recorded(ch, stopped_by, status):
    async def main():
        started = asyncio.Event()

        @ch.on("Pay.go", audit=True)
        async def pay():
            started.set()
            await asyncio.Event().wait()

        if stopped_by == "our timeout":
            ch.registry.action_timeout_s = 0.01
        intent = Intent(action="Pay.go", args={}, cap=ch.mint("Pay.go"))
        call = asyncio.create_task(ch.registry.async_dispatch(intent, principal=WRITER))
        await started.wait()
        if stopped_by == "the caller":
            call.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await call

    asyncio.run(main())
    assert [(e.actor, e.detail["status"]) for e in ch.audit_log.list()] == [("ann", status)]


def test_audit_names_the_user_when_the_principal_is_a_session(ch):
    """A host may use the id of a sign-in as the principal; the record says whose it is."""
    ch.policies.set("add_line", ActionPolicy(audit=True))
    session = Principal(id="signin:4f2a", claims={"user_id": 7})
    assert run(ch, ch.mint("add_line", ARGS), session).ok
    assert [e.actor for e in ch.audit_log.list()] == [7]

def test_audited_action_still_works_with_attach_audit(ch):
    """attach_audit rebinds ch.audit; the action used to fail after it had run."""
    ch.on("Pay.go", audit=True)(lambda: ch.done())
    attach_audit(ch)
    assert run(ch, ch.mint("Pay.go"), WRITER, "Pay.go", {}).ok
    assert [e.actor for e in ch.audit_log.list(action="Pay.go")] == ["ann"]


def test_a_swapped_audit_log_gets_the_events(ch):
    class Siem:
        got = []

        def emit(self, action, **detail):
            self.got.append(action)

    ch.audit_log = Siem()
    ch.policies.set("add_line", ActionPolicy(audit=True))
    assert run(ch, ch.mint("add_line", ARGS)).ok
    assert Siem.got == ["add_line"]


class Sink:
    """An audit log that calls ``hook`` before it keeps the record."""

    def __init__(self, hook=lambda: None):
        self.hook, self.got = hook, []

    def emit(self, action, **detail):
        self.hook()
        self.got.append(action)




def _audited_pay(ch, handler):
    """An audited Pay.go, and an Intent for it with the same key each time."""

    def pay():
        ch.ran.append("paid")
        return ch.notice("paid")

    async def pay_async():
        return pay()

    ch.on("Pay.go", once=True, audit=True)(pay_async if handler == "async" else pay)
    return lambda: Intent(action="Pay.go", args={}, cap=ch.mint("Pay.go"), idempotency_key="k1")


@PATHS
def test_a_blocked_audit_sink_does_not_make_a_retry_run_the_action_again(ch, dispatch, handler):
    intent = _audited_pay(ch, handler)
    entered, release, seen = threading.Event(), threading.Event(), {}

    def block():
        seen["sink"] = threading.get_ident()
        entered.set()
        assert release.wait(30)

    ch.audit_log = Sink(block)

    def send(name):
        seen[name + " caller"] = threading.get_ident()
        if dispatch == "async":
            seen[name] = asyncio.run(ch.registry.async_dispatch(intent(), principal=WRITER))
        else:
            seen[name] = ch.registry.dispatch(intent(), principal=WRITER)

    first = threading.Thread(target=send, args=("first",))
    first.start()
    try:
        assert entered.wait(30)
        send("retry")
    finally:
        release.set()
        first.join(30)
    assert seen["retry"].ok and seen["first"].ok, seen
    assert seen["retry"].ops == seen["first"].ops
    assert ch.ran == ["paid"] and ch.audit_log.got == ["Pay.go"]
    # Sync: not in the worker that action_timeout_s limits. Async: not on the event loop.
    assert (seen["sink"] == seen["first caller"]) is (dispatch == "sync")


def test_a_handler_that_finishes_after_its_timeout_is_recorded(ch, monkeypatch):
    release = threading.Event()

    def give_up(self, timeout=None):
        release.set()
        raise concurrent.futures.TimeoutError

    def slow():
        assert release.wait(30)

    ch.on("Slow.go", audit=True)(slow)
    ch.audit_log = Sink()
    cap = ch.mint("Slow.go")
    monkeypatch.setattr(concurrent.futures.Future, "result", give_up)
    assert refused(run(ch, cap, WRITER, "Slow.go", {}), "timeout")
    assert ch.audit_log.got == ["Slow.go"]


@pytest.mark.parametrize("handler", ["sync", "async"])
def test_a_cancelled_caller_does_not_wait_for_the_sink_or_lose_the_record(ch, handler):
    intent = _audited_pay(ch, handler)
    entered, release = threading.Event(), threading.Event()

    def block():
        entered.set()
        assert release.wait(30)

    ch.audit_log = Sink(block)

    async def main():
        call = asyncio.create_task(ch.registry.async_dispatch(intent(), principal=WRITER))
        assert await asyncio.to_thread(entered.wait, 30)
        call.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await call
            assert ch.audit_log.got == []
            assert (await ch.registry.async_dispatch(intent(), principal=WRITER)).ok
        finally:
            release.set()

    asyncio.run(main())
    assert ch.ran == ["paid"] and ch.audit_log.got == ["Pay.go"]


async def _send(*args, **detail):
    raise AssertionError("never awaited")


class AsyncCall:
    async def __call__(self, *args, **detail):
        await _send()


@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
@PATHS
@pytest.mark.parametrize(
    "emit",
    [_send, lambda *args, **detail: _send(), functools.partial(_send), AsyncCall()],
    ids=["async def", "lambda", "partial", "async __call__"],
)
def test_an_emit_that_returns_an_awaitable_is_reported(ch, dispatch, handler, emit):
    """Nothing awaits it, so the record is lost; that used to leave no trace."""
    intent = _audited_pay(ch, handler)
    ch.audit_log = SimpleNamespace(emit=emit)
    seen = len(ch.security_events(500, kind="audit_failed"))
    if dispatch == "async":
        result = asyncio.run(ch.registry.async_dispatch(intent(), principal=WRITER))
    else:
        result = ch.registry.dispatch(intent(), principal=WRITER)
    gc.collect()  # an unclosed coroutine would warn here
    assert result.ok and ch.ran == ["paid"]
    (event,) = ch.security_events(500, kind="audit_failed")[seen:]
    assert (event["action"], event["reason"]) == ("Pay.go", "TypeError")


def _siem_down(*args, **detail):
    raise ConnectionError("siem is down")


@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.parametrize("emit, error", [(_send, TypeError), (_siem_down, ConnectionError)])
def test_a_record_that_ch_audit_loses_is_reported(ch, emit, error):
    ch.audit_log = SimpleNamespace(emit=emit)
    seen = len(ch.security_events(500, kind="audit_failed"))
    with pytest.raises(error):
        ch.audit("mine", actor="ann", order="o1")
    gc.collect()  # an unclosed coroutine would warn here
    (event,) = ch.security_events(500, kind="audit_failed")[seen:]
    assert (event["action"], event["principal"], event["reason"]) == ("mine", "ann", error.__name__)


@pytest.mark.parametrize("send", [_sync, _async])
def test_an_action_unregistered_while_it_runs_is_recorded(ch, send):
    def last(sku):
        ch.registry.unregister("Last.run")

    ch.registry.register("Last.run", last, policy=ActionPolicy(audit=True))
    ch.audit_log = Sink()
    cap = ch.mint("Last.run", ARGS)
    intent = Intent(action="Last.run", args=ARGS, cap=cap)
    if send is _sync:
        assert ch.registry.dispatch(intent).ok
    else:
        assert asyncio.run(ch.registry.async_dispatch(intent)).ok
    assert ch.audit_log.got == ["Last.run"]


@pytest.mark.parametrize("error", [ConnectionError, asyncio.CancelledError])
@PATHS
def test_a_failing_audit_sink_does_not_fail_an_action_that_ran(ch, caplog, dispatch, handler, error):
    def down():
        raise error("siem is down")

    intent = _audited_pay(ch, handler)
    ch.audit_log = Sink(down)
    seen = len(ch.security_events(500, kind="audit_failed"))

    def send():
        if dispatch == "async":
            return asyncio.run(ch.registry.async_dispatch(intent(), principal=WRITER))
        return ch.registry.dispatch(intent(), principal=WRITER)

    first, retry = send(), send()
    assert first.ok and first.ops[0]["message"] == "paid", first.error
    assert retry.ok and retry.ops == first.ops
    assert ch.ran == ["paid"]
    (event,) = ch.security_events(500, kind="audit_failed")[seen:]
    assert (event["action"], event["principal"], event["reason"]) == ("Pay.go", "ann", error.__name__)
    (record,) = [r for r in caplog.records if r.getMessage().startswith("audit_failed")]
    assert record.levelname == "ERROR" and record.exc_info


def test_the_audit_sink_does_not_hold_the_action_lock(ch):
    """A slow sink used to make every other call of the action wait for it."""
    ch.registry.sync_lock_timeout_s = 0
    other = []

    class Sink:
        def emit(self, action, **detail):
            if not other:
                other.append(None)
                worker = threading.Thread(
                    target=lambda: other.append(run(ch, ch.mint("add_line", ARGS), WRITER))
                )
                worker.start()
                worker.join(30)

    ch.audit_log = Sink()
    ch.policies.set("add_line", ActionPolicy(audit=True))
    assert run(ch, ch.mint("add_line", ARGS), WRITER).ok
    assert other[1].ok, other[1].error


def test_an_audit_record_names_its_fields(ch):
    """Any claim ending in _id used to go into the log, a session id too."""
    ch.policies.set("add_line", ActionPolicy(audit=True))
    claims = {"tenant_id": "t1", "session_id": "secret", "roles": ["clerk"]}
    assert run(ch, ch.mint("add_line", ARGS), Principal(id="ann", claims=claims)).ok
    (event,) = ch.audit_log.list()
    assert (event.actor, event.detail) == ("ann", {"status": "ok", "tenant_id": "t1", "roles": ["clerk"]})


@pytest.mark.parametrize("retain", [0, 2])
def test_audit_log_keeps_at_most_retain_events(retain):
    log = AuditLog(retain=retain)
    for n in range(5):
        log.emit(f"a{n}")
    assert [e.action for e in log.list()] == ["a0", "a1", "a2", "a3", "a4"][5 - retain :]


# --- @ch.on and policies.set add up, and nothing drops them


def test_set_policy_adds_to_the_one_from_ch_on(ch):
    ch.on("Pay.go", once=True, roles=["admin"])(lambda: ch.done())
    ch.policies.set("Pay.go", WRITE)
    attach_enterprise(ch)

    def pay(principal, cap=None):
        return run(ch, cap or ch.mint("Pay.go"), principal, "Pay.go", {})

    admin = Principal(id="a", scopes=("orders:write",), claims={"roles": ["admin"]})
    assert refused(pay(Principal(id="a", claims={"roles": ["admin"]})), "forbidden")
    assert refused(pay(WRITER), "forbidden")
    assert refused(pay(admin, ch.registry._caps.mint("Pay.go", {})), "unauthorized")
    assert pay(admin).ok


def test_policy_survives_remount_and_replace(ch):
    ch.policies.set("orders.add", WRITE)
    Orders(ch).mount()
    ch.registry.replace("orders.add", lambda sku: ch.ran.append(sku))
    cap = ch.mint("orders.add", ARGS)
    assert refused(run(ch, cap, READER, "orders.add"), "forbidden") and ch.ran == []


@pytest.mark.parametrize("send", [_sync, _async])
def test_an_action_replaced_during_a_before_hook_runs_under_its_new_policy(ch, send):
    def redeploy(intent, args):
        ch.registry.replace(
            "add_line", lambda sku: ch.ran.append(sku), policy=ActionPolicy(roles=("admin",))
        )

    ch.before(redeploy)
    out = send(ch, ch.mint("add_line", ARGS))
    assert out["ok"] is False and out["error"]["code"] == "unauthorized", out
    assert ch.ran == []


@pytest.mark.parametrize("send", [_sync, _async])
@pytest.mark.parametrize("answer, code", [(None, "not_found"), ("rate_limited", "rate_limited")])
def test_an_action_unregistered_during_a_before_hook_is_not_found(ch, send, answer, code):
    def undeploy(intent, args):
        ch.registry.unregister("add_line")
        return answer and Result.failure(answer, "slow down")

    ch.before(undeploy)
    out = send(ch, ch.mint("add_line", ARGS))
    assert out["ok"] is False and out["error"]["code"] == code, out


def test_an_empty_policy_takes_off_the_one_that_was_set(ch):
    ch.on("Pay.go", roles=["admin"])(lambda: ch.done())
    for action in ("add_line", "Pay.go"):
        ch.policies.set(action, WRITE)
        ch.policies.set(action, ActionPolicy())
    assert run(ch, ch.mint("add_line", ARGS)).ok
    assert refused(run(ch, ch.mint("Pay.go"), WRITER, "Pay.go", {}), "forbidden")


# --- a policy that cannot be checked is refused


@pytest.mark.parametrize("field", ["roles", "scopes"])
@pytest.mark.parametrize("value", ["admin", [""], [" "], [1], [None], None])
def test_malformed_names_are_refused(ch, field, value):
    with pytest.raises(TypeError):
        ActionPolicy(**{field: value})


def test_a_role_string_is_refused_at_registration(ch):
    """roles="admin" used to become the roles a, d, m, i, n."""
    with pytest.raises(TypeError, match="roles"):
        ch.on("Pay.go", roles="admin")(lambda: ch.done())

    class Bad(Orders):
        uid = "bad"
        add = Region.action(roles="admin")(lambda self: None)

    with pytest.raises(TypeError, match="roles"):
        Bad(ch).mount()
    assert ch.registry.get("Pay.go") is ch.registry.get("bad.add") is None


def test_unknown_action_and_wrong_type_are_refused(ch):
    with pytest.raises(ValueError, match="add_lin"):
        ch.policies.set("add_lin", WRITE)
    for policy in ({"scopes": ["x"]}, None):
        with pytest.raises(TypeError, match="ActionPolicy"):
            ch.policies.set("add_line", policy)
    with pytest.raises(TypeError, match="ActionPolicy"):
        ch.registry.register("other", lambda: None, policy={"scopes": ["x"]})
    assert ch.registry.get("other") is None


def test_scopes_given_as_one_string_are_one_scope():
    """A substring or a letter of the string is not a scope."""
    for who in (Principal(id="a", scopes="orders:*"), Principal.of("a", scopes="orders:*")):
        assert who.scopes == ("orders:*",)
        assert not who.has_scope("orders") and not who.has_scope("anything")
    assert not Principal(id="a", claims={"roles": "administrator"}).has_role("admin")
