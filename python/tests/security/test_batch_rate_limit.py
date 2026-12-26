"""A batch is no cheap way around the limit per address: each entry counts as a call."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Result
from ux_channel.asgi.core import handle_action_asgi
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.security.ratelimit import MemoryRateLimiter

RUN = {"action": "run"}


class Site:
    def __init__(self, *, burst=4, per_minute=1, **boot):
        app = FastAPI()
        # The registry has a limiter per action name too; only the one per address is under test.
        cfg = ChannelConfig.development("s" * 40, require_cap=False, rate_limit_per_minute=0)
        ch = Channel.boot(config=cfg)
        limited = ChannelConfig.development(
            "s" * 40, require_cap=False, rate_limit_per_minute=per_minute, rate_limit_burst=burst
        )
        mount_channel(app, ch.registry, config=limited, **boot)
        self.registry = ch.registry
        self.runs = 0

        @ch.registry.action("run")
        def run():
            self.runs += 1
            return Result.success()

        @ch.registry.action("busy", idempotent=True)
        def busy():
            self.runs += 1
            return Result.failure("unavailable", "later", retryable=True)

        self.client = TestClient(app)

    def post(self, route, body, **headers):
        return self.client.post(f"/ux-channel{route}", json=body, headers={"x-channel": "1", **headers})

    def batch(self, *entries, headers=None, **options):
        return self.post("/batch", {"batch": list(entries), **options}, **(headers or {}))


def test_each_entry_counts_and_the_budget_is_the_one_of_action():
    site = Site(burst=4)
    assert site.batch(RUN, RUN, RUN).status_code == 200
    assert site.post("/action", RUN).status_code == 200
    assert site.post("/action", RUN).status_code == 429
    response = site.batch(RUN)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "rate_limited"
    assert site.runs == 4


def test_a_batch_that_does_not_fit_runs_nothing_and_says_when_it_will():
    site = Site(burst=4, per_minute=6)
    assert site.batch(RUN, RUN).status_code == 200
    response = site.batch(RUN, RUN, RUN)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) == 30  # three calls, at one per 10 s
    assert site.runs == 2


def test_a_batch_that_can_never_fit_is_too_large_instead():
    site = Site(burst=4)
    response = site.batch(*[RUN] * 5)
    assert response.status_code == 413
    assert site.runs == 0


@pytest.mark.parametrize("body", [b"{", b"[]", b'{"batch": []}'])
def test_a_batch_without_entries_counts_as_one_call(body):
    site = Site(burst=1)
    headers = {"x-channel": "1", "content-type": "application/json"}
    codes = [site.client.post("/ux-channel/batch", content=body, headers=headers).status_code for _ in "12"]
    assert codes[0] in (200, 400) and codes[1] == 429


def test_each_retry_counts_too():
    site = Site(burst=3)
    response = site.batch({"action": "busy"}, retry_retryable=True, max_retries=5, retry_backoff_ms=0)
    assert response.json()["meta"]["retry"]["attempts"] == [3]
    assert site.runs == 3


@pytest.mark.parametrize("trusted", [True, False])
def test_the_address_is_the_one_action_uses(trusted):
    if trusted:
        with pytest.warns(UserWarning, match="X-Forwarded-For"):
            site = Site(burst=1, trusted_proxy=True)
    else:
        site = Site(burst=1)
    codes = [site.batch(RUN, headers={"x-forwarded-for": ip}).status_code
             for ip in ("203.0.113.1", "203.0.113.1", "203.0.113.2")]
    assert codes == [200, 429, 200 if trusted else 429]


def test_no_limit_when_it_is_turned_off():
    site = Site(per_minute=0)
    assert [site.batch(*[RUN] * 16).status_code for _ in range(3)] == [200] * 3


def test_the_plain_asgi_host_says_how_long_to_wait_too():
    site = Site()
    limiter = MemoryRateLimiter(rate_per_minute=6, burst=1)
    cfg = ChannelConfig.development("s" * 40, require_cap=False)

    async def app(scope, receive, send):
        await handle_action_asgi(scope, receive, send, site.registry, config=cfg, ip_limiter=limiter)

    client = TestClient(app)
    first, second = (client.post("/", json=RUN, headers={"x-channel": "1"}) for _ in range(2))
    assert (first.status_code, second.status_code) == (200, 429)
    assert second.headers["retry-after"] == "20"  # this call and the try, at one per 10 s
