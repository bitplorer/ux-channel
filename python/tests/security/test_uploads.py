"""``POST /upload``: nothing of a file is read before the call is allowed, and nothing is kept after it."""

from __future__ import annotations

import asyncio
import json
import selectors
import sys
import tempfile
import time

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.testclient import TestClient

import ux_channel.asgi.upload as door
from ux_channel import ActionError, Channel, ChannelConfig, Intent, Principal, Region, Result, Uploads, morph
from ux_channel.host.uploads import shown_name

HOSTS = {"fastapi": FastAPI, "starlette": Starlette}
HEADERS = {"content-type": door.UPLOAD_TYPE, "x-channel": "1", "origin": "http://testserver", "host": "testserver"}
BIG = 1_500_000  # on disk


class Clock(asyncio.SelectorEventLoop):
    """A loop whose time goes on only when nothing else is left to do, and at once."""

    def __init__(self):
        class Selector(selectors.SelectSelector):
            def select(_, timeout=None):
                ready = super().select(0)
                if not ready and timeout:
                    self.now += timeout
                return ready

        self.now = 1000.0
        super().__init__(Selector())

    def time(self):
        return self.now


run = asyncio.run


def run_timed(main):
    """Only for files in memory: this loop does not wait for a thread."""
    with asyncio.Runner(loop_factory=Clock) as runner:
        return runner.run(main)


def head(intent, files):
    text = json.dumps({**intent, "files": [{"name": name, "size": size} for name, size in files]}).encode()
    return len(text).to_bytes(4) + text


class Post:
    """One request to the app. ``gate`` is asked before each part of the body, so a test decides what is there."""

    def __init__(self, app, parts, *, gate=None, headers=None, address="192.0.2.1"):
        self.app, self.parts, self.gate = app, list(parts), gate
        self.given = 0  # parts that the server took
        self.scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/ux-channel/upload", "raw_path": b"/ux-channel/upload", "root_path": "", "query_string": b"",
            "server": ("testserver", 80), "client": (address, 1), "state": {},
            "headers": [(k.encode(), v.encode()) for k, v in {**HEADERS, **(headers or {})}.items() if v is not None],
        }

    async def receive(self):
        if self.gate is not None:
            await self.gate(self.given)
        if self.given == len(self.parts):
            return {"type": "http.disconnect"}
        part = self.parts[self.given]
        self.given += 1
        return {"type": "http.request", "body": part, "more_body": self.given < len(self.parts)}

    async def __call__(self):
        sent = []

        async def send(message):
            sent.append(message)

        await self.app(self.scope, self.receive, send)
        self.status = sent[0]["status"]
        self.headers = {k.decode(): v.decode() for k, v in sent[0]["headers"]}
        self.result = json.loads(sent[1]["body"])
        return self


class Site:
    def __init__(self, host="fastapi", uploads=Uploads("files", max_bytes=2_000_000, max_files=2, types=(".PDF",)), **config):
        self.app = HOSTS[host]()
        self.ch = Channel.boot(self.app, host=host, config=ChannelConfig.development("s" * 40, **config))
        self.reg = self.ch.registry
        self.seen, self.who, self.fail = [], [], None

        async def add(files, note="", folder="", principal: Principal | None = None):
            for file in files:
                assert isinstance(file, UploadFile)
                self.seen.append((file.filename, await file.read(), note, folder))
            self.who.append(principal)
            if self.fail:
                raise self.fail
            return Result.success(morph("#docs", "<p>saved</p>"))

        self.ch.on("Doc.add", uploads=uploads)(add)
        self.ch.on("Doc.rename")(lambda name="": Result.success())

    def head(self, files, action="Doc.add", cap=True, args=None, once=False, **intent):
        cap = self.reg.mint(action, args or {}, once=once) if cap is True else cap
        return head({"action": action, "cap": cap, "args": args or {}, **intent}, files)

    def post(self, files, *, body=None, headers=None, gate=None, address="192.0.2.1", **intent):
        """``files``: names with their bytes."""
        parts = [self.head([(name, len(data)) for name, data in files], **intent)]
        return Post(self.app, parts + (body if body is not None else [d for _, d in files]),
                    headers=headers, gate=gate, address=address)


@pytest.fixture(autouse=True)
def stored(monkeypatch, tmp_path):
    """Each temporary file. None is open after the test, and none is left in the folder."""
    files = []

    class Watched(tempfile.SpooledTemporaryFile):
        def __init__(self, *args, **kw):
            super().__init__(*args, **kw)
            files.append(self)

    monkeypatch.setattr(door, "SpooledTemporaryFile", Watched)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    yield files
    assert [f for f in files if not f.closed] == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("host", HOSTS)
def test_files_arrive_with_the_signed_and_the_typed_values(host, stored, tmp_path):
    site = Site(host)
    on_disk = []
    first = b"x" * BIG

    async def gate(given):
        on_disk.append(len(list(tmp_path.iterdir())))

    post = run(site.post(
        [("C:\\Users\\ann\\a.pdf", first), ("../../b.PDF", b"")], body=[first[:1_200_000], first[1_200_000:]],
        args={"folder": "7"}, form={"note": "hi"}, gate=gate,
    )())
    assert (post.status, post.result["ok"], post.result["ops"][0]["target"]) == (200, True, "#docs")
    assert site.seen == [("a.pdf", first, "hi", "7"), ("b.PDF", b"", "hi", "7")]
    assert [f._rolled for f in stored] == [True, False]
    if sys.platform == "win32":  # elsewhere the file has no name in the folder
        assert max(on_disk) == 1


def test_no_file_is_an_empty_list():
    site = Site()
    assert run(site.post([])()).status == 200
    assert run(site.reg.async_dispatch(Intent("Doc.add", cap=site.reg.mint("Doc.add")))).ok
    assert site.seen == [] and len(site.who) == 2


def test_a_region_takes_files_too():
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development("s" * 40))
    seen = []

    class Docs(Region):
        def render(self, ctx):
            return f"<p>{len(seen)}</p>"

        @Region.action(name="Docs.add", uploads=Uploads("files", max_bytes=2_000_000))
        def add(self, files: list[UploadFile]):
            seen.extend(file.file.read() for file in files)

    ch.use(Docs)
    body = head({"action": "Docs.add", "cap": ch.registry.mint("Docs.add")}, [("a", BIG)])
    post = run(Post(app, [body, b"y" * BIG])())
    assert (post.status, seen) == (200, [b"y" * BIG])


def test_a_real_client_can_send_it():
    site = Site()
    body = site.head([("a.pdf", 3)]) + b"abc"
    assert TestClient(site.app).post("/ux-channel/upload", content=body, headers=HEADERS).status_code == 200
    assert site.seen[0][:2] == ("a.pdf", b"abc")


# Refused before the first byte of a file


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("headers, status", [
    ({"origin": "https://evil.example"}, 403),
    ({"x-channel": None}, 403),
    ({"content-type": "text/plain"}, 400),
    ({"content-type": "multipart/form-data; boundary=x"}, 400),
])
def test_another_site_gets_nowhere(host, headers, status):
    site = Site(host, require_channel_header=False)
    post = run(site.post([("a.pdf", b"abc")], headers=headers)())
    assert (post.status, post.given, site.who) == (status, 0, [])


def test_the_limit_per_address_comes_first():
    site = Site(address_limit_per_minute=1, address_limit_burst=1)
    assert run(site.post([("a.pdf", b"abc")])()).status == 200
    again = run(site.post([("a.pdf", b"abc")])())
    assert (again.status, again.given) == (429, 0) and int(again.headers["retry-after"]) >= 1


def refused_early(post, status, code, stored):
    run(post())
    assert (post.status, post.result["error"]["code"], post.given, stored) == (status, code, 1, [])
    return post.result["error"]


@pytest.mark.parametrize("intent, status, code", [
    ({"cap": None}, 401, "unauthorized"),
    ({"cap": "forged"}, 401, "unauthorized"),
    ({"action": "Doc.rename"}, 400, "bad_request"),
    ({"action": "Doc.none"}, 404, "not_found"),
    ({"form": {"files": "x"}}, 400, "bad_request"),
    ({"args": {"files": "x"}}, 400, "bad_request"),
    ({"idempotency_key": "k"}, 400, "bad_request"),
])
def test_a_refused_call_reads_no_file(intent, status, code, stored):
    site = Site()
    refused_early(site.post([("a.pdf", b"abc")], **intent), status, code, stored)
    assert site.who == []


def test_the_rules_for_the_files_hold_before_they_are_read(stored):
    site = Site()
    files = [("a.exe", 5), ("b.pdf", 2_000_001), ("c.pdf", 1)]
    error = refused_early(Post(site.app, [site.head(files), b"x"]), 422, "validation", stored)
    assert error["fields"] == {"files": ["at most 2 files", "a.exe: only .pdf", "b.pdf: larger than 2 MB"]}


def test_a_role_and_the_visitor_limit_hold_before_the_files(stored):
    site = Site(rate_limit_per_minute=1, rate_limit_burst=1)
    site.reg.auth_resolver = lambda request: Principal(id="ann", claims={"roles": ["guest"]})
    site.ch.on("Doc.sign", roles=["boss"], uploads=Uploads("files", max_bytes=9))(lambda files: Result.success())
    refused_early(site.post([("a", b"abc")], action="Doc.sign"), 403, "forbidden", stored)
    assert run(site.post([])()).status == 200
    refused_early(site.post([("a.pdf", b"abc")]), 429, "rate_limited", stored)


def test_a_cap_that_covers_the_form_cannot_cover_a_file(stored):
    site = Site()
    site.reg.verify_form_in_cap = True
    refused_early(site.post([("a.pdf", b"abc")]), 401, "unauthorized", stored)


@pytest.mark.parametrize("body, status", [
    ([b"\x00\x00"], 400),
    ([(300_000).to_bytes(4), b"{"], 413),
    ([(2).to_bytes(4) + b"[]"], 400),
    ([head({"action": "Doc.add"}, [("a", -1)])], 400),
    ([head({"action": "Doc.add"}, [("a", True)])], 400),
    ([head({"action": "Doc.add"}, [(None, 1)])], 400),
    ([head({"action": "Doc.add"}, [("a", "1")])], 400),
    ([head({}, [])], 400),
])
def test_what_is_not_an_upload_is_refused(body, status, stored):
    post = run(Post(Site().app, body)())
    assert (post.status, stored) == (status, [])


def test_a_content_length_that_says_otherwise_is_refused(stored):
    site = Site()
    start = site.head([("a.pdf", 3)])
    for length, status in ((len(start) + 3, 200), (len(start) + 4, 400), (len(start), 400)):
        post = run(Post(site.app, [start, b"abc"], headers={"content-length": str(length)})())
        assert (post.status, post.given) == (status, 2 if status == 200 else 1)
    assert len(site.seen) == 1


# All or nothing


@pytest.mark.parametrize("body, status", [
    ([b"ab", b""], 400),  # too few
    ([b"abc", b"d"], 400),  # too many
    ([b"abcd"], 400),
])
def test_other_bytes_than_announced_are_refused_and_the_cap_still_works(body, status):
    site = Site()
    cap = site.reg.mint("Doc.add", once=True)
    post = run(site.post([("a.pdf", b"abc")], body=body, cap=cap)())
    assert (post.status, post.result["error"]["code"], site.who) == (status, "bad_request", [])
    assert run(site.post([("a.pdf", b"abc")], cap=cap)()).status == 200
    again = run(site.post([("a.pdf", b"xyz")], cap=cap)())  # not silently: this file was not used
    assert (again.status, "already used" in again.result["error"]["message"]) == (401, True)
    assert len(site.who) == 1


def test_a_visitor_who_leaves_leaves_nothing(stored):
    site = Site(max_uploads=1)

    async def leaves(given):
        if given == 2:
            post.parts = post.parts[:2]

    post = site.post([("a.pdf", b"x" * BIG)], body=[b"x" * (BIG - 1), b"x"], gate=leaves)
    run(post())
    assert (post.result["error"]["code"], stored[0]._rolled, site.who) == ("cancelled", True, [])
    assert run(site.post([("a.pdf", b"abc")])()).status == 200  # its place is free


@pytest.mark.parametrize("fail, status", [(ActionError("conflict", "no"), 409), (RuntimeError("x"), 500)])
def test_a_failed_action_keeps_no_file(fail, status, stored):
    site = Site(max_uploads=1)
    site.fail = fail
    for _ in range(2):
        assert run(site.post([("a.pdf", b"x" * BIG)])()).status == status
    assert len(stored) == 2


def test_a_full_disk_is_an_answer(monkeypatch):
    site = Site(max_uploads=1)

    class Full(door.SpooledTemporaryFile):
        def write(self, data):
            raise OSError(28, "No space left on device")

        def close(self):  # writes what is left
            super().close()
            raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(door, "SpooledTemporaryFile", Full)
        post = run(site.post([("a.pdf", b"abc")])())
    assert (post.status, post.result["error"]["code"], site.who) == (503, "unavailable", [])
    assert run(site.post([("a.pdf", b"abc")])()).status == 200


def test_a_cancelled_request_closes_the_files(stored):
    site = Site(max_uploads=1)

    async def main():
        half = asyncio.Event()

        async def gate(given):
            if given == 2:
                half.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(site.post([("a.pdf", b"x" * BIG)], body=[b"x" * (BIG - 1), b"x"], gate=gate)())
        await half.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await site.reg.join_actions(5)

    run(main())
    assert stored[0].closed and site.who == []
    assert run(site.post([("a.pdf", b"abc")])()).status == 200


# Time


def drip(size, every):
    """``size`` bytes that come one by one, each after ``every`` seconds."""
    async def gate(given):
        if given:
            await asyncio.sleep(every)

    return [b"x"] * size, gate


@pytest.mark.parametrize("every, status", [(31, 504), (29, 504), (0.5, 200)])
def test_neither_silence_nor_a_byte_now_and_then_holds_a_place(every, status):
    site = Site(max_uploads=1)
    body, gate = drip(40, every)
    post = site.post([("a.pdf", b"x" * 40)], body=body, gate=gate)

    async def main():
        start = asyncio.get_running_loop().time()
        await post()
        return asyncio.get_running_loop().time() - start

    took = run_timed(main())
    assert post.status == status
    assert took == pytest.approx(30 if status == 504 else 20, abs=0.1)
    assert run(site.post([("a.pdf", b"abc")])()).status == 200


def test_the_longest_time_follows_from_the_size():
    """At the lowest speed an upload may go on, and after what came fast nobody waits longer than 30 seconds."""
    site = Site(upload_min_bytes_per_s=10_000)

    def took(every, parts):
        async def gate(given):
            if given > 1:
                await asyncio.sleep(every if given <= parts else 10_000)

        data = b"x" * 100_000
        post = site.post([("a.pdf", data * 10)], body=[data] * 10, gate=gate)

        async def main():
            start = asyncio.get_running_loop().time()
            await post()
            return post.status, asyncio.get_running_loop().time() - start

        return run_timed(main())

    assert took(10, 99) == (200, pytest.approx(90, abs=0.1))  # 1 MB in 90 s
    assert took(14, 99) == (504, pytest.approx(110, abs=0.1))  # 800 kB after 98 s: allowed until 80 + 30
    assert took(1, 5) == (504, pytest.approx(34, abs=0.1))  # 500 kB in 4 s, then silence


# Places


def places(site, wanted):
    """Start uploads one after the other, ``(address, user)``; their statuses while all others wait for bytes."""
    async def main():
        go, waiting = asyncio.Event(), []

        async def one(address, user):
            here = asyncio.Event()

            async def gate(given):
                if given == 1:
                    here.set()
                    await go.wait()

            post = site.post([("a.pdf", b"abc")], address=address, headers={"x-user": user}, gate=gate)
            task = asyncio.create_task(post())
            await asyncio.wait({task, asyncio.create_task(here.wait())}, return_when=asyncio.FIRST_COMPLETED)
            waiting.append(task)
            return post.status if task.done() else None

        said = [await one(*who) for who in wanted]
        go.set()
        return said, [(await task).status for task in waiting]

    return run(main())


def test_a_visitor_has_two_places_signed_in_or_not():
    site = Site()
    site.reg.auth_resolver = lambda r: (
        Principal(id=u, guest=u.startswith("guest")) if (u := r.headers.get("x-user")) else None
    )
    a, b = "192.0.2.1", "192.0.2.2"
    said, ended = places(site, [
        (a, None), (a, "guest1"), (a, "guest2"),  # not signed in: the address, not the id
        (b, None),
        (a, "ann"), (b, "ann"), ("192.0.2.3", "ann"),  # signed in: the person, from anywhere
        (a, "bob"),
    ])
    assert said == [None, None, 429, None, None, None, 429, None]
    assert ended == [200, 200, 429, 200, 200, 200, 429, 200]
    assert places(site, [(a, None), (a, None)]) == ([None, None], [200, 200])  # all given back


def test_the_process_has_a_limit_and_a_waiting_upload_does_not_stop_an_action():
    site = Site(max_uploads=2, max_in_flight=1)

    async def main():
        go = asyncio.Event()
        here = [asyncio.Event(), asyncio.Event()]

        def gate(n):
            async def wait(given):
                if given == 1:
                    here[n].set()
                    await go.wait()
            return wait

        tasks = [asyncio.create_task(site.post([("a.pdf", b"abc")], address=f"192.0.2.{n}", gate=gate(n))()) for n in (0, 1)]
        for event in here:
            await event.wait()
        full = await site.post([("a.pdf", b"abc")], address="192.0.2.9")()
        other = await site.reg.async_dispatch(Intent("Doc.rename", cap=site.reg.mint("Doc.rename")))
        go.set()
        return full, other, sorted([(await t).status for t in tasks])

    full, other, ended = run(main())
    assert (full.status, full.given, full.result["error"]["retryable"]) == (503, 1, True)
    assert other.ok
    assert set(ended) <= {200, 429} and 200 in ended  # both ask for the one slot, after their bytes


def test_the_slot_of_max_in_flight_is_asked_for_after_the_bytes():
    site = Site(max_in_flight=1)

    async def main():
        async def gate(given):
            if given == 1:
                assert site.reg._bulkhead.try_acquire()

        return await site.post([("a.pdf", b"abc")], gate=gate)()

    post = run(main())
    assert (post.status, post.result["error"]["code"], site.who) == (429, "rate_limited", [])


# What changes while the bytes come


def meanwhile(site, change, **intent):
    async def gate(given):
        if given == 1:
            change()

    return run(site.post([("a.pdf", b"abc")], gate=gate, **intent)())


@pytest.fixture
def signed_in():
    site = Site()
    site.now = Principal(id="ann", claims={"roles": ["boss"], "tenant_id": "a"})
    site.reg.auth_resolver = lambda request: site.now
    site.ch.on("Doc.sign", roles=["boss"], uploads=Uploads("files", max_bytes=9))(
        lambda files, principal: site.who.append(principal) or Result.success()
    )
    return site


@pytest.mark.parametrize("now, code", [
    (None, "unauthorized"),
    (Principal(id="bob", claims={"roles": ["boss"], "tenant_id": "a"}), "unauthorized"),
    (Principal(id="ann", claims={"roles": ["boss"], "tenant_id": "b"}), "unauthorized"),
    (Principal(id="ann", claims={"tenant_id": "a"}), "forbidden"),
])
def test_a_sign_out_or_a_lost_role_holds_for_a_running_upload(signed_in, now, code):
    cap = signed_in.reg.mint("Doc.sign", once=True)
    before = signed_in.now
    post = meanwhile(signed_in, lambda: setattr(signed_in, "now", now), action="Doc.sign", cap=cap)
    assert (post.result["error"]["code"], post.given, signed_in.who) == (code, 2, [])
    signed_in.now = before
    assert meanwhile(signed_in, lambda: None, action="Doc.sign", cap=cap).status == 200  # not used up


def test_a_resolver_that_fails_after_the_bytes_refuses(signed_in):
    def broken(request):
        raise RuntimeError("session store down")

    post = meanwhile(signed_in, lambda: setattr(signed_in.reg, "auth_resolver", broken), action="Doc.sign")
    assert (post.status, signed_in.who) == (401, []) and "store" not in str(post.result)


def test_the_action_gets_the_principal_of_now(signed_in):
    now = Principal(id="ann", claims={"roles": ["boss", "auditor"], "tenant_id": "a"})
    assert meanwhile(signed_in, lambda: setattr(signed_in, "now", now), action="Doc.sign").status == 200
    assert signed_in.who == [now]


def test_a_rule_of_the_process_is_asked_again(signed_in, monkeypatch):
    class Engine:
        allowed = True

        def check_action(self, intent, principal):
            return self.allowed, "closed for today"

    engine = Engine()
    monkeypatch.setattr("ux_channel.security.policy.get_policy", lambda: engine)
    post = meanwhile(signed_in, lambda: setattr(engine, "allowed", False), action="Doc.sign")
    assert (post.status, signed_in.who) == (403, [])


def test_a_guest_whose_id_changes_with_each_question_can_upload():
    site = Site()
    ids = iter(range(9))
    site.reg.auth_resolver = lambda request: Principal(id=f"guest{next(ids)}", guest=True)
    assert run(site.post([("a.pdf", b"abc")])()).status == 200
    assert site.who[0].id == "guest0"


@pytest.mark.parametrize("cek", ["off", "require"])
def test_a_cap_counts_when_the_upload_starts_and_one_for_one_use_also_at_its_end(cek, monkeypatch):
    site = Site(cek=cek, max_cap_age=60)
    now = time.time

    def later(seconds=3600):
        if cek == "require":
            site.reg._caps.host.caps.now_fn = lambda: now() + seconds
        else:
            monkeypatch.setattr(time, "time", lambda: now() + seconds)

    assert meanwhile(site, later).status == 200
    later(0)
    post = meanwhile(site, later, once=True)
    assert (post.status, post.result["error"]["code"], len(site.who)) == (401, "cap_expired", 1)


# The other doors


@pytest.mark.parametrize("value", ["x", {}, {"filename": "a.pdf"}, [{"name": "a.pdf"}]])
@pytest.mark.parametrize("where", ["form", "args"])
def test_no_other_door_takes_a_value_for_the_files(where, value):
    site = Site()
    args = {"files": value} if where == "args" else {}
    intent = Intent("Doc.add", args=args, cap=site.reg.mint("Doc.add", args), form={"files": value} if not args else None)
    result = site.reg.dispatch(intent)
    assert (result.error.code, site.who) == ("validation", [])


@pytest.mark.parametrize("host", HOSTS)
def test_the_same_rules_hold_for_a_form(host, monkeypatch):
    pytest.importorskip("python_multipart")
    opened = []
    make = UploadFile.__init__
    monkeypatch.setattr(UploadFile, "__init__", lambda self, *a, **k: make(self, *a, **k) or opened.append(self))
    site = Site(host, max_request_bytes=4_000_000)
    client = TestClient(site.app, follow_redirects=False, headers={
        "accept": "text/html", "origin": "http://testserver", "sec-fetch-site": "same-origin",
    })

    def post(files, action="Doc.add"):
        data = {"_ux_action": action, "_ux_cap": site.reg.mint(action), "note": "hi"}
        answer = client.post("/ux-channel/action", data=data, files=files)
        assert opened and all(f.file.closed for f in opened)
        return answer

    assert post([("files", ("..\\a.pdf", b"x" * BIG, "text/html"))]).status_code == 303
    assert site.seen == [("a.pdf", b"x" * BIG, "hi", "")]
    empty = "".join(
        f'--x\r\nContent-Disposition: form-data; name="{name}"{more}\r\n\r\n{value}\r\n' for name, value, more in [
            ("_ux_action", "Doc.add", ""), ("_ux_cap", site.reg.mint("Doc.add"), ""), ("files", "", '; filename=""'),
        ]
    ) + "--x--\r\n"  # what a browser sends for a field without a file
    form = {"content-type": "multipart/form-data; boundary=x"}
    assert client.post("/ux-channel/action", content=empty, headers=form).status_code == 303
    assert len(site.seen) == 1 and len(site.who) == 2
    assert "a.exe: only .pdf" in post([("files", ("a.exe", b"x"))]).text
    assert "at most 2 files" in post([("files", (f"{n}.pdf", b"x")) for n in "abc"]).text
    assert "takes no file" in post([("other", ("a.pdf", b"x"))]).text
    assert "takes no file" in post([("name", ("a.pdf", b"x"))], action="Doc.rename").text
    assert post([("_ux_target", ("a.pdf", b"x" * BIG)), ("_ux_target", ("a.pdf", b"x"))]).status_code == 400
    assert len(site.who) == 2


# What the app writes


@pytest.mark.parametrize("wrong", [
    {"field": "a b", "max_bytes": 1}, {"field": "_x", "max_bytes": 1}, {"field": "f", "max_bytes": 0},
    {"field": "f", "max_bytes": 1.5}, {"field": "f", "max_bytes": True}, {"field": "f", "max_bytes": 1, "max_files": 0},
    {"field": "f", "max_bytes": 1, "types": ".pdf"}, {"field": "f", "max_bytes": 1, "types": ("pdf",)},
])
def test_a_rule_that_cannot_be_meant_is_refused(wrong):
    with pytest.raises(ValueError, match="Uploads: "):
        Uploads(**wrong)


def test_the_largest_size_has_to_be_written():
    with pytest.raises(TypeError, match="max_bytes"):
        Uploads("files")


def test_the_handler_needs_the_parameter_and_a_new_handler_its_own_rule():
    site = Site()
    with pytest.raises(TypeError, match="no parameter 'files'"):
        site.ch.on("Doc.typo", uploads=Uploads("files", max_bytes=1))(lambda file: None)
    with pytest.raises(TypeError, match="uploads must be an Uploads"):
        site.ch.on("Doc.typo", uploads=("files", 1))(lambda files: None)
    site.ch.on("Doc.add", replace=True)(lambda files=(): Result.success())
    assert run(site.post([("a.pdf", b"abc")])()).status == 400


@pytest.mark.parametrize("name, shown", [
    ("a.pdf", "a.pdf"), ("/etc/passwd", "passwd"), ("C:\\x\\b.png", "b.png"), ("a/", "file"), ("..", "file"),
    ("", "file"), (None, "file"), ("a\r\nb\0.pdf", "ab.pdf"), ("a\u202egnp.exe", "agnp.exe"), ("a\u061cb.pdf", "ab.pdf"),
    ("रसीद\u200d.pdf", "रसीद\u200d.pdf"), ("x" * 300 + ".pdf", "x" * 251 + ".pdf"), ("a\ud800.pdf", "a.pdf"),
])
def test_a_name_is_only_text_to_show(name, shown):
    assert shown_name(name) == shown
