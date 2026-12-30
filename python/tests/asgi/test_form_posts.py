"""A browser posts a form to /action itself, without ux-channel.js."""

from __future__ import annotations

import asyncio
import io
import sys

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.datastructures import FormData, UploadFile
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Intent, Principal, Result, Uploads, morph, navigate
from ux_channel.asgi.starlette import MAX_FORM_FIELDS, form_body

URL = "/ux-channel/action"
FORM = "application/x-www-form-urlencoded"
LIMIT = 4096


class Site:
    def __init__(self, app_class, host):
        app = app_class()
        self.ch = Channel.boot(app, host=host, config=ChannelConfig.development(
            secret="s" * 40, require_channel_header=True, max_request_bytes=LIMIT, rate_limit_per_minute=0,
        ))
        self.client = TestClient(app, follow_redirects=False, headers={
            "accept": "text/html", "origin": "http://testserver", "sec-fetch-site": "same-origin",
        })
        self.seen = []

        async def save(email="", color=None, photo=None):
            self.seen.append({"email": email, "color": color, "photo": await photo[0].read() if photo else None})
            if email == "go":
                return Result.success(navigate("/thanks?a=1"))
            if "@" not in email:
                return Result.failure("validation", f"not an address: {email}")
            return Result.success(morph("#profile", "<p>saved</p>"))

        self.ch.registry.register("Profile.save", save, uploads=Uploads("photo", max_bytes=LIMIT))

    def post(self, data=None, *, cap=True, **kw):
        hidden = {"_ux_action": "Profile.save"}
        if cap:
            hidden["_ux_cap"] = self.ch.registry.mint("Profile.save", {})
        return self.client.post(URL, data={**hidden, **(data or {})}, **kw)


@pytest.fixture(params=[(FastAPI, "fastapi"), (Starlette, "starlette")], ids=["fastapi", "starlette"])
def site(request):
    pytest.importorskip("python_multipart")
    return Site(*request.param)


def test_a_plain_form_goes_back_to_its_page(site):
    r = site.post({"email": "a@b.c"}, headers={"referer": "http://testserver/me?tab=1"})
    assert (r.status_code, r.headers["location"]) == (303, "/me?tab=1")
    assert r.request.headers["content-type"] == FORM
    assert site.seen == [{"email": "a@b.c", "color": None, "photo": None}]


def test_the_form_in_the_docs(site):
    """Attributes for ux-channel.js and hidden fields for no JavaScript, on one form."""
    save = site.ch.control("Profile.save")
    r = site.client.post(URL, data={"_ux_action": save.action, "_ux_cap": save.cap, "email": "a@b.c"})
    assert r.status_code == 303, r.text


def test_a_form_runs_for_its_own_request(site):
    seen = []
    site.ch.registry.auth_resolver = lambda r: Principal(id=r.headers["x-user"]) if r else None

    @site.ch.on("whoami")
    def whoami(ctx):
        seen.append(ctx.principal.id)

    form = {"_ux_action": "whoami", "_ux_cap": site.ch.registry.mint("whoami", {})}
    for user in ("alice", "bob"):
        assert site.client.post(URL, data=form, headers={"x-user": user}).status_code == 303
    assert seen == ["alice", "bob"]

def test_a_navigate_is_a_redirect(site):
    r = site.post({"email": "go"})
    assert (r.status_code, r.headers["location"]) == (303, "/thanks?a=1")


def test_an_error_is_shown_as_text(site):
    r = site.post({"email": "<script>x</script>"})
    assert r.status_code == 422
    assert "<p>not an address: &lt;script&gt;x&lt;/script&gt;</p>" in r.text


def test_a_repeated_name_is_a_list(site):
    site.post({"email": "a@b.c", "color": ["red", "blue"]})
    assert site.seen[0]["color"] == ["red", "blue"]


class Parsed:
    """A request whose form counts the items it hands out."""

    def __init__(self, fields):
        self.read = 0
        request = self

        class Counted(FormData):
            def multi_items(self):
                request.read += len(self._list)
                return super().multi_items()

            def getlist(self, key):
                request.read += len(self._list)
                return super().getlist(key)

        self._form = Counted([("action", "x"), *fields])

    async def form(self):
        return self._form


def test_a_form_is_read_once_however_many_names_it_has():
    request = Parsed([(f"n{i}", "v") for i in range(MAX_FORM_FIELDS - 2)] + [("n0", "w")])
    form = asyncio.run(form_body(request))["form"]
    assert form["n0"] == ["v", "w"] and form["n1"] == "v"
    assert request.read == MAX_FORM_FIELDS


@pytest.mark.parametrize("name", ["same", "n{}", "_n{}"])
def test_a_form_with_too_many_fields_is_refused(name):
    request = Parsed([(name.format(i), "v") for i in range(MAX_FORM_FIELDS)])
    with pytest.raises(ValueError, match="at most 1000 fields"):
        asyncio.run(form_body(request))


def test_too_many_fields_is_a_400(site):
    body = b"_ux_action=Profile.save" + b"&a=" * MAX_FORM_FIELDS
    r = site.client.post(URL, content=body, headers={"content-type": FORM})
    assert r.status_code == 400
    assert site.seen == []


def test_a_file_within_the_limit_and_over_it(site):
    r = site.post({"email": "a@b.c"}, files={"photo": ("p.png", b"x" * 1000)})
    assert r.request.headers["content-type"].startswith("multipart/form-data")
    assert (r.status_code, site.seen[0]["photo"]) == (303, b"x" * 1000)
    assert site.post({"email": "a@b.c"}, files={"photo": ("p.png", b"x" * LIMIT)}).status_code == 413
    assert len(site.seen) == 1


def test_a_file_that_the_cap_would_have_to_cover(site):
    site.ch.registry.verify_form_in_cap = True
    r = site.post(files={"photo": ("p.png", b"x")})
    assert r.status_code == 422
    assert "<p>a Cap cannot cover an uploaded file (verify_form_in_cap=True)" in r.text
    assert site.seen == []


@pytest.mark.parametrize("cek", ["require", "off"])
@pytest.mark.parametrize("many", [False, True])
def test_a_refused_file_does_not_use_up_a_once_cap(cek, many):
    ch = Channel.boot(FastAPI(), config=ChannelConfig.development(secret="s" * 40, cek=cek))
    ch.registry.verify_form_in_cap = True
    ran = []
    ch.registry.register("Photo.save", lambda photo=None: ran.append(photo) or Result.success())
    file = UploadFile(io.BytesIO(b"x"), filename="p.png")
    cap = ch.registry.mint("Photo.save", {}, once=True)

    refused = ch.registry.dispatch(Intent("Photo.save", form={"photo": [file, file] if many else file}, cap=cap))
    assert refused.error.code == "unauthorized"
    assert "verify_form_in_cap=False" in refused.error.message
    assert ran == []
    assert ch.registry.dispatch(Intent("Photo.save", cap=cap)).ok


@pytest.mark.parametrize("content_type, body", [
    (FORM, b"email=a%40b.c"),
    (FORM, b""),
    (FORM, b'{"action": "Profile.save"}'),
    ("multipart/form-data", b"--x\r\n\r\n--x--"),
    ("multipart/form-data; boundary=x", b"no part"),
    ("multipart/form-data; boundary=x", b'--x\r\nContent-Disposition: form-data; name="_ux_action"; '
                                       b'filename="a"\r\n\r\nProfile.save\r\n--x--\r\n'),
], ids=["no action", "empty", "json", "no boundary", "no part", "action is a file"])
def test_wrong_input_is_a_400(site, content_type, body):
    r = site.client.post(URL, content=body, headers={"content-type": content_type})
    assert r.status_code == 400, r.text
    if body == b"email=a%40b.c":
        assert "missing _ux_action in form" in r.text
    assert site.seen == []


@pytest.mark.parametrize("cap", [None, "forged", "file"])
def test_the_cap_in_the_form_is_checked(site, cap):
    if cap == "file":
        good = site.ch.registry.mint("Profile.save", {})
        r = site.post({"email": "a@b.c"}, cap=False, files={"_ux_cap": ("cap", good)})
    else:
        r = site.post({"email": "a@b.c", **({"_ux_cap": cap} if cap else {})}, cap=False)
    assert r.status_code == 422 and "cap" in r.text
    assert site.seen == []


@pytest.mark.parametrize("origin, status", [
    ("https://evil.example", 403), ("null", 403), ("http://testserver", 303),
])
def test_a_forged_origin_is_refused(site, origin, status):
    assert site.post({"email": "a@b.c"}, headers={"origin": origin}).status_code == status
    assert len(site.seen) == (status == 303)


def test_a_parameter_does_not_make_json_a_form(site):
    intent = {"action": "Profile.save", "cap": site.ch.registry.mint("Profile.save", {}), "form": {"email": "a@b.c"}}
    r = site.client.post(URL, json=intent, headers={"content-type": "text/plain; x=multipart/form-data"})
    assert r.status_code == 403
    assert site.seen == []


@pytest.mark.parametrize("app_class, host", [(FastAPI, "fastapi"), (Starlette, "starlette")])
def test_without_the_parser_the_log_says_so_and_a_form_is_a_503(monkeypatch, caplog, app_class, host):
    monkeypatch.setitem(sys.modules, "python_multipart", None)
    site = Site(app_class, host)
    assert "python-multipart is not installed" in caplog.text
    r = site.post({"email": "a@b.c"})
    assert r.status_code == 503 and "this server cannot read form posts" in r.text
    ok = {"action": "Profile.save", "cap": site.ch.registry.mint("Profile.save", {}), "form": {"email": "a@b.c"}}
    assert site.client.post(URL, json=ok, headers={"x-channel": "1"}).status_code == 200
