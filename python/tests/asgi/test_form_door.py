"""What a browser without ux-channel.js gets from /action: one run per once-Cap, a page back, its text kept."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import HTMLResponse
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Intent, Principal, Result, Uploads, navigate

pytest.importorskip("python_multipart")

URL = "/ux-channel/action"
SHOP = "http://testserver/shop?q=1"


class Shop:
    def __init__(self, app_class, host, cek, **limits):
        app = app_class()
        self.ch = Channel.boot(app, host=host, config=ChannelConfig.development(
            secret="form-door-secret-of-32-bytes-ok!", cek=cek, navigate_allowed_hosts=("pay.example",),
            **{"rate_limit_per_minute": 0, **limits},
        ))
        self.ch.registry.auth_resolver = (
            lambda r: Principal(id=r.headers["x-user"]) if r and "x-user" in r.headers else None
        )
        self.http = TestClient(app, follow_redirects=False, headers={"accept": "text/html", "referer": SHOP})
        self.ran, self.files = [], []
        self.inside, self.leave = threading.Event(), threading.Event()

        def order(sku: str = "", note: str = "", to: str = "", photo=None):
            if note == "slow":
                self.inside.set()
                assert self.leave.wait(30)
            if note == "bad":
                return Result.failure("validation", "Please check", fields={"note": ["too short"]})
            self.ran.append((sku, note))
            self.files += [file.file.read() for file in photo]
            return Result.success(*([navigate(to)] if to else []))

        self.ch.registry.register("order", order, uploads=Uploads("photo", max_bytes=100))

    def fields(self, args=None, **mint):
        cap = self.ch.registry.mint("order", args or {}, **mint)
        return {"_ux_action": "order", "_ux_cap": cap, **({"_ux_args": json.dumps(args)} if args else {})}

    def post(self, fields, typed=None, **kw):
        return self.http.post(URL, data={**fields, **(typed or {})}, **kw)


@pytest.fixture(params=["require", "off"])
def cek(request):
    return request.param


@pytest.fixture(params=[(FastAPI, "fastapi"), (Starlette, "starlette")], ids=["fastapi", "starlette"])
def shop(request, cek):
    return Shop(*request.param, cek)


def place(answer):
    return answer.status_code, answer.headers.get("location")


# --- a second click ------------------------------------------------------------


def test_a_second_click_on_a_once_cap_gets_the_first_answer(shop):
    fields = shop.fields(once=True)
    first, second = (shop.post(fields, {"to": "/thanks"}) for _ in range(2))
    assert place(first) == place(second) == (303, "/thanks")
    assert len(shop.ran) == 1


def test_a_second_click_with_a_file_runs_nothing(shop):
    fields = shop.fields(once=True)
    for _ in range(2):
        shop.post(fields, files={"photo": ("p.png", b"x")})
    assert len(shop.ran) == 1


@pytest.mark.parametrize("name, content", [("p.png", b"y" * 50), ("q.png", b"x" * 50)])
def test_another_file_with_a_used_cap_hears_that_it_was_not_used(shop, name, content):
    fields = shop.fields(once=True)
    assert shop.post(fields, files={"photo": ("p.png", b"x" * 50)}).status_code == 303
    r = shop.post(fields, files={"photo": (name, content)})
    assert r.status_code == 422 and "the new values were not used" in r.text
    assert shop.files == [b"x" * 50]


def test_a_hook_that_has_read_the_file_does_not_hide_another_one(shop):
    shop.ch.registry.before(lambda intent, args: args["photo"][0].file.read() and None)
    fields = shop.fields(once=True)
    first, second = (shop.post(fields, files={"photo": ("p.png", c * 50)}) for c in (b"x", b"y"))
    assert (first.status_code, second.status_code, shop.files) == (303, 422, [b"x" * 50])


def test_each_click_on_a_reusable_cap_runs(shop):
    fields = shop.fields()
    assert [place(shop.post(fields)) for _ in range(2)] == [(303, "/shop?q=1")] * 2
    assert len(shop.ran) == 2


def test_a_second_click_while_the_first_runs_does_not_wait(shop):
    fields = shop.fields(once=True)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(shop.post, fields, {"note": "slow"})
        try:
            assert shop.inside.wait(30)
            second = shop.post(fields, {"note": "slow"})
        finally:
            shop.leave.set()
        assert first.result(30).status_code == 303
    assert second.status_code == 422 and "still working" in second.text
    assert len(shop.ran) == 1


def test_other_text_with_a_used_cap_hears_that_the_first_one_went_through(shop):
    fields = shop.fields(once=True)
    assert shop.post(fields, {"note": "a"}).status_code == 303
    r = shop.post(fields, {"note": "b"})
    assert r.status_code == 422 and "went through" in r.text
    assert shop.ran == [("", "a")]


def test_a_failed_action_does_not_run_again_with_its_cap(shop):
    fields = shop.fields(once=True)
    assert "too short" in shop.post(fields, {"note": "bad"}).text
    assert shop.post(fields, {"note": "good"}).status_code == 422
    assert shop.ran == []


@pytest.mark.parametrize("other", [{"x-user": "bob"}, {}], ids=["bob", "nobody"])
def test_another_visitor_does_not_get_the_stored_answer(shop, other):
    fields = shop.fields(once=True, sub="ann")
    assert shop.post(fields, {"to": "/order/7"}, headers={"x-user": "ann"}).status_code == 303
    r = shop.post(fields, {"to": "/order/7"}, headers=other)
    assert r.status_code == 422 and "/order/7" not in r.text
    assert len(shop.ran) == 1


def test_a_worker_with_its_own_answers_refuses_a_used_cap(cek):
    """Only the record of used Caps is shared: the other worker has no answer, and does not run it."""
    one, two = (Shop(FastAPI, "fastapi", cek) for _ in range(2))
    two.ch.registry.nonce_store = one.ch.registry.nonce_store
    if cek == "require":
        two.ch.registry._caps = one.ch.registry._caps
    fields = one.fields(once=True)
    assert one.post(fields).status_code == 303
    r = two.post(fields)
    assert r.status_code == 422 and ("already used" in r.text or "replay" in r.text)
    assert two.ran == []


# --- signed values -------------------------------------------------------------


def test_a_signed_value_beats_a_typed_one(shop):
    fields = shop.fields({"sku": "linen"})
    assert shop.post(fields, {"sku": "gold", "note": "hi"}).status_code == 303
    assert shop.ran == [("linen", "hi")]


@pytest.mark.parametrize("args", ['{"sku": "gold"}', "", "{}"])
def test_changed_signed_values_are_refused(shop, args):
    assert shop.post({**shop.fields({"sku": "linen"}), "_ux_args": args}).status_code == 422
    assert shop.ran == []


@pytest.mark.parametrize(
    "args", ["[1]", "x", '{"a": NaN}', '{"a":' * 60 + "1" + "}" * 60], ids=["list", "text", "nan", "deep"]
)
def test_signed_values_that_are_no_object_are_a_400(shop, args):
    assert shop.post({**shop.fields(), "_ux_args": args}).status_code == 400


@pytest.mark.parametrize("name", ["_ux_action", "_ux_args", "_ux_cap", "_ux_target"])
def test_a_control_field_that_is_there_twice_is_refused(shop, name):
    fields = {"_ux_target": "#x", **shop.fields({"sku": "linen"})}
    r = shop.post({**fields, name: [fields[name]] * 2})
    assert r.status_code == 400 and f"{name} is in the form twice" in r.text
    assert shop.ran == []


# --- where the 303 goes --------------------------------------------------------


@pytest.mark.parametrize("referer, page", [
    (SHOP, "/shop?q=1"),
    ("http://testserver", "/"),
    ("http://testserver/shop#top", "/shop"),
    ("", "/"),
    ("http://evil.example/shop", "/"),
    ("http://testserver:81/shop", "/"),
    ("http://testserver@evil.example/shop", "/"),
    ("http://testserver//evil.example", "/"),
    ("http://testserver//evil.example:80/x", "/"),
    ("http://testserver/\\evil.example", "/"),
    ("http://[/shop", "/"),
    ("/shop", "/"),
    (f"http://testserver{URL}", "/"),  # the door has no page
])
def test_the_page_comes_from_a_referer_of_this_host(shop, referer, page):
    assert place(shop.post(shop.fields(), headers={"referer": referer})) == (303, page)


def test_a_form_value_does_not_decide_the_page(shop):
    typed = {"page": "/a", "_ux_page": "/b", "extra": '{"page": "/c"}'}
    assert place(shop.post(shop.fields(), typed)) == (303, "/shop?q=1")


@pytest.mark.parametrize("page, to", [
    ("/shop?q=2", "/shop?q=2"), ("//evil.example", "/"), ("http://evil.example", "/"),
])
def test_the_signed_page_wins_over_the_referer(shop, page, to):
    fields = shop.fields(extra={"page": page})
    assert place(shop.post(fields, headers={"referer": f"http://testserver{URL}"})) == (303, to)


@pytest.mark.parametrize("href, to", [
    ("/thanks", "/thanks"),
    ("?tab=2", "/shop?tab=2"),
    ("https://pay.example/x", "https://pay.example/x"),
])
def test_an_action_may_send_the_visitor_elsewhere(shop, href, to):
    assert place(shop.post(shop.fields({"to": href}))) == (303, to)


@pytest.mark.parametrize("href", ["javascript:alert(1)", "//evil.example", "/\\evil.example", ".//evil.example"])
def test_a_navigate_to_an_unsafe_address_stays_on_this_site(shop, href):
    @shop.ch.registry.action("go")
    def go():
        return Result.success({"op": "navigate", "href": href})

    status, to = place(shop.post({"_ux_action": "go", "_ux_cap": shop.ch.registry.mint("go", {})}))
    assert status == 303 and to.startswith("/") and not to.startswith(("//", "/\\"))


# --- a refused form ------------------------------------------------------------


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
def test_the_host_paints_the_page_again(shop, is_async):
    seen = []

    def paint(request, page, result, form):
        seen.append((request.url.path, page, result.error.fields, form))
        return HTMLResponse("<p>painted</p>")

    async def later(*args):
        return paint(*args)

    shop.ch.form_page(later if is_async else paint)
    r = shop.post(shop.fields({"sku": "linen"}), {"note": "bad"}, files={"photo": ("p.png", b"x")})
    assert (r.status_code, r.text) == (422, "<p>painted</p>")
    assert r.headers["cache-control"] == "private, no-store"
    assert seen == [(URL, "/shop?q=1", {"note": ["too short"]}, {"note": "bad"})]


@pytest.mark.parametrize("status, sent", [(302, 302), (303, 303), (307, 303), (308, 303), (403, 403), (404, 404)])
def test_a_redirect_or_error_of_the_page_goes_out_and_never_posts_again(shop, status, sent):
    shop.ch.form_page(lambda *a: HTMLResponse("gone", status, {"location": "/login"}))
    r = shop.post(shop.fields(), {"note": "bad"})
    assert (r.status_code, r.text, r.headers["cache-control"]) == (sent, "gone", "private, no-store")
    assert r.headers["location"] == "/login"


@pytest.mark.parametrize("asked, seconds", [(0.2, "1"), (7.1, "8"), (float("inf"), None), (float("nan"), None)])
def test_retry_after_is_a_whole_number_of_seconds(shop, asked, seconds):
    @shop.ch.registry.action("busy")
    def busy():
        return Result.failure("rate_limited", "Later", retry_after=asked)

    r = shop.post({"_ux_action": "busy", "_ux_cap": shop.ch.registry.mint("busy", {})})
    assert r.status_code == 429 and r.headers["retry-after"] == (seconds or r.headers["retry-after"])
    assert int(r.headers["retry-after"]) > 0


@pytest.mark.parametrize("painter", [None, lambda *a: 1 / 0, lambda *a: None], ids=["none", "raises", "no answer"])
def test_without_a_painted_page_there_is_a_link_back(shop, painter):
    if painter:
        shop.ch.form_page(painter)
    r = shop.post(shop.fields(), {"note": "bad"}, headers={"referer": 'http://testserver/a?q="><i>'})
    assert r.status_code == 422
    assert "<p>Please check</p><p>note: too short</p>" in r.text
    assert 'href="/a?q=&quot;&gt;&lt;i&gt;"' in r.text
    assert r.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("href, answer", [
    ("/login?next=%2Fshop", (303, "/login?next=%2Fshop")),
    ("//evil.example", (422, None)),
    ("https://evil.example/", (422, None)),
    ("javascript:alert(1)", (422, None)),
])
def test_a_refusal_redirects_only_to_a_safe_address_of_its_own(shop, href, answer):
    @shop.ch.registry.action("no")
    def no():
        return Result.failure("unauthorized", "Log in first", {"op": "navigate", "href": href})

    fields = {"_ux_action": "no", "_ux_cap": shop.ch.registry.mint("no", {}, extra={"page": "/"})}
    assert place(shop.post(fields)) == answer


def refused_before_any_action(shop, status, data, headers):
    r = shop.post(data, headers=headers)
    assert (r.status_code, r.headers["content-type"]) == (status, "text/html; charset=utf-8")
    assert 'href="/shop?q=1"' in r.text and r.headers["cache-control"] == "private, no-store"
    as_json = shop.post(data, headers={**headers, "accept": "application/json"})
    assert as_json.status_code == status and as_json.json()["ok"] is False
    return r


@pytest.mark.parametrize("status, typed, headers", [
    (400, {"_ux_args": "<b>"}, {}),
    (403, {}, {"origin": "https://evil.example"}),
    (413, {"note": "x" * 300_000}, {}),
])
def test_a_form_that_no_action_sees_gets_a_page_too(shop, status, typed, headers):
    refused_before_any_action(shop, status, {**shop.fields(), **typed}, headers)
    assert shop.ran == []


@pytest.mark.parametrize("host", [(FastAPI, "fastapi"), (Starlette, "starlette")], ids=["fastapi", "starlette"])
@pytest.mark.parametrize("limit", ["rate_limit", "address_limit"])
def test_too_many_forms_get_a_page_that_says_when_to_come_back(host, limit):
    shop = Shop(*host, "off", **{f"{limit}_per_minute": 1, f"{limit}_burst": 1})
    fields = shop.fields()
    assert shop.post(fields).status_code == 303
    assert int(refused_before_any_action(shop, 429, fields, {}).headers["retry-after"]) > 0


@pytest.mark.parametrize("said, line", [
    ({"details": ["a"]}, "Please check"),
    ({"details": "a"}, "Please check"),
    ({"details": {"once": True}}, "Please check"),
    ({"fields": {"note": [1, 2]}}, "note: 1, 2"),
    ({"fields": {"note": None}}, "note: None"),
    ({"fields": {"note": "too short"}}, "note: too short"),
])
def test_a_refusal_with_loose_details_is_still_a_page(shop, said, line):
    @shop.ch.registry.action("no")
    def no():
        return Result.failure("validation", "Please check", **said)

    r = shop.post({"_ux_action": "no", "_ux_cap": shop.ch.registry.mint("no", {})})
    assert r.status_code == 422 and f"<p>{line}</p>" in r.text and "earlier click" not in r.text


@pytest.mark.parametrize("once", [False, True], ids=["reusable", "once"])
def test_an_expired_cap_keeps_its_page_and_does_not_run(shop, once):
    fields = shop.fields(extra={"page": "/shop?q=3"}, not_after=1.0, once=once)
    r = shop.post(fields, headers={"referer": f"http://testserver{URL}"})
    assert r.status_code == 422 and 'href="/shop?q=3"' in r.text
    assert ("an earlier click may have gone through" in r.text) == once
    assert shop.ran == []


def test_a_client_cannot_set_the_page_of_an_intent():
    assert Intent.from_dict({"action": "x", "page": "//evil.example"}).page is None
