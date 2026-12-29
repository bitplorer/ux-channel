"""The signed control of a widget's event (#401): its values are the visitor's, like those of a form."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Result
from ux_channel.bridge.bridge_protocol import BridgeFirewallError

SECRET = "dev-secret-key-32chars-minimum!!!!"


@pytest.fixture
def page():
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development(secret=SECRET, allow_memory_stores=True))
    ch.bridge.register("test-list", methods=("update",), events=("change",))
    calls = []

    @ch.registry.action("reorder")
    def reorder(list_id: int, order: list[str]) -> Result:
        calls.append((list_id, order))
        return Result.success()

    control = {
        "data-channel-action": "reorder",
        "data-channel-args": '{"list_id": 7}',
        "data-channel-cap": ch.registry.mint("reorder", {"list_id": 7}),
    }
    attrs = ch.bridge.event_attrs("tasks", "change", control, package="test-list")

    def send(form, *, cap=attrs["data-channel-cap"], headers=None):
        body = {"v": "1", "action": attrs["data-channel-action"], "args": {"list_id": 7}, "form": form, "cap": cap}
        return TestClient(app).post("/ux-channel/action", json=body, headers=headers or {"X-Channel": "1"}).json()

    return ch, attrs, send, calls


def test_attributes(page):
    _, attrs, _, _ = page
    assert (attrs["type"], attrs["id"], attrs["data-channel-action"]) == ("hidden", "tasks--change", "reorder")


def test_an_undeclared_event_raises(page):
    ch = page[0]
    with pytest.raises(BridgeFirewallError):
        ch.bridge.event_attrs("tasks", "click", {}, package="test-list")
    with pytest.raises(BridgeFirewallError):
        ch.bridge.event_attrs("tasks", "change", {}, package="test-nobody-registered-this")


def test_the_values_reach_the_action_and_replace_nothing_signed(page):
    _, _, send, calls = page
    assert send({"order": ["b", "a"], "list_id": 8})["ok"]
    assert calls == [(7, ["b", "a"])]


def test_no_way_past_the_cap_and_the_limits(page):
    _, _, send, calls = page
    assert not send({"order": ["a"]}, cap=None)["ok"]
    assert not send({"order": ["a"]}, cap="x")["ok"]
    assert not send({"order": ["a"] * 501})["ok"]
    assert not send({"order": {"a": {"b": 1}}})["ok"]
    assert calls == []
