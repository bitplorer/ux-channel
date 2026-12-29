"""Every example, and every whole app in the docs, starts and all its buttons work (#186)."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ux_channel import Principal
from ux_channel.devtools import otel
from ux_channel.devtools.trace import TraceConfig, get_tracer
from ux_channel.render import morph_policy

REPO = Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "python" / "examples"
FOLDERS = sorted(p.name for p in EXAMPLES.iterdir() if p.is_dir() and any(p.glob("*.py")))
APPS = [n for n in FOLDERS if (EXAMPLES / n / "app.py").exists()]

# These import ux-dom, a peer package that is not on PyPI. CI runs them in a step of its own.
NEEDS_UX_DOM = {"live_actions", "pulse_ux_dom", "ux_dom_dashboard", "ux_dom_shop", "ws_live_board"}
# Their page only tells how to call them, or drives a call from script.
NO_CONTROLS = {"agent_mcp", "mcp_verticals", "media_bridge", "webrtc_mesh", "webrtc_ready"}
# Empty forms and buttons that show what an error looks like; all others work.
REFUSES = {"Login.save", "checkout", "Counter.boom", "demo.fail"}
DESKS = ["workplace_kit", "workplace_lab", "workplace_pos"]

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


@pytest.fixture(autouse=True)
def _strict_changes_no_patch(monkeypatch):
    """No patch of an example has anything that only the strict policy removes."""
    strict, changed = morph_policy.strip_dangerous_html, []

    def compare(html):
        out = strict(html)
        if out != morph_policy.strip_off_html(html):
            changed.append((html, out))
        return out

    monkeypatch.setattr(morph_policy, "strip_dangerous_html", compare)
    yield
    assert changed == []


def _load(name):
    """A fresh copy: another test in this process may have used the app already."""
    spec = importlib.util.spec_from_file_location(f"fresh_{name}", EXAMPLES / name / "app.py")
    app = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(app)
        return app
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


def _press(client, page, ctrl):
    """Post a control as ux-channel.js does; returns the status and the error code."""
    res = client.post(
        page.body.get("data-channel-endpoint", "/ux-channel/action"),  # the client's default
        json={
            "action": ctrl["data-channel-action"],
            "args": json.loads(ctrl.get("data-channel-args") or "{}"),
            "cap": ctrl.get("data-channel-cap"),
            "target": ctrl.get("data-channel-target"),
        },
        headers={"X-Channel": "1", "Origin": str(client.base_url)},
    )
    return res.status_code, (res.json().get("error") or {}).get("code")


def _press_every_control(app):
    """Open the first page and press each control."""
    with TestClient(app) as client:
        res = client.get("/")
        assert res.status_code == 200
        page = _Page(res.text)
        if page.controls:
            assert "/ux-channel/static/ux-channel.js" in res.text
        for ctrl in page.controls:
            action = ctrl["data-channel-action"]
            expected = (422, "validation") if action in REFUSES else (200, None)
            assert (action, *_press(client, page, ctrl)) == (action, *expected)
    return page


@pytest.mark.parametrize("name", APPS)
def test_example_opens_and_its_buttons_work(name):
    page = _press_every_control(_load(name).app)
    assert bool(page.controls) != (name in NO_CONTROLS)


@pytest.mark.parametrize("name", APPS)
def test_the_health_route_of_an_example_answers_only_ok(name):
    """It is open to everyone, and people copy examples."""
    res = TestClient(_load(name).app).get("/health")
    assert res.status_code == 404 or res.json() == {"ok": True}


def test_no_example_calls_the_doctor_in_a_route_of_its_own():
    """The Channel serves it under /ux-channel/dx, which asks for the trace token."""
    assert [n for n in APPS if ".doctor()" in (EXAMPLES / n / "app.py").read_text(encoding="utf-8")] == []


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


def _start_desk(name, env, monkeypatch, secret="a-secret-only-for-this-test-32-bytes!"):
    """The app as ``UX_CHANNEL_ENV=env`` starts it."""
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("UX_CHANNEL_ENV", env)
    monkeypatch.delenv("UX_CHANNEL_SECRET", raising=False)
    if secret:
        monkeypatch.setenv("UX_CHANNEL_SECRET", secret)
    monkeypatch.setenv("UX_CHANNEL_AGENT_TOKEN", "token-of-this-test")
    monkeypatch.setenv("UX_CHANNEL_ORIGIN", "http://desk.test")
    app = _load(name)
    client = TestClient(app.app, base_url="http://desk.test")
    return app, client, _Page(client.get("/").text)


@pytest.mark.parametrize("name", DESKS)
def test_a_desk_in_production_has_no_demo_identity(name, monkeypatch):
    app, client, page = _start_desk(name, "production", monkeypatch)
    assert len(page.controls) > 1
    for ctrl in page.controls:
        assert _press(client, page, ctrl) == (401, "unauthorized"), ctrl["data-channel-action"]
    # It is the login that is missing: with one, the same button works.
    app.ch.registry.auth_resolver = lambda _request: Principal.of(app.wp().claim.peer_id)
    assert _press(client, page, page.controls[0]) == (200, None)


@pytest.mark.parametrize("env, status", [("production", 401), ("development", 200)])
@pytest.mark.parametrize("name", DESKS)
def test_the_desk_api_is_for_development(name, env, status, monkeypatch):
    app, client, _ = _start_desk(name, env, monkeypatch)
    peer = app.wp().claim.peer_id
    paths = app.app.openapi()["paths"]
    routes = [(p, m.upper()) for p in paths if p.startswith("/api/") for m in paths[p]]
    assert ("/api/membership", "POST") in routes and ("/api/audit", "GET") in routes
    for path, method in routes:
        sent = {"json": {"sub": "manager"}} if method == "POST" else {}
        res = client.request(method, path, headers={"X-Channel": "1"}, **sent)
        assert (path, res.status_code) == (path, status)
    assert app.wp().claim.peer_id == (peer if env == "production" else "manager")


@pytest.mark.parametrize("name", ["mcp_verticals", "workplace_kit"])
def test_the_page_does_not_show_the_agent_token(name, monkeypatch):
    _, client, _ = _start_desk(name, "development", monkeypatch)
    assert "token-of-this-test" not in client.get("/").text


@pytest.mark.parametrize("name", DESKS)
def test_a_desk_in_production_needs_its_own_secret(name, monkeypatch):
    with pytest.raises(KeyError, match="UX_CHANNEL_SECRET"):
        _start_desk(name, "production", monkeypatch, secret=None)


@pytest.mark.parametrize("name", DESKS)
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
