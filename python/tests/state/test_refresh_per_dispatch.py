"""What ch.done() refreshes, and for whom, belongs to one dispatch, never to another visitor's."""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ux_channel import Channel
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
def test_done_in_a_task_or_thread_the_handler_waits_for(first, child):
    ch, gate = _boot(), Gate()

    @ch.on(refresh=["balance"])
    async def show(who: str):
        if child == "to_thread":
            return await asyncio.to_thread(lambda: (gate.wait(who), ch.done())[1])

        async def work():
            await gate.await_(who)
            return ch.done()

        return await asyncio.create_task(work())

    _each_gets_its_own(
        asyncio.run(_overlap(gate, first, lambda who: _call(ch, "show", who, who=who)))
    )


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
