"""Gate: enhance runtime wiring (handshake project + continuation mint + recorder)."""
from __future__ import annotations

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


def test_session_id_prefers_header():
    sid = session_id_from_headers({"X-Channel-Session": "abc-123"}, client_ip="1.2.3.4")
    assert sid == "abc-123"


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
    ack = handle_hello(
        fac,
        headers={"x-channel-session": "s9"},
        body={"ir_version": "1", "surfaces": ["dom.toast"], "peer_id": "p"},
        client_ip="127.0.0.1",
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


LONG = "x" * 128  # tokens of one issuer can start alike


@pytest.mark.parametrize("where", ["X-Channel-Session", "X-Channel-Peer-Id", "session_id", "peer_id"])
def test_hello_refuses_a_session_id_it_would_have_to_cut(where):
    ch = SimpleNamespace(enhance=None, config=None)
    fac = attach_enhance(ch)
    app = FastAPI()
    mount_enhance_routes(app, SimpleNamespace(channel=ch))

    def hello(sid):
        in_header = where.startswith("X-")
        return TestClient(app).post(
            "/ux-channel/hello",
            headers={where: sid} if in_header else {},
            json={} if in_header else {where: sid},
        )

    assert hello(LONG).json()["session_id"] == LONG
    refused = hello(LONG + "ann")
    assert refused.status_code == 400
    assert "session id is longer than 128 characters" in refused.text
    assert list(fac.handshake.sessions) == [LONG]


def test_an_action_with_a_long_session_id_keeps_its_result():
    """It has run by then, so nothing may refuse it, nor project it for someone else."""
    fac = attach_enhance(_FakeCh())
    fac.accept_hello(LONG, PeerHello(surfaces=["dom.toast"]))
    result = {"v": "1", "ok": True, "ops": [{"op": "morph", "target": "#x", "html": "1"}]}
    out = project_after_dispatch(
        fac, headers={"X-Channel-Session": LONG + "ann"}, result=result
    )
    assert out["ops"] == result["ops"]


def _hello_app():
    ch = SimpleNamespace(enhance=None, config=None)
    app = FastAPI()
    mount_enhance_routes(app, SimpleNamespace(channel=ch))
    return attach_enhance(ch), TestClient(app)


def test_hello_over_http_keeps_a_limited_number_of_sessions():
    fac, client = _hello_app()
    fac.handshake.max_sessions = 3
    for n in [*range(5), 0]:  # 0 was dropped and says hello again
        assert client.post("/ux-channel/hello", json={"session_id": f"s{n}"}).status_code == 200
    assert list(fac.handshake.sessions) == ["s3", "s4", "s0"]


@pytest.mark.parametrize("packed", [False, True])
def test_hello_refuses_a_large_body(packed):
    """Packed, it is small on the wire and large in memory."""
    fac, client = _hello_app()
    body = {"session_id": "s", "actions": ["a" * 100] * 1000}
    if packed:
        raw, kind = encode_cxb(body), "application/ux-channel+cxb"
        assert len(raw) < 4096
    else:
        raw, kind = json.dumps(body).encode(), "application/json"
    r = client.post("/ux-channel/hello", content=raw, headers={"Content-Type": kind})
    assert (r.status_code, fac.handshake.sessions) == (400, {})


def test_hello_with_a_malformed_list_is_a_bad_request():
    fac, client = _hello_app()
    assert client.post("/ux-channel/hello", json={"surfaces": [{}]}).status_code == 400
