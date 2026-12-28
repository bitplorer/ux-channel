"""An after-hook that raises: the later hooks run and the caller gets the Result."""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.audit import attach_audit
from ux_channel.protocol.types import Intent


def _raises(intent, result):
    raise RuntimeError("boom")


async def _raises_later(intent, result):
    await asyncio.sleep(0)
    raise RuntimeError("boom")


def _raises_ok(intent, result):
    result.ok, result.error = True, None
    raise RuntimeError("boom")


@pytest.fixture
def site():
    app = FastAPI()
    ch = Channel.boot(app, config=ChannelConfig.development("s" * 40, require_cap=False))
    ch.ran = []

    @ch.on("act")
    def act():
        ch.ran.append(1)
        return ch.done(notice="Saved")

    ch.http = TestClient(app, raise_server_exceptions=False)
    return ch


def _call(ch, way, **intent):
    intent = Intent(**{"action": "act", **intent})
    return ch.registry.dispatch(intent) if way == "sync" else asyncio.run(ch.registry.async_dispatch(intent))


WAYS = [("sync", _raises), ("async", _raises), ("async", _raises_later)]


@pytest.mark.parametrize("way, hook", WAYS)
def test_the_later_hooks_run_and_the_result_stays(site, caplog, way, hook):
    later = []
    site.after(hook)
    site.after(lambda intent, result: later.append(result.ok))
    with caplog.at_level(logging.ERROR, "ux_channel"):
        result = _call(site, way)
    assert result.ok and result.ops
    assert later == [True] and site.ran == [1]
    [record] = [r for r in caplog.records if "after_hook_failed" in r.getMessage()]
    assert hook.__name__ in record.getMessage() and record.exc_info


@pytest.mark.parametrize("way, hook", WAYS)
def test_a_retry_gets_the_stored_result(site, way, hook):
    site.after(hook)
    first = _call(site, way, idempotency_key="k")
    again = _call(site, way, idempotency_key="k")
    assert first.ok and (again.ok, again.ops) == (True, first.ops)
    assert site.ran == [1]


@pytest.mark.parametrize("way", ["sync", "async"])
def test_a_refusal_stays_a_refusal(site, way):
    later = []
    site.after(_raises_ok)
    site.after(lambda intent, result: later.append(result.ok))
    result = _call(site, way, action="nobody")
    assert (result.ok, result.error.code) == (False, "not_found")
    assert later == [False]


def _cancels(intent, result):
    raise asyncio.CancelledError


async def _cancels_later(intent, result):
    raise asyncio.CancelledError


@pytest.mark.parametrize("way, hook", [("sync", _cancels), ("async", _cancels), ("async", _cancels_later)])
def test_a_hook_that_cancels_cancels_after_the_others(site, way, hook):
    later = []
    site.after(hook)
    site.after(lambda intent, result: later.append(result.ok))
    with pytest.raises(asyncio.CancelledError):
        _call(site, way, idempotency_key="k")
    assert later == [True]
    site.registry.hooks.after.clear()
    assert _call(site, way, idempotency_key="k").ok  # the stored Result
    assert site.ran == [1]


def test_the_log_line_stays_one_line(site, caplog):
    class Hook:
        __call__ = staticmethod(_raises)

        def __repr__(self):
            raise RuntimeError("no name")

    site.after(Hook())
    with caplog.at_level(logging.ERROR, "ux_channel"):
        _call(site, "sync", action="a\nb")
    [line] = [r.getMessage() for r in caplog.records if "after_hook_failed" in r.getMessage()]
    assert "\n" not in line and "'Hook'" in line


def test_the_visitor_gets_the_result_and_the_audit_its_entry(site):
    site.after(_raises)
    audit = attach_audit(site)
    head, intent = {"X-Channel": "1"}, {"v": "1", "action": "act"}

    one = site.http.post("/ux-channel/action", json=intent, headers=head)
    assert (one.status_code, one.json()["ok"]) == (200, True)

    many = site.http.post("/ux-channel/batch", json={"intents": [intent, intent]}, headers=head)
    assert [r["ok"] for r in many.json()["batch"]] == [True, True]

    with site.http.websocket_connect("/ux-channel/ws?topics=public.x") as ws:
        ws.send_json({"type": "intent", **intent})
        while (message := ws.receive_json())["type"] in ("hello", "subscribed"):
            pass
    assert message["ok"] is True
    assert len(audit.export()["intents"]) == len(site.ran) == 4
