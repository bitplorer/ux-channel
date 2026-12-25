"""Every example, and every whole app in the docs, starts and all its buttons work (#186)."""
from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ux_channel.devtools import otel
from ux_channel.devtools.trace import TraceConfig, get_tracer

REPO = Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "python" / "examples"
FOLDERS = sorted(p.name for p in EXAMPLES.iterdir() if p.is_dir() and any(p.glob("*.py")))
APPS = [n for n in FOLDERS if (EXAMPLES / n / "app.py").exists()]

# These import ux-dom, a peer package that is not on PyPI, so CI cannot install it.
NEEDS_UX_DOM = {"live_actions", "pulse_ux_dom", "ux_dom_dashboard", "ux_dom_shop", "ws_live_board"}
# Their page only tells how to call them, or drives a call from script.
NO_CONTROLS = {"agent_mcp", "mcp_verticals", "media_bridge", "webrtc_mesh", "webrtc_ready"}

DOC_APPS = [
    pytest.param(block, id=f"{path.name}:{text[: m.start()].count(chr(10)) + 1}")
    for path in sorted([*(REPO / "docs").rglob("*.md"), *(REPO / "python" / "docs").rglob("*.md")])
    for text in [path.read_text(encoding="utf-8")]
    for m in re.finditer(r"```python\n(.*?)```", text, re.S)
    for block in [m[1]]
    if "FastAPI()" in block and '@app.get("/"' in block
]


@pytest.fixture(autouse=True)
def _no_global_telemetry(monkeypatch):
    """live_full_harness installs a tracer provider, and a process can set only one."""
    monkeypatch.setattr(otel, "setup_otel", lambda **_: True)
    yield
    otel.detach_otel()
    get_tracer().configure(TraceConfig(enabled=False))


def _load(name):
    try:
        return importlib.import_module(f"examples.{name}.app")
    except ModuleNotFoundError as exc:
        if exc.name == "ux_dom" and name in NEEDS_UX_DOM:
            pytest.skip("needs the ux-dom peer package, which is not installed here")
        raise


class _Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.body, self.controls = {}, []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "body":
            self.body = attrs
        if attrs.get("data-channel-action"):
            self.controls.append(attrs)


def _press_every_control(app):
    """Open the first page and post each control as ux-channel.js does."""
    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        page = _Page(res.text)
        if page.controls:
            assert "/ux-channel/static/ux-channel.js" in res.text
        for ctrl in page.controls:
            action = ctrl["data-channel-action"]
            res = client.post(
                page.body.get("data-channel-endpoint", "/ux-channel/action"),  # the client's default
                json={
                    "action": action,
                    "args": json.loads(ctrl.get("data-channel-args") or "{}"),
                    "cap": ctrl.get("data-channel-cap"),
                    "target": ctrl.get("data-channel-target"),
                },
                headers={"X-Channel": "1"},
            )
            error = res.json().get("error")
            # An empty form is refused with its message; every other button works.
            assert res.status_code == 200 or error["code"] == "validation", (action, error)
    return page


@pytest.mark.parametrize("name", APPS)
def test_example_opens_and_its_buttons_work(name):
    page = _press_every_control(_load(name).app)
    assert bool(page.controls) != (name in NO_CONTROLS)


@pytest.mark.parametrize("name", [n for n in FOLDERS if n not in APPS])
def test_example_script_runs(name):
    script = next(p for p in (EXAMPLES / name / "run.py", EXAMPLES / name / "demo.py") if p.exists())
    run = subprocess.run([sys.executable, str(script)], capture_output=True, timeout=120)
    assert run.returncode == 0, run.stderr.decode(errors="replace")


@pytest.mark.parametrize("block", DOC_APPS)
def test_app_in_the_docs_opens_and_its_buttons_work(block):
    ns = {}
    exec(block, ns)  # our own docs
    assert _press_every_control(ns["app"]).controls


@pytest.mark.parametrize("name", ["workplace_kit", "workplace_lab", "workplace_pos"])
def test_desk_still_opens_after_its_claim_expired(name):
    app = _load(name)
    desk = app.wp()
    desk.claim = replace(desk.claim, expires_at=1.0)
    assert TestClient(app.app).get("/").status_code == 200
    assert app.wp().claim.alive()
    assert app.wp().claim.peer_id == desk.claim.peer_id


@pytest.mark.parametrize(
    "name, action, args, message",
    [
        ("io_mesh_workplace", "add_line", {"sku": " "}, "sku required"),
        ("io_mesh_workplace", "lights_scene", {"scene": "x"}, "scene 'x' not allowlisted"),
        ("mcp_verticals", "pos_add_line", {"sku": "x"}, "unknown sku"),
        ("mcp_verticals", "pos_pay", {}, "empty cart"),
        ("payment_agents", "select_order", {"order_id": "x"}, "unknown order x"),
        ("payment_agents", "pay_order", {"order_id": "x"}, "select an order first"),
        ("payment_agents", "refund_order", {"order_id": "x"}, "need order_id"),
        ("payment_agents", "refund_order", {"order_id": "ord_1002"}, "only paid orders refund"),
        ("workplace_kit", "add_line", {"sku": "x"}, "unknown x"),
        ("workplace_kit", "pay_cart", {}, "empty"),
        ("workplace_lab", "lab_flash", {}, "bench is offline"),
        ("workplace_pos", "add_line", {"sku": "x"}, "unknown sku 'x'"),
        ("workplace_pos", "pay_cart", {}, "cart empty"),
    ],
)
def test_wrong_input_gives_the_validation_message(name, action, args, message, monkeypatch):
    app = _load(name)
    if hasattr(app, "CART"):
        monkeypatch.setattr(app, "CART", {})
    if name == "workplace_lab":  # its action takes no input: the device refuses

        def offline(*args, **kwargs):
            raise RuntimeError("bench is offline")

        monkeypatch.setattr(app.lab, "call", offline)
    res = TestClient(app.app).post(
        "/ux-channel/action",
        json={"action": action, "args": args, "cap": app.ch.registry.mint(action, args)},
        headers={"X-Channel": "1"},
    )
    error = res.json()["error"]
    assert (res.status_code, error["code"], error["message"]) == (422, "validation", message)
