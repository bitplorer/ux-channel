"""The runnable examples open, and a wrong input answers with its message (#186)."""
from __future__ import annotations

import importlib
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

APPS = [
    "components_demo",
    "counter",
    "io_mesh_workplace",
    "mcp_verticals",
    "payment_agents",
    "plugins_demo",
    "pulse_desk",
    "workplace_kit",
    "workplace_lab",
    "workplace_pos",
]


def _load(name):
    return importlib.import_module(f"examples.{name}.app")


@pytest.mark.parametrize("name", APPS)
def test_example_page_opens(name):
    page = TestClient(_load(name).app).get("/")
    assert page.status_code == 200
    if name not in ("mcp_verticals", "payment_agents"):  # plain pages, no client script
        assert "/ux-channel/static/ux-channel.js" in page.text
        assert 'data-channel-endpoint="/ux-channel/action"' in page.text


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
