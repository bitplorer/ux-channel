"""The routes for the operator ask for the trace_token (#417)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.testclient import TestClient

from ux_channel import ActionRegistry, Channel, ChannelConfig
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.asgi.starlette import mount_channel_starlette, ready_response
from ux_channel.devtools.metrics_prom import PrometheusMetrics

BASE = "/ux-channel"
ROUTES = ["/metrics", "/rtc/metrics", "/version", "/dx", "/trace", "/trace/conversations"]


def _client(environment, **fields):
    app = FastAPI()
    app.state.ux_channel_metrics = metrics = PrometheusMetrics()
    metrics.incr("orders")
    fields = {"trace_enabled": True, "trace_capture_payloads": False, "trace_http": True, **fields}
    make = getattr(ChannelConfig, environment)
    Channel.boot(app, config=make("operator-routes-secret-0123456789-abcdef", allow_memory_stores=True, **fields))
    return TestClient(app, base_url="https://app.example.com")


@pytest.mark.parametrize("route", ROUTES)
def test_production_without_a_token_refuses(route):
    http = _client("production", inspect_enabled=True)
    assert http.get(BASE + route).status_code == 401
    assert http.get(BASE + route, headers={"authorization": "Bearer "}).status_code == 401


@pytest.mark.parametrize("environment", ["production", "development"])
@pytest.mark.parametrize("route", ROUTES)
def test_a_configured_token_is_needed(route, environment):
    http = _client(environment, inspect_enabled=True, trace_token="tök")
    for wrong in ("", "Bearer", "Bearer other", "Basic tök"):
        assert http.get(BASE + route, headers={"authorization": wrong.encode()}).status_code == 401
    assert http.get(BASE + route, params={"token": "tök"}).status_code == 200


def test_a_scraper_sends_the_token_as_a_bearer():
    http = _client("production", trace_token="scrape")
    got = http.get(f"{BASE}/metrics", headers={"authorization": "Bearer scrape"})
    assert got.status_code == 200 and "orders 1.0" in got.text


@pytest.mark.parametrize("route", ROUTES)
def test_development_needs_no_token_but_refuses_another_site(route):
    http = _client("development")
    assert http.get(BASE + route).status_code == 200
    assert http.get(BASE + route, headers={"origin": "https://evil.example"}).status_code == 401


def test_no_config_is_not_development():
    app = FastAPI()
    mount_channel(app, ActionRegistry(secret="operator-routes-secret-0123456789-abcdef"))
    for route in ("/metrics", "/rtc/metrics", "/version"):  # the others need trace_http
        assert TestClient(app).get(BASE + route).status_code == 401
    assert TestClient(app).get(f"{BASE}/catalog").status_code == 404


def test_the_catalog_is_for_development_or_who_asks_for_it():
    assert _client("development").get(f"{BASE}/catalog").status_code == 200
    assert _client("production").get(f"{BASE}/catalog").status_code == 404
    assert _client("production", health_list_actions=True).get(f"{BASE}/catalog").status_code == 200


def test_the_soak_harness_sends_the_token_and_does_not_show_it(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]))
    from scripts.soak.report import SloConfig
    from scripts.soak.scenarios import scenario_metrics_slo

    http = _client("production", trace_token="soak")
    monkeypatch.delenv("SOAK_TRACE_TOKEN", raising=False)
    assert scenario_metrics_slo(http, SloConfig()).error == "status 401"
    monkeypatch.setenv("SOAK_TRACE_TOKEN", "soak\n")
    assert scenario_metrics_slo(http, SloConfig()).ok
    monkeypatch.setenv("SOAK_TRACE_TOKEN", "hidden\x01word")
    with pytest.raises(ValueError) as refused:
        scenario_metrics_slo(http, SloConfig())
    assert "hidden" not in str(refused.value)


def test_dx_stays_off_in_production_without_inspect_enabled():
    http = _client("production", trace_token="t")
    assert http.get(f"{BASE}/dx", headers={"authorization": "Bearer t"}).status_code == 404


@pytest.mark.parametrize("mount", [mount_channel, mount_channel_starlette])
def test_ready_is_open_and_says_more_only_with_the_token(mount):
    config = ChannelConfig.production("operator-routes-secret-0123456789-abcdef", allow_memory_stores=True, trace_token="t")
    app = FastAPI() if mount is mount_channel else Starlette()
    mount(app, ActionRegistry.from_config(config), config=config)
    http, token = TestClient(app), {"authorization": "Bearer t"}
    got = http.get(f"{BASE}/ready")
    assert got.status_code == 200 and got.json() == {"ok": True, "status": "ready"}
    told = http.get(f"{BASE}/ready", headers=token).json()
    assert told["ok"] is True and told["version"] and told["has_nonce_store"] is True
    assert http.get(f"{BASE}/version").status_code == 401
    assert http.get(f"{BASE}/version", headers=token).json()["version"] == told["version"]


def test_not_ready_is_a_503_without_details():
    got = ready_response(Request({"type": "http", "headers": [], "query_string": b""}), None, None)
    assert got.status_code == 503 and json.loads(got.body) == {"ok": False, "status": "not_ready"}
