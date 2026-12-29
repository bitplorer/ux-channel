"""What an app's own code says when it fails goes to the log; the caller gets a fixed text."""

from __future__ import annotations

import asyncio
import logging

import pytest

from ux_channel import ActionError, ActionRegistry, Channel
from ux_channel.host.config import ChannelConfig
from ux_channel.mcp.resources import read_resource
from ux_channel.protocol.types import Result
from ux_channel.security.policy import PolicyEngine, get_policy, set_policy
from ux_channel.security.push_security import authorize_push_subscribe
from ux_channel.security.security_events import get_security_bus

DETAIL = "detail-of-the-app"


def fails(*args, **kwargs):
    raise RuntimeError(DETAIL)


@pytest.fixture
def ch():
    channel = Channel(
        ActionRegistry.from_config(ChannelConfig.development(
            secret="app-error-text-secret-32-chars-min", allow_memory_stores=True,
            require_cap=False, cek="off", expose_internal_errors=False,
        ))
    )

    @channel.action("ping")
    def ping():
        return Result.success()

    return channel


@pytest.fixture
def rules():
    before, engine = get_policy(), PolicyEngine()
    set_policy(engine)
    yield engine
    set_policy(before)


def dispatch(ch, how):
    if how == "async":
        return asyncio.run(ch.registry.async_dispatch({"action": "ping"}))
    if how == "parallel":
        return ch.dispatch_parallel([{"action": "ping"}])[0]
    if how == "parallel async":
        return asyncio.run(ch.dispatch_parallel_async([{"action": "ping"}]))[0]
    return ch.registry.dispatch({"action": "ping"})


@pytest.mark.parametrize("how", ["sync", "async", "parallel", "parallel async"])
def test_auth_resolver(ch, caplog, how):
    ch.registry.auth_resolver = fails
    result = dispatch(ch, how)
    assert (result.error.code, result.error.message) == ("unauthorized", "auth_resolver failed")
    assert DETAIL not in str(result.to_dict())
    assert DETAIL in caplog.text
    assert DETAIL not in str(get_security_bus().recent())


@pytest.mark.parametrize("make", [
    lambda **kw: Channel(ActionRegistry.from_config(ChannelConfig.development(allow_memory_stores=True, **kw))),
    lambda **kw: Channel.boot(**kw),
])
def test_development_keeps_the_text_of_an_action_in_the_log(make, caplog):
    ch = make(secret="app-error-text-secret-32-chars-min", require_cap=False, cek="off")
    ch.action("ping")(fails)

    @ch.action("refuse")
    def refuse():
        raise ActionError("conflict", "This name is taken")

    result = dispatch(ch, "sync")
    assert (result.error.code, result.error.message) == ("internal", "internal error")
    assert DETAIL not in str(result.to_dict()) and DETAIL in caplog.text
    # What the author wrote for the visitor still arrives.
    assert ch.registry.dispatch({"action": "refuse"}).error.message == "This name is taken"


def test_auth_resolver_shows_the_text_when_errors_are_exposed(ch):
    ch.registry.expose_internal_errors = True
    ch.registry.auth_resolver = fails
    assert dispatch(ch, "sync").error.message == f"auth_resolver failed: {DETAIL}"


def test_action_rule(ch, rules, caplog):
    rules.allow_action(fails)
    result = dispatch(ch, "sync")
    assert (result.error.code, result.error.message) == ("forbidden", "policy error")
    assert DETAIL in caplog.text


def test_topic_rule(ch, rules, caplog):
    rules.allow_topic(fails)
    assert authorize_push_subscribe(ch.config, "orders") == (False, "policy error")
    assert DETAIL in caplog.text


@pytest.mark.parametrize("how", ["parallel", "parallel async"])
def test_dispatch_that_raises(ch, monkeypatch, caplog, how):
    monkeypatch.setattr(ch.registry, "async_dispatch" if "async" in how else "dispatch", fails)
    result = dispatch(ch, how)
    assert (result.error.code, result.error.message) == ("internal", "internal error")
    assert DETAIL in caplog.text


def test_action_limiter(ch, monkeypatch, caplog):
    class Limiter:
        wait = fails

    monkeypatch.setattr(ch.registry, "action_limiter", Limiter())
    result = asyncio.run(ch.registry.async_dispatch({"action": "ping"}, client="192.0.2.1"))
    assert (result.error.code, result.error.message) == ("unavailable", "rate limiter unavailable")
    assert DETAIL in caplog.text


def test_situation_of_a_room(caplog):
    with caplog.at_level(logging.ERROR):
        answer = read_resource("uid://situation/r1", rooms=["r1"], situation_fn=fails)
    assert "situation unavailable" in answer["text"] and DETAIL not in answer["text"]
    assert DETAIL in caplog.text
