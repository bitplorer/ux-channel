"""Gate: enhance runtime wiring (handshake project + continuation mint + recorder)."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel.asgi.enhance_routes import mount_enhance_routes
from ux_channel.enhance.attach import (
    EnhanceFacade,
    attach_enhance,
    session_id_from_headers,
)
from ux_channel.enhance.asgi_wire import handle_hello, project_after_dispatch, resolve_enhance
from ux_channel.enhance.handshake import HandshakeRegistry
from ux_channel.enhance.negotiation import PeerHello, SurfaceSet, negotiate_ops
from ux_channel.enhance.continuations import Continuation
from ux_channel.enhance.delta import region_hash, prefer_delta
from ux_channel.enhance.recorder import SessionRecorder
from ux_channel.wire.cxb import encode_cxb


class _FakeReg:
    def mint(self, action, args, **kwargs):
        return f"cap:{action}:{sorted(args.items())}"


class _FakeCh:
    def __init__(self):
        self.registry = _FakeReg()
        self.config = type("C", (), {"enhance": True, "enhance_record": True})()


def test_only_the_session_header_names_a_session():
    assert session_id_from_headers({"X-Channel-Session": "abc-123"}) == "abc-123"
    assert session_id_from_headers({"X-Channel-Peer-Id": "p", "User-Agent": "u"}) is None


def test_attach_and_hello_project_drops_unsupported():
    ch = _FakeCh()
    fac = attach_enhance(ch, record=True)
    assert isinstance(fac, EnhanceFacade)
    assert ch.enhance is fac

    hello = PeerHello(
        surfaces=["dom.toast", "sys.noop"],
        features=["perception.v1", "continuations"],
        peer_id="peer-1",
    )
    fac.accept_hello("sess-1", hello)

    result = {
        "v": "1",
        "ok": True,
        "ops": [
            {"op": "toast", "message": "hi"},
            {"op": "morph", "target": "#x", "html": "<b>1</b>"},
            {"op": "noop"},
        ],
    }
    out = fac.project_result("sess-1", result)
    ops = [o["op"] for o in out["ops"]]
    assert "toast" in ops
    assert "noop" in ops
    assert "morph" not in ops  # peer did not advertise dom.morph


def test_handle_hello_ack():
    ch = _FakeCh()
    fac = attach_enhance(ch)
    fac.accept_hello("s9", {})
    ack = handle_hello(
        fac,
        headers={"x-channel-session": "s9"},
        body={"ir_version": "1", "surfaces": ["dom.toast"], "peer_id": "p"},
    )
    assert ack["ok"] is True
    assert ack["session_id"] == "s9"
    assert ack["surfaces"] == 1


def test_mint_continuation_real_cap():
    ch = _FakeCh()
    fac = attach_enhance(ch)
    cont = fac.mint_continuation(
        event="http.response",
        action="Search.done",
        args={"q": "x"},
        args_from={"status": "event.status"},
        once=True,
    )
    assert isinstance(cont, Continuation)
    assert cont.cap.startswith("cap:Search.done:")
    assert cont.event == "http.response"


def test_project_after_dispatch_without_enhance_passthrough():
    body = project_after_dispatch(
        None,
        headers={},
        result={"v": "1", "ok": True, "ops": [{"op": "toast", "message": "x"}]},
    )
    assert body["ops"][0]["op"] == "toast"


def test_region_hash_stable():
    a = region_hash("<div>hi</div>")
    b = region_hash("<div>hi</div>")
    assert a == b
    assert len(a) == 16


def test_prefer_delta_fallback():
    peer = SurfaceSet(surfaces={"dom.morph"})
    ops = prefer_delta(
        target="#r",
        full_html="<b>1</b>",
        patch=[{"op": "replace"}],
        last_hash=None,
        peer=peer,
    )
    assert ops[0]["op"] == "morph"


def test_recorder_on_facade():
    ch = _FakeCh()
    fac = attach_enhance(ch, record=True)
    fac.accept_hello("s", PeerHello(surfaces=["dom.toast"]))
    fac.record_intent("s", {"action": "A", "args": {}})
    fac.project_result("s", {"v": "1", "ok": True, "ops": [{"op": "toast", "message": "m"}]})
    rec = fac.recorder("s")
    kinds = [e.kind for e in rec.events]
    assert "hello" in kinds
    assert "intent" in kinds
    assert "result" in kinds


def _hello_app():
    ch = SimpleNamespace(enhance=None, config=None)
    app = FastAPI()
    mount_enhance_routes(app, SimpleNamespace(channel=ch))
    fac, client = attach_enhance(ch), TestClient(app)

    def hello(body=None, **headers):
        return client.post("/ux-channel/hello", content=json.dumps(body or {}), headers=headers)

    return fac, client, hello


def _kinds(fac, **headers):
    ops = [{"op": "morph", "target": "#x", "html": "1"}, {"op": "toast", "message": "m"}]
    out = project_after_dispatch(fac, headers=headers, result={"v": "1", "ok": True, "ops": ops})
    return [op["op"] for op in out["ops"]]


TOAST = {"surfaces": ["dom.toast"]}


def test_a_hello_gives_a_session_that_only_its_id_can_use():
    fac, _, hello = _hello_app()
    ann, bob = (hello(TOAST).json()["session_id"] for _ in "ab")  # same address and browser
    assert ann != bob
    assert _kinds(fac, **{"X-Channel-Session": ann}) == ["toast"]
    hello({"session_id": bob, "surfaces": ["dom.morph"]})
    assert _kinds(fac, **{"X-Channel-Session": ann}) == ["toast"]
    assert _kinds(fac, **{"X-Channel-Session": bob}) == ["morph"]


@pytest.mark.parametrize("where", ["session_id", "peer_id", "X-Channel-Session", "X-Channel-Peer-Id"])
def test_a_hello_cannot_change_what_a_visitor_without_one_gets(where):
    """The host once knew such a visitor by a hash of address and browser."""
    fac, _, hello = _hello_app()
    guess = "s:" + hashlib.sha256(b"unknown|testclient").hexdigest()[:16]
    in_header = where.startswith("X-")
    body = {"surfaces": ["x"]} if in_header else {"surfaces": ["x"], where: guess}
    ack = hello(body, **({where: guess} if in_header else {})).json()
    assert ack["session_id"] != guess
    assert list(fac.handshake.sessions) == [ack["session_id"]]
    assert _kinds(fac, **{"User-Agent": "testclient"}) == ["morph", "toast"]
    assert _kinds(fac, **{"X-Channel-Session": guess}) == ["morph", "toast"]


def test_two_long_ids_do_not_become_one_session():
    fac, _, hello = _hello_app()
    ann, bob = "x" * 128 + "ann", "x" * 128 + "bob"
    fac.accept_hello(ann, TOAST)  # an app's own id
    assert hello({"session_id": ann, "surfaces": ["dom.morph"]}).json()["session_id"] == ann
    assert hello({"session_id": bob}).json()["session_id"] != bob
    assert _kinds(fac, **{"X-Channel-Session": ann}) == ["morph"]
    assert _kinds(fac, **{"X-Channel-Session": bob}) == ["morph", "toast"]


def test_a_dropped_client_says_hello_again_over_http():
    fac, _, hello = _hello_app()
    fac.handshake.max_sessions = 2
    first, *_ = [hello(TOAST).json()["session_id"] for _ in range(3)]
    assert _kinds(fac, **{"X-Channel-Session": first}) == ["morph", "toast"]
    again = hello(TOAST, **{"X-Channel-Session": first}).json()["session_id"]
    assert _kinds(fac, **{"X-Channel-Session": again}) == ["toast"]
    assert len(fac.handshake.sessions) == 2


@pytest.mark.parametrize("body, status", [
    ({"surfaces": [{}]}, 400),
    ({"surfaces": 7}, 400),
    ({"peer_id": "\ud800"}, 400),  # the answer could not be encoded
    ({"actions": ["a" * 100] * 1000}, 413),
])
def test_a_refused_hello_changes_nothing(body, status):
    fac, _, hello = _hello_app()
    fac.handshake.max_sessions = 1
    ann = hello(TOAST).json()["session_id"]
    for sid in (ann, None):
        assert hello({**body, "session_id": sid}).status_code == status
    assert list(fac.handshake.sessions) == [ann]
    assert _kinds(fac, **{"X-Channel-Session": ann}) == ["toast"]


@pytest.mark.parametrize("body, status, why", [
    # compressed: never unpacked past the limit
    ({"actions": ["a" * 100] * 1000}, 400, "unpacks to more than 4096 bytes"),
    # a repeated string is written once: the frame is small, the hello is not
    ({"ops": [{"op": "toast", "message": "a" * 60}] * 100}, 413, "larger than 4096 bytes"),
    ({"peer_id": b"\xff"}, 400, "invalid hello"),
    ({"features": [b"\xff"]}, 400, "invalid hello"),
])
def test_a_cxb_hello_is_checked_after_decoding(body, status, why):
    fac, client, _ = _hello_app()
    client = TestClient(client.app, raise_server_exceptions=False)
    raw = encode_cxb(body)
    assert len(raw) < 4096
    r = client.post(
        "/ux-channel/hello", content=raw, headers={"Content-Type": "application/ux-channel+cxb"}
    )
    assert (r.status_code, fac.handshake.sessions) == (status, {})
    assert why in r.json()["error"]["message"]
