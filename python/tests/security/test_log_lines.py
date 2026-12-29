"""A text that a caller wrote is short and on one line in the log, also when the call is refused."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.agent_runtime.tool_audit import AuditEvent, LoggingAuditSink
from ux_channel.protocol.types import Intent, Result
from ux_channel.security.security_events import SecurityEventBus, get_security_bus, set_security_bus

LONG = "a\nb\x1b" + "x" * 50_000


@pytest.fixture
def site(caplog):
    caplog.set_level(logging.INFO, "ux_channel")
    before = get_security_bus()
    set_security_bus(SecurityEventBus())
    app = FastAPI()
    yield Channel.boot(app, config=ChannelConfig.development("s" * 40, require_cap=False, push_require_auth=True)), app
    set_security_bus(before)


def _line(caplog, start):
    lines = [r.getMessage() for r in caplog.records if start in r.getMessage()]
    assert lines and all(line.isprintable() and len(line) < 1000 for line in lines)
    return lines[0]


def test_a_refused_topic(site, caplog):
    assert TestClient(site[1]).get("/ux-channel/push/a%0Ab" + "x" * 5000).status_code == 401
    assert "topic=a\\nbxxx" in _line(caplog, "kind=push_deny")
    [event] = get_security_bus().recent(kind="push_deny")
    assert event["topic"] == "a\nb" + "x" * 497


def _raises(intent, result):
    raise RuntimeError("boom")


@pytest.mark.parametrize("hook, start", [
    (_raises, "after_hook_failed"),
    (lambda intent, result: 5, "after_hook_ignored"),
    (lambda intent, result: Result.success(), "after_hook_refusal_kept action"),
])
def test_an_after_hook_of_a_refused_name(site, caplog, hook, start):
    site[0].after(hook)
    assert not site[0].registry.dispatch(Intent(action=LONG)).ok
    assert "a\\nb\\x1bxxx" in _line(caplog, start)


def test_a_tool_call(caplog):
    caplog.set_level(logging.INFO, "ux_channel")
    LoggingAuditSink().write(AuditEvent(ts=0, session_id=LONG, agent_id=LONG, action=LONG, ok=False, duration_ms=0))
    assert "action=a\\nb\\x1bxxx" in _line(caplog, "agent_audit")
