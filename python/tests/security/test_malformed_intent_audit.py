"""An action that ran is answered and audited, whatever else its Intent carries."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.cek.encode import hello_to_manifest, hello_to_profile
from ux_channel.devtools.audit import attach_audit


@pytest.fixture
def site():
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development("s" * 40, require_cap=False))
    ch.audited = attach_audit(ch)
    ch.ran = []

    @ch.on("act")
    def act():
        ch.ran.append(1)
        return ch.done(notice="Saved")

    ch.http = TestClient(app, raise_server_exceptions=False)
    return ch


def _action(ch, intent):
    answer = ch.http.post("/ux-channel/action", json=intent, headers={"X-Channel": "1"})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _batch(ch, intent):
    answer = ch.http.post("/ux-channel/batch", json={"intents": [intent]}, headers={"X-Channel": "1"})
    assert answer.status_code == 200, answer.text
    return answer.json()["batch"][0]


def _websocket(ch, intent):
    with ch.http.websocket_connect("/ux-channel/ws?topics=public.x") as ws:
        ws.send_json({"type": "intent", **intent})
        while (message := ws.receive_json())["type"] in ("hello", "subscribed"):
            pass
    return message


WRONG = [True, 5, 1.5, "web.v1", {"web.v1": 1}]


@pytest.mark.parametrize("send", [_action, _batch, _websocket])
@pytest.mark.parametrize("key", ["profiles", "features"])
@pytest.mark.parametrize("value", WRONG, ids=repr)
def test_an_action_that_ran_is_answered_and_audited(site, send, key, value):
    intent = {"v": "1", "action": "act", "meta": {"hello": {key: value}}, "idempotency_key": "k"}
    first = send(site, intent)
    assert first["ok"] is True
    assert len(site.audited.export()["intents"]) == 1

    again = send(site, intent)
    assert (again["ok"], again["ops"]) == (True, first["ops"])
    assert site.ran == [1]


@pytest.mark.parametrize("value", WRONG, ids=repr)
def test_a_value_of_the_wrong_type_counts_as_left_out(value):
    hello = {"profiles": value, "features": value}
    assert hello_to_profile(hello) == hello_to_profile({})
    assert hello_to_manifest(hello) == hello_to_manifest({})
