"""What ch.done() refreshes, and for whom, belongs to one dispatch, never to another visitor's."""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ux_channel import Channel, state
from ux_channel.host.config import ChannelConfig
from ux_channel.host.context import Principal
from ux_channel.host.region_component import Region
from ux_channel.protocol.types import Intent
from ux_channel.transport.batch import dispatch_batch_async

SECRET = "dev-secret-key-32chars-minimum!!!!"
WAIT_S = 30  # only a broken test gets here

both_orders = pytest.mark.parametrize("first", ["alice", "bob"])


def _boot() -> Channel:
    ch = Channel.boot(config=ChannelConfig.development(secret=SECRET))

    @ch.region("balance")
    def balance(ctx):
        return _page(getattr(ctx.principal, "id", None))

    return ch


def _page(who) -> str:
    return f"private page of {who}"


def _pages(ops) -> list[str]:
    return [dict(op)["html"].split(">")[1].split("<")[0] for op in ops if "html" in dict(op)]


async def _call(ch, action: str, visitor: str, **args):
    cap = ch.registry.mint(action, args, sub=visitor)
    return await ch.registry.async_dispatch(
        Intent(action=action, args=args, cap=cap), principal=Principal(id=visitor)
    )


class Gate:
    """Each visitor's handler says it is in, then waits for its turn to end."""

    def __init__(self) -> None:
        self.inside = {who: threading.Event() for who in ("alice", "bob")}
        self.go = {who: threading.Event() for who in ("alice", "bob")}

    def wait(self, who: str) -> None:
        self.inside[who].set()
        assert self.go[who].wait(WAIT_S)

    async def await_(self, who: str) -> None:
        self.inside[who].set()
        assert await asyncio.to_thread(self.go[who].wait, WAIT_S)


async def _overlap(gate: Gate, first: str, start) -> dict:
    """Both are in their handlers; ``first`` ends, then the other one."""
    tasks = {}
    for who in ("alice", "bob"):
        tasks[who] = asyncio.create_task(start(who))
        assert await asyncio.to_thread(gate.inside[who].wait, WAIT_S)
    out = {}
    for who in (first, "bob" if first == "alice" else "alice"):
        gate.go[who].set()
        out[who] = await tasks[who]
    return out


def _each_gets_its_own(results: dict) -> None:
    for who, result in results.items():
        assert result.ok, result
        assert _pages(result.ops) == [_page(who)]


@both_orders
@pytest.mark.parametrize("returns_done", [True, False], ids=["done", "none"])
def test_async_handlers(first, returns_done):
    ch, gate = _boot(), Gate()

    @ch.on(refresh=["balance"])
    async def show(who: str):
        await gate.await_(who)
        return ch.done() if returns_done else None

    _each_gets_its_own(
        asyncio.run(_overlap(gate, first, lambda who: _call(ch, "show", who, who=who)))
    )


@both_orders
@pytest.mark.parametrize("returns_done", [True, False], ids=["done", "none"])
def test_sync_handlers_in_threads(first, returns_done):
    ch, gate = _boot(), Gate()

    def show():
        def handler(who: str):
            gate.wait(who)
            return ch.done() if returns_done else None

        return handler

    for who in ("alice", "bob"):  # one action has one lock: overlap needs two
        ch.on(f"show.{who}", refresh=["balance"])(show())

    _each_gets_its_own(
        asyncio.run(_overlap(gate, first, lambda who: _call(ch, f"show.{who}", who, who=who)))
    )


@both_orders
def test_region_actions(first):
    ch, gate = _boot(), Gate()

    class Account(Region):
        def render(self, ctx):
            return _page(ctx.principal.id)

        @Region.action
        def alice(self):
            gate.wait("alice")
            return self.ch.done()

        @Region.action
        def bob(self):
            gate.wait("bob")
            return self.ch.done()

    Account(ch, uid="account").mount()
    _each_gets_its_own(
        asyncio.run(_overlap(gate, first, lambda who: _call(ch, f"account.{who}", who)))
    )


@both_orders
@pytest.mark.parametrize("child", ["task", "to_thread"])
def test_a_handler_that_waits_for_a_task_or_thread(first, child):
    """``ch.done()`` refreshes in the handler, not in the work it waits for."""
    ch, gate, inner = _boot(), Gate(), []

    @ch.on(refresh=["balance"])
    async def show(who: str):
        async def work():
            await gate.await_(who)
            return ch.done()

        if child == "to_thread":
            inner.append(await asyncio.to_thread(lambda: (gate.wait(who), ch.done())[1]))
        else:
            inner.append(await asyncio.create_task(work()))
        return ch.done()

    _each_gets_its_own(
        asyncio.run(_overlap(gate, first, lambda who: _call(ch, "show", who, who=who)))
    )
    assert [_pages(result.ops) for result in inner] == [[], []]


@both_orders
def test_batches(first):
    ch, gate = _boot(), Gate()
    ch.registry.auth_resolver = lambda who: Principal(id=who)

    @ch.on(refresh=["balance"])
    async def show(who: str):
        await gate.await_(who)
        return ch.done()

    async def batch(who):
        ch.registry.bind_request(who)
        cap = ch.registry.mint("show", {"who": who}, sub=who)
        item = {"action": "show", "args": {"who": who}, "cap": cap}
        return await dispatch_batch_async(ch.registry, [item, item])

    for who, body in asyncio.run(_overlap(gate, first, batch)).items():
        assert body["ok"], body
        assert _pages(body["ops"]) == [_page(who)] * 2


@both_orders
def test_websockets(first):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    app, gate = fastapi.FastAPI(), Gate()
    ch = Channel.boot(
        app, config=ChannelConfig.development(secret=SECRET, push_require_auth=False)
    )
    for who in ("alice", "bob"):
        ch.region(f"page.{who}")(lambda ctx, who=who: _page(who))

        def show(who: str):
            gate.wait(who)
            return ch.done()

        ch.on(f"show.{who}", refresh=[f"page.{who}"])(show)

    client = TestClient(app)
    with client.websocket_connect("/ux-channel/ws") as a, client.websocket_connect("/ux-channel/ws") as b:
        sockets = {"alice": a, "bob": b}
        for who, ws in sockets.items():
            ws.receive_json()  # hello
            cap = ch.registry.mint(f"show.{who}", {"who": who})
            ws.send_json({"type": "intent", "action": f"show.{who}", "args": {"who": who}, "cap": cap})
            assert gate.inside[who].wait(WAIT_S)
        for who in (first, "bob" if first == "alice" else "alice"):
            gate.go[who].set()
            message = sockets[who].receive_json()
            assert _pages(message["ops"]) == [_page(who)], message


@both_orders
def test_event_streams(first):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    app, gate = fastapi.FastAPI(), Gate()
    ch = Channel.boot(app, config=ChannelConfig.development(secret=SECRET))
    ch.registry.auth_resolver = lambda request: Principal(id=request.headers["x-user"])
    ch.region("balance")(lambda ctx: _page(ctx.principal.id))

    @ch.on(refresh=["balance"])
    async def show(who: str):
        await gate.await_(who)
        return ch.done()

    def post(who):
        cap = ch.registry.mint("show", {"who": who}, sub=who)
        return TestClient(app).post(
            "/ux-channel/action",
            json={"action": "show", "args": {"who": who}, "cap": cap},
            headers={"Accept": "text/event-stream", "x-user": who},
        )

    with ThreadPoolExecutor(2) as pool:
        posts = {}
        for who in ("alice", "bob"):
            posts[who] = pool.submit(post, who)
            assert gate.inside[who].wait(WAIT_S)
        for who in (first, "bob" if first == "alice" else "alice"):
            gate.go[who].set()
            text = posts[who].result(WAIT_S).text
            frame = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
            assert _pages(json.loads(frame)["result"]["ops"]) == [_page(who)], text


@pytest.mark.parametrize("inner", ["on", "raises", "plain"])
def test_a_nested_dispatch_gives_the_outer_values_back(inner):
    """``plain`` (registry.action) has no refresh list: it must not take the outer caller's."""
    ch, seen = _boot(), {}

    @ch.on("on", refresh=["balance"])
    async def _on():
        return ch.done()

    @ch.on("raises", refresh=["balance"])
    async def _raises():
        raise RuntimeError("no")

    @ch.registry.action("plain")
    async def _plain():
        return ch.done()

    @ch.on(refresh=["balance"])
    async def outer():
        seen["inner"] = await _call(ch, inner, "bob")
        return ch.done()

    result = asyncio.run(_call(ch, "outer", "alice"))
    assert _pages(result.ops) == [_page("alice")]
    assert _pages(seen["inner"].ops) == ([_page("bob")] if inner == "on" else [])


@pytest.mark.parametrize("starter", ["ended", "running"])
def test_a_worker_does_not_answer_as_the_caller_that_started_it(starter):
    """The first call starts the worker, so the worker has a copy of that call's context."""
    ch = _boot()

    async def main():
        jobs, workers = asyncio.Queue(), []
        started, go = asyncio.Event(), asyncio.Event()

        async def work():
            while True:
                answer = await jobs.get()
                answer.set_result(ch.done("saved"))

        @ch.on(refresh=["balance"])
        async def start():
            workers.append(asyncio.create_task(work()))
            started.set()
            await go.wait()

        @ch.on(refresh=["balance"])
        async def save():
            answer = asyncio.get_running_loop().create_future()
            await jobs.put(answer)
            return await answer

        first = asyncio.create_task(_call(ch, "start", "alice"))
        await started.wait()
        if starter == "ended":
            go.set()
            await first
        second = await _call(ch, "save", "bob")
        go.set()
        workers[0].cancel()
        return await first, second

    first, second = asyncio.run(main())
    assert _pages(first.ops) == [_page("alice")]
    assert second.ok and _pages(second.ops) == []


def test_a_job_left_for_the_same_thread_does_not_answer_as_the_caller():
    """The pool has one thread, so the job runs where the handler ran."""
    ch, jobs = _boot(), []

    @ch.on(refresh=["balance"])
    def show():
        context = contextvars.copy_context()
        jobs.append(pool.submit(context.run, ch.done))
        return ch.done()

    cap = ch.registry.mint("show", {}, sub="alice")
    intent = Intent(action="show", args={}, cap=cap)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(ch.registry.dispatch, intent, principal=Principal(id="alice")).result()
        late = jobs[0].result()
    assert _pages(result.ops) == [_page("alice")]
    assert _pages(late.ops) == []


def test_a_worker_started_as_the_docs_say_paints_for_each_caller():
    """REGIONS.md: an empty context, and refresh= and principal= for each job."""
    ch = _boot()
    st = state(ch)

    @ch.region("note")
    def note(ctx):
        return f"{ctx.principal.id}:{st.session('note', default='none').get()}"

    async def main():
        jobs, workers = asyncio.Queue(), []

        async def work():
            while True:
                who, answer = await jobs.get()
                answer.set_result(ch.done(refresh=["note"], principal=who))

        @ch.on("save")
        async def save(ctx):
            if not workers:
                st.session("note").set("of alice")
                workers.append(asyncio.create_task(work(), context=contextvars.Context()))
            answer = asyncio.get_running_loop().create_future()
            await jobs.put((ctx.principal, answer))
            return await answer

        results = [await _call(ch, "save", who) for who in ("alice", "bob")]
        workers[0].cancel()
        return results

    alice, bob = asyncio.run(main())
    assert _pages(alice.ops) == ["alice:none"]
    assert _pages(bob.ops) == ["bob:none"]


def test_done_after_a_handler_called_without_a_dispatch_refreshes_nothing():
    ch = _boot()

    async def main():
        go, tasks = asyncio.Event(), []

        async def late():
            await go.wait()
            return ch.done()

        @ch.on(refresh=["balance"])
        async def show():
            tasks.append(asyncio.create_task(late()))

        await ch.registry.get("show")()
        go.set()
        return await tasks[0]

    assert _pages(asyncio.run(main()).ops) == []


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("hook", ["before", "after_bad_cap", "after_unknown"])
def test_the_hooks_of_an_inner_call_do_not_run_as_the_outer_caller(hook, mode):
    ch, seen = _boot(), {}

    def paint(intent):
        state(ch).client.set("ui.from_hook", intent.action)
        return ch.done()

    def before(intent, args):
        return paint(intent) if intent.action == "inner" else None

    def after(intent, result):
        if intent.action != "outer":
            result.ops = [*(result.ops or []), *paint(intent).ops]
        return result

    ch.registry.before(before) if hook == "before" else ch.registry.after(after)

    @ch.on("inner", refresh=["balance"])
    def _inner():
        return ch.done()

    action = "nobody" if hook == "after_unknown" else "inner"
    cap = "bad" if hook == "after_bad_cap" else ch.registry.mint(action, {}, sub="bob")
    intent = Intent(action=action, args={}, cap=cap)

    if mode == "sync":
        @ch.on(refresh=["balance"])
        def outer():
            seen["inner"] = ch.registry.dispatch(intent, principal=Principal(id="bob"))
            return ch.done()

        cap = ch.registry.mint("outer", {}, sub="alice")
        result = ch.registry.dispatch(
            Intent(action="outer", args={}, cap=cap), principal=Principal(id="alice")
        )
    else:
        @ch.on(refresh=["balance"])
        async def outer():
            seen["inner"] = await ch.registry.async_dispatch(intent, principal=Principal(id="bob"))
            return ch.done()

        result = asyncio.run(_call(ch, "outer", "alice"))

    assert _pages(seen["inner"].ops) == []
    assert _pages(result.ops) == [_page("alice")]
    assert "ui.from_hook" not in str(result.ops)


def test_client_ops_queued_in_a_before_hook_are_in_that_calls_result():
    ch = _boot()
    ch.registry.before(lambda intent, args: state(ch).client.set("ui.from_hook", "x") and None)

    @ch.on(refresh=["balance"])
    async def show():
        return ch.done()

    result = asyncio.run(_call(ch, "show", "alice"))
    assert _pages(result.ops) == [_page("alice")]
    assert str(result.ops).count("ui.from_hook") == 1


def test_done_without_a_dispatch_refreshes_nothing():
    """Also while another visitor's action runs, and in a thread that has no context of its own."""
    ch, seen = _boot(), {}

    @ch.on(refresh=["balance"])
    def show():
        thread = threading.Thread(
            target=lambda: seen.update(ops=contextvars.Context().run(ch.done).ops)
        )
        thread.start()
        thread.join()
        return ch.done()

    result = asyncio.run(_call(ch, "show", "alice"))
    assert _pages(result.ops) == [_page("alice")]
    assert list(seen["ops"]) == []
    assert list(ch.done().ops) == []
