"""Once a dispatch has ended, nothing copied from it carries identity (#155)."""
from __future__ import annotations

import asyncio
import contextvars
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress

import pytest

from ux_channel import Channel, state
from ux_channel.host.config import ChannelConfig
from ux_channel.host.context import Principal, current_verified
from ux_channel.host.ssr_state import NoSessionSubject, no_visitor, reading_as
from ux_channel.protocol.types import Intent

SECRET = "dev-secret-key-32chars-minimum!!!!"


@pytest.fixture
def ch():
    channel = Channel.boot(config=ChannelConfig.development(secret=SECRET))
    note = state(channel).session("note", "none")

    @channel.region("note")
    def _note(ctx):
        return f"{ctx.principal.id} reads {note.get()}"

    return channel


def _intent(ch, action, who):
    return Intent(action=action, args={}, cap=ch.registry.mint(action, {}, sub=who))


async def _call(ch, action, who):
    return await ch.registry.async_dispatch(_intent(ch, action, who), principal=Principal(id=who))


def test_a_shared_worker_does_not_read_the_session_of_the_caller_that_started_it(ch):
    note = state(ch).session("note", "none")

    async def main():
        jobs, workers = asyncio.Queue(), []

        async def work():
            while True:
                who, answer = await jobs.get()
                answer.set_result(ch.done(refresh=["note"], principal=who))

        @ch.on("start")
        async def start():
            note.set("secret of alice")
            workers.append(asyncio.create_task(work()))

        @ch.on("ask")
        async def ask(ctx):
            answer = asyncio.get_running_loop().create_future()
            await jobs.put((ctx.principal, answer))
            return await answer

        assert (await _call(ch, "start", "alice")).ok
        result = await _call(ch, "ask", "bob")
        workers[0].cancel()
        return result

    html = str(asyncio.run(main()).ops)
    assert "bob reads none" in html


@pytest.mark.parametrize("where", ["task", "same_thread"])
def test_a_late_job_reads_defaults_and_cannot_write(ch, where):
    note = state(ch).session("note", "none")
    seen = {}

    def late():
        seen["verified"], seen["read"] = current_verified(), note.get()
        with pytest.raises(NoSessionSubject):
            note.set("written later")

    if where == "same_thread":
        jobs = []

        @ch.on("save")
        def save():
            note.set("secret of alice")
            jobs.append(pool.submit(contextvars.copy_context().run, late))

        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(
                ch.registry.dispatch, _intent(ch, "save", "alice"), principal=Principal(id="alice")
            ).result()
            jobs[0].result()
    else:
        async def main():
            go, tasks = asyncio.Event(), []

            async def wait():
                await go.wait()
                late()

            @ch.on("save")
            async def save():
                note.set("secret of alice")
                tasks.append(asyncio.create_task(wait()))

            result = await _call(ch, "save", "alice")
            go.set()
            await tasks[0]
            return result

        result = asyncio.run(main())
    assert result.ok, result
    assert seen == {"verified": None, "read": "none"}


@pytest.mark.parametrize("child", ["task", "to_thread"])
def test_work_the_action_waits_for_still_has_its_cap(ch, child):
    note = state(ch).session("note", "none")

    @ch.on(refresh=["note"])
    async def save():
        async def work():
            note.set("from the child")

        if child == "task":
            await asyncio.create_task(work())
        else:
            await asyncio.to_thread(note.set, "from the child")
        return ch.done()

    result = asyncio.run(_call(ch, "save", "alice"))
    assert "alice reads from the child" in str(result.ops)


@pytest.mark.parametrize("hook", ["before", "after"])
def test_the_hooks_of_an_inner_call_do_not_see_the_outer_cap(ch, hook):
    """A before-hook runs before the inner Cap is bound; after a refused Cap there is none."""
    seen = []

    def look(intent, _other):
        if intent.action == "inner":
            seen.append(current_verified())

    getattr(ch.registry, hook)(look)

    @ch.on("inner")
    async def inner():
        return None

    @ch.on("outer")
    async def outer():
        cap = "bad" if hook == "after" else ch.registry.mint("inner", {}, sub="bob")
        await ch.registry.async_dispatch(
            Intent(action="inner", args={}, cap=cap), principal=Principal(id="bob")
        )
        assert current_verified().subject == "alice"
        return ch.done()

    assert asyncio.run(_call(ch, "outer", "alice")).ok
    assert seen == [None]


@pytest.fixture
def who(ch):
    """``whoami`` answers with its principal; the resolver reads it from the request."""
    ch.registry.auth_resolver = lambda request: Principal(id=request) if request else None

    @ch.on("whoami")
    def whoami(ctx):
        principal = getattr(ctx, "principal", None)
        return ch.done(meta={"who": getattr(principal, "id", None)})

    @ch.on("private", auth=True)
    def private():
        return ch.done()

    return ch


def _start(ch, body, *, wait):
    """Run ``body`` in a task that alice's action starts, during or after that action."""
    out = []

    async def main():
        go, tasks = asyncio.Event(), []

        async def job():
            await go.wait()
            out.append(await body())

        @ch.on("start")
        async def start():
            tasks.append(asyncio.create_task(job()))
            if wait:
                go.set()
                await tasks[0]

        result = await ch.registry.async_dispatch(_intent(ch, "start", "alice"), request="alice")
        go.set()
        await tasks[0]
        return result

    assert asyncio.run(main()).ok
    return out[0]


def _unnamed(ch, action):
    return Intent(action=action, args={}, cap=ch.registry.mint(action, {}))


def _who(result):
    assert result.ok, result
    return result.meta["who"]


@pytest.mark.parametrize("wait", [True, False], ids=["awaited", "late"])
def test_a_dispatch_from_a_task_has_the_callers_identity_only_until_it_ends(who, wait):
    result = _start(who, lambda: who.registry.async_dispatch(_unnamed(who, "whoami")), wait=wait)
    assert _who(result) == ("alice" if wait else None)


@pytest.mark.parametrize("wait", [True, False], ids=["awaited", "late"])
def test_an_auth_action_refuses_a_late_task_without_a_principal(who, wait):
    result = _start(who, lambda: who.registry.async_dispatch(_unnamed(who, "private")), wait=wait)
    assert result.ok is wait
    assert wait or result.error.code == "unauthorized"


def test_a_late_task_names_the_principal_itself(who):
    async def body():
        return await who.registry.async_dispatch(
            _unnamed(who, "whoami"), principal=Principal(id="alice")
        )

    assert _who(_start(who, body, wait=False)) == "alice"


@pytest.mark.parametrize("wait", [True, False], ids=["awaited", "late"])
def test_a_dispatch_with_a_request_of_its_own_runs_for_that_request(who, wait):
    async def body():
        return await who.registry.async_dispatch(_unnamed(who, "whoami"), request="bob")

    assert _who(_start(who, body, wait=wait)) == "bob"


def test_a_late_job_on_the_same_thread_dispatches_as_nobody(who):
    jobs = []

    @who.on("save")
    def save():
        call = contextvars.copy_context().run
        jobs.append(pool.submit(call, who.registry.dispatch, _unnamed(who, "whoami")))

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(
            who.registry.dispatch, _intent(who, "save", "alice"), principal=Principal(id="alice")
        ).result()
        late = jobs[0].result()
    assert first.ok, first
    assert _who(late) is None


def test_a_request_ends_with_its_dispatch(who):
    calls = [{"request": "alice"}, {"request": "alice"}, {}]
    results = [who.registry.dispatch(_unnamed(who, "whoami"), **call) for call in calls]
    assert [_who(result) for result in results] == ["alice", "alice", None]


@pytest.fixture
def notes(ch):
    """Alice and Bob each have a stored note; ``peek`` answers with the caller's own."""
    note = state(ch).session("note", "none")

    @ch.on("write")
    def write(ctx):
        note.set(f"secret of {ctx.verified.subject}")

    @ch.on("peek")
    def peek():
        return ch.done(meta={"note": note.get()})

    for who in ("alice", "bob"):
        assert asyncio.run(_call(ch, "write", who)).ok
    return note


@pytest.mark.parametrize("request_open", [True, False], ids=["request_open", "request_ended"])
def test_a_late_task_does_not_read_as_the_visitor_of_its_request(ch, notes, request_open):
    """A host may wrap each request, also a WebSocket, in ``reading_as``."""
    seen = {}

    async def main():
        go, tasks = asyncio.Event(), []

        async def late():
            await go.wait()
            with no_visitor():  # as a push does
                seen["push"] = notes.get()
            seen["read"] = notes.get()
            seen["region"] = str(ch.done(refresh=["note"], principal=Principal(id="bob")).ops)
            answer = await ch.registry.async_dispatch(_unnamed(ch, "peek"))
            seen["dispatch"] = answer.meta["note"]
            seen["read after it"] = notes.get()
            with reading_as("bob"):
                seen["own reading_as"] = notes.get()

        @ch.on("start")
        async def start():
            tasks.append(asyncio.create_task(late()))

        with reading_as("alice"):
            assert (await _call(ch, "start", "alice")).ok
            seen["rest of the page"] = notes.get()
            if request_open:
                go.set()
                await tasks[0]
        go.set()
        await tasks[0]

    asyncio.run(main())
    assert "bob reads none" in seen.pop("region")
    assert seen == {
        "rest of the page": "secret of alice",
        "push": "none",
        "read": "none",
        "dispatch": "none",
        "read after it": "none",
        "own reading_as": "secret of bob",
    }


@pytest.mark.parametrize("where", ["task", "to_thread"])
def test_a_task_of_a_page_get_reads_as_the_visitor_until_the_request_ends(notes, where):
    seen = []

    async def main():
        first, go = asyncio.Event(), asyncio.Event()

        async def read():
            seen.append(await asyncio.to_thread(notes.get) if where == "to_thread" else notes.get())

        async def job():
            await read()
            first.set()
            await go.wait()
            await read()

        with reading_as("alice"):
            task = asyncio.create_task(job())
            await first.wait()
        go.set()
        await task

    asyncio.run(main())
    assert seen == ["secret of alice", "none"]


def test_reading_as_inside_another_gives_the_outer_visitor_back(notes):
    with reading_as("alice"):
        with reading_as("bob"):
            assert notes.get() == "secret of bob"
        assert notes.get() == "secret of alice"
    assert notes.get() == "none"


@pytest.mark.parametrize("inside", ["reading_as", "no_visitor", "dispatch"])
def test_leaving_a_block_does_not_bring_the_ended_callers_identity_back(ch, notes, inside):
    """Alice's action ends while her worker is inside the block; her request stays open."""
    seen = {}

    async def main():
        entered, ended, tasks = asyncio.Event(), asyncio.Event(), []

        async def hold():
            entered.set()
            await ended.wait()
            seen["inside"] = notes.get()

        @ch.on("hold")
        async def hold_action():
            await hold()

        @ch.on("whoami")
        def whoami(ctx):
            return ch.done(meta={"who": getattr(ctx.principal, "id", None)})

        async def work():
            if inside == "dispatch":
                assert (await _call(ch, "hold", "bob")).ok
            else:
                with reading_as("bob") if inside == "reading_as" else no_visitor():
                    await hold()
            seen["after"] = notes.get()
            seen["who"] = _who(await ch.registry.async_dispatch(_unnamed(ch, "whoami")))

        @ch.on("start")
        async def start():
            tasks.append(asyncio.create_task(work()))
            await entered.wait()

        with reading_as("alice"):
            assert (await _call(ch, "start", "alice")).ok
            ended.set()
            await tasks[0]
            seen["page"] = notes.get()

    asyncio.run(main())
    assert seen == {
        "inside": "none" if inside == "no_visitor" else "secret of bob",
        "after": "none",
        "who": None,
        "page": "secret of alice",
    }


def test_a_streamed_body_reads_its_visitor_after_a_dispatch_of_its_page(ch, notes):
    async def body():
        for _ in range(2):
            yield notes.get()
            assert (await _call(ch, "peek", "bob")).meta["note"] == "secret of bob"

    async def main():
        with reading_as("alice"):
            assert (await _call(ch, "peek", "bob")).ok
            return [chunk async for chunk in body()]

    assert asyncio.run(main()) == ["secret of alice"] * 2


def test_a_dispatch_that_outlives_the_one_that_started_it_does_not_read_its_visitor(ch, notes):
    """The inner dispatch is still open and has no subject; alice's around it has ended."""
    seen = []

    async def main():
        entered, ended, tasks = asyncio.Event(), asyncio.Event(), []

        @ch.on("inner")
        async def inner():
            seen.append(notes.get())
            entered.set()
            await ended.wait()
            seen.append(notes.get())

        @ch.on("outer")
        async def outer():
            tasks.append(asyncio.create_task(ch.registry.async_dispatch(_unnamed(ch, "inner"))))
            await entered.wait()

        with reading_as("alice"):
            assert (await _call(ch, "outer", "alice")).ok
            ended.set()
            assert (await tasks[0]).ok

    asyncio.run(main())
    assert seen == ["secret of alice", "none"]


def test_only_what_the_ended_inner_dispatch_started_loses_the_visitor(ch, notes):
    seen = {}

    async def main():
        ended, tasks = asyncio.Event(), []

        async def leaf():
            await ended.wait()
            seen["task of a task"] = notes.get()

        async def late():
            tasks.append(asyncio.create_task(leaf()))
            await ended.wait()
            seen["task"] = notes.get()

        def job():
            seen["thread job"] = notes.get()

        @ch.on("inner")
        async def inner():
            tasks.append(asyncio.create_task(late()))
            await asyncio.sleep(0)  # late() starts its own task
            tasks.append(contextvars.copy_context())

        @ch.on("outer")
        async def outer():
            assert (await ch.registry.async_dispatch(_unnamed(ch, "inner"))).ok
            ended.set()
            for work in list(tasks):
                if isinstance(work, contextvars.Context):
                    await asyncio.to_thread(work.run, job)
                else:
                    await work
            seen["outer handler"] = notes.get()

        with reading_as("alice"):
            assert (await ch.registry.async_dispatch(_unnamed(ch, "outer"))).ok
            seen["page"] = notes.get()

    asyncio.run(main())
    assert seen == {
        "task of a task": "none",
        "task": "none",
        "thread job": "none",
        "outer handler": "secret of alice",
        "page": "secret of alice",
    }


def test_a_generator_finished_outside_its_block_reads_defaults(notes):
    def body():
        while True:
            yield notes.get()

    with reading_as("alice"):
        chunks = body()
        assert next(chunks) == "secret of alice"
    assert next(chunks) == "none"


def test_a_request_given_inside_a_handler_ends_with_its_dispatch(who):
    seen = []

    async def main():
        go, tasks = asyncio.Event(), []

        async def late():
            await go.wait()
            seen.append(_who(await who.registry.async_dispatch(_unnamed(who, "whoami"))))

        @who.on("start")
        async def start():
            seen.append(_who(await who.registry.async_dispatch(_unnamed(who, "whoami"), request="alice")))
            tasks.append(asyncio.create_task(late()))

        assert (await who.registry.async_dispatch(_unnamed(who, "start"))).ok
        go.set()
        await tasks[0]

    asyncio.run(main())
    assert seen == ["alice", None]


HOSTS = ["fastapi", "fastapi batch", "starlette", "core"]


def _host(ch, kind):
    """The ASGI app of a host, with a page of its own on FastAPI."""
    if kind == "core":
        from ux_channel.asgi.core import handle_action_asgi

        return lambda *asgi: handle_action_asgi(*asgi, ch.registry, config=ch.config)
    if kind == "starlette":
        applications = pytest.importorskip("starlette.applications")
        from ux_channel.asgi.starlette import mount_channel_starlette

        app = applications.Starlette()
        mount_channel_starlette(app, ch.registry, config=ch.config)
        return app
    fastapi = pytest.importorskip("fastapi")
    from ux_channel.asgi.fastapi import mount_channel

    app = fastapi.FastAPI()
    mount_channel(app, ch.registry, config=ch.config)

    async def page(request):
        await ch.registry.async_dispatch(_unnamed(ch, "see"), request=request)
        assert request.headers["x-user"] == "alice"
        await ch.registry.async_dispatch(_unnamed(ch, "see"), request=request)
        return fastapi.Response()

    app.add_route("/page", page, methods=["POST"])
    return app


def _alice_then_nobody(ch, app, path, intent, accept="application/json"):
    """Alice's request. Then a dispatch without a request, in a task started where uvicorn starts
    the next request of the connection: in the task that sends Alice's answer, once it is complete.
    """
    seen, status = [], []
    ch.registry.auth_resolver = lambda r: Principal(id=r.headers.get("x-user")) if r else None

    def note(ctx):
        seen.append(ctx.principal and ctx.principal.id)

    ch.on("see")(note)

    @ch.on("boom")
    async def boom(ctx):
        note(ctx)
        raise RuntimeError("boom")

    @ch.on("cancelled")
    async def cancelled(ctx):
        note(ctx)
        raise asyncio.CancelledError

    async def main():
        following = []

        def start_next():
            following.append(asyncio.create_task(ch.registry.async_dispatch(_unnamed(ch, "see"))))

        body = _unnamed(ch, intent).to_dict()
        body = json.dumps({"batch": [body, body]} if path.endswith("batch") else body).encode()

        messages = [{"type": "http.request", "body": body, "more_body": False}]

        async def receive():
            if not messages:  # the client stays connected
                await asyncio.Event().wait()
            return messages.pop()

        async def send(message):
            if message["type"] == "http.response.start":
                status.append(message["status"])
            elif not message.get("more_body"):
                start_next()

        headers = {"x-user": "alice", "x-channel": "1", "content-type": "application/json", "accept": accept}
        scope = {
            "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": path,
            "raw_path": path.encode(), "root_path": "", "query_string": b"", "client": ("127.0.0.1", 1),
            "server": ("app.test", 80), "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
        with suppress(asyncio.CancelledError):
            await app(scope, receive, send)
        if not following:  # no answer: the call was cancelled
            start_next()
        (task,) = following
        assert (await task).ok

    asyncio.run(main())
    return seen, status


@pytest.mark.parametrize("accept", ["application/json", "text/event-stream", "text/html"])
@pytest.mark.parametrize("host", HOSTS)
def test_the_next_request_of_the_connection_does_not_get_the_caller(ch, host, accept):
    path = "/ux-channel/batch" if host == "fastapi batch" else "/ux-channel/action"
    seen, status = _alice_then_nobody(ch, _host(ch, host), path, "see", accept)
    assert status == [200]
    assert seen == ["alice"] * (2 if host == "fastapi batch" else 1) + [None]


@pytest.mark.parametrize("ending", ["boom", "cancelled"])
@pytest.mark.parametrize("host", HOSTS)
def test_nor_after_an_error_or_a_cancelled_call(ch, host, ending):
    path = "/ux-channel/batch" if host == "fastapi batch" else "/ux-channel/action"
    seen, status = _alice_then_nobody(ch, _host(ch, host), path, ending)
    assert status == ([] if ending == "cancelled" else [500])
    assert set(seen[:-1]) == {"alice"} and seen[-1] is None


def test_nor_after_a_page_that_dispatches_and_reads_its_request(ch):
    seen, status = _alice_then_nobody(ch, _host(ch, "fastapi"), "/page", "see")
    assert (seen, status) == (["alice", "alice", None], [200])
