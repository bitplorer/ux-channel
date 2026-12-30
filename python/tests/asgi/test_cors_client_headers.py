"""``apply_cors`` lets the browser client work from another origin.

The header names come from the client's source, so a header added there and
not in ``transport/cors.py`` fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.testclient import TestClient

import ux_channel
from ux_channel import ActionRegistry, Channel, ChannelConfig
from ux_channel.asgi.starlette import mount_channel_starlette
from ux_channel.transport.cors import apply_cors

SPA = "https://app.example.com"
STATIC = Path(ux_channel.__file__).parent / "static"


def _client_headers() -> tuple[set[str], set[str]]:
    """Header names the client files send, and those they read from a response."""
    sent: set[str] = set()
    read: set[str] = set()
    for path in STATIC.rglob("*.js"):
        js = re.sub(r"^\s*(?://|/?\*).*$", "", path.read_text(encoding="utf-8"), flags=re.M)
        read.update(re.findall(r"headers\.get\([\"']([\w-]+)[\"']", js))
        # "X-Channel" in quotes anywhere, and the plain keys (Accept) of a headers object.
        sent.update(re.findall(r"[\"']([A-Z][A-Za-z]*(?:-[A-Z][A-Za-z]*)+)[\"']", js))
        for body in re.findall(r"(?:[hH]eaders\s*[:=(]|var h =)\s*\{([^}]*)\}", js):
            sent.update(re.findall(r"[\"']?([A-Za-z-]+)[\"']?\s*:", body))
    return sent - {"Retry-After"}, {name.lower() for name in read}


SENT, READ = _client_headers()

CALLS = [  # every request in the client files
    ("POST", "/ux-channel/action"),
    ("POST", "/ux-channel/upload"),
    ("POST", "/ux-channel/rtc"),
    ("GET", "/ux-channel/rtc"),
    ("GET", "/ux-channel/rtc/ice"),
    ("GET", "/ux-channel/trace"),
    ("POST", "/ux-channel/trace/client"),
    ("DELETE", "/ux-channel/trace"),
]


@pytest.fixture(params=["fastapi", "starlette"])
def app(request):
    config = ChannelConfig.production("test-only-0123456789-abcdefghijklm", allow_memory_stores=True, allowed_origins=[SPA])
    if request.param == "fastapi":
        app = FastAPI()
        Channel.boot(app, config=config)
    else:
        app = Starlette()
        mount_channel_starlette(app, ActionRegistry("test-only-0123456789-abcdefghijklm", config=config), config=config)
    apply_cors(app, origins=[SPA])
    return app

def _preflight(app, path, method, headers, origin=SPA):
    ask = {"Origin": origin, "Access-Control-Request-Method": method, "Access-Control-Request-Headers": headers}
    return TestClient(app).options(path, headers=ask)


def test_the_names_are_found_in_the_client():
    assert {"Accept", "Content-Type", "X-Channel", "X-Channel-Client-Version", "X-Channel-Rtc-Ticket"} <= SENT
    assert "retry-after" in READ


@pytest.mark.parametrize("method, path", CALLS)
def test_a_preflight_allows_every_header_the_client_sends(app, method, path):
    res = _preflight(app, path, method, ", ".join(sorted(SENT)))
    assert res.status_code == 200, res.text
    assert res.headers["access-control-allow-origin"] == SPA

def test_the_page_can_read_the_response_headers_the_client_reads(app):
    res = TestClient(app).post("/ux-channel/action", json={}, headers={"Origin": SPA, "X-Channel": "1"})
    assert res.headers["access-control-allow-origin"] == SPA
    exposed = {name.strip().lower() for name in res.headers["access-control-expose-headers"].split(",")}
    assert READ - {"content-type"} <= exposed  # a page can always read Content-Type


def test_another_origin_or_an_unknown_header_is_still_refused(app):
    other = _preflight(app, "/ux-channel/action", "POST", "X-Channel", origin="https://other.example")
    assert other.status_code == 400 and "access-control-allow-origin" not in other.headers
    assert _preflight(app, "/ux-channel/action", "POST", "X-Unknown").status_code == 400
