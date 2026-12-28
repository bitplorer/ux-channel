"""Everything that a client can send as JSON has one limit on its depth."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from security.test_request_body_limit import POST_ROUTES, fastapi_app
from ux_channel.asgi.pipeline import MAX_BODY_DEPTH

SOCKETS = ["/ux-channel/ws?topics=public.x", "/ux-channel/rtc/ws?room=lobby&peer=p1"]


def _ping(levels, more=""):
    """A ping that is *levels* deep, itself included."""
    return '{"type":"ping","op":"ping"%s,"x":%s1%s}' % (more, "[" * (levels - 1), "]" * (levels - 1))


@pytest.mark.parametrize("url", SOCKETS)
@pytest.mark.parametrize("bad", [
    _ping(MAX_BODY_DEPTH + 1), _ping(5_000), _ping(100_000 // 4), _ping(1, ',"n":NaN'), _ping(1, ',"n":1%s' % ("0" * 30)),
], ids=["one too deep", "5000", "25000", "NaN", "big number"])
def test_a_message_that_breaks_the_rules_is_refused_and_the_socket_stays(url, bad):
    with TestClient(fastapi_app()).websocket_connect(url) as ws:
        def answer(text):
            ws.send_text(text)
            while (kind := ws.receive_json()["type"]) not in ("pong", "error"):
                pass
            return kind

        assert answer(_ping(MAX_BODY_DEPTH)) == "pong"
        assert answer(bad) == "error"
        assert answer(_ping(1)) == "pong"


# whep needs a live stream before it reads a body.
@pytest.mark.parametrize("path", [p for p in POST_ROUTES if "/whep/" not in p])
def test_a_body_that_is_too_deep_is_refused(path):
    client = TestClient(fastapi_app(), raise_server_exceptions=False)
    body = '{"x":%s%s}' % ("[" * 500, "]" * 500)
    headers = {"content-type": "application/json", "x-channel": "1", "authorization": "Bearer tok"}
    assert client.post(path, content=body, headers=headers).status_code == 400
