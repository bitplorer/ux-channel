"""An MCP session is accepted only by the Channel that minted it (#115)."""

from __future__ import annotations

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel.host.context import Principal
from ux_channel import Channel, ChannelConfig


@pytest.fixture(autouse=True)
def redis_server(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "ux_channel.redis_extra._client",
        lambda url: fakeredis.FakeRedis(server=server, decode_responses=True),
    )
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)


def boot(secret, token, redis_url=None, path="/ux-channel"):
    app = FastAPI()
    config = ChannelConfig.development(
        secret=secret * 40,
        redis_url=redis_url,
        path=path,
        allow_memory_stores=True,
        mount_agent_mcp=True,
        agent_token=token,
        agent_principal=Principal(id="bot", scopes=("pos",)),
        agent_rooms=("desk",),
        rate_limit_per_minute=0,
    )
    Channel.boot(app, config=config)
    return TestClient(app, base_url=f"http://testserver{path}")


def mint(client, token):
    r = client.post(
        "/mcp/session",
        headers={"authorization": f"Bearer {token}"},
        json={"room": "desk", "sub": "bot", "scopes": ["pos"]},
    )
    assert r.status_code == 200
    return r.json()


def status(client, ticket):
    head = {"authorization": f"Bearer {ticket}"}
    return client.get("/mcp/resources", headers=head).status_code


@pytest.mark.parametrize("url", [None, "redis://cache:6379/0"], ids=["memory", "redis"])
@pytest.mark.parametrize(
    "other",
    [("b", "token-b"), ("b", "token-a"), ("a", "token-b"), ("a", "token-a", "/other")],
    ids=["secret and token", "secret", "token", "path"],
)
def test_another_channel_refuses_the_session(url, other):
    a, b = boot("a", "token-a", url), boot(*other[:2], url, *other[2:])
    session = mint(a, "token-a")
    assert (status(a, session["ticket"]), status(b, session["ticket"])) == (200, 401)
    # Nor can the other Channel end it by its id.
    b.post(
        "/mcp/session/revoke",
        headers={"authorization": f"Bearer {other[1]}"},
        json={"session_id": session["session_id"]},
    )
    assert status(a, session["ticket"]) == 200


def test_workers_of_one_channel_share_sessions_over_redis():
    one, two = (boot("a", "token-a", "redis://cache:6379/0") for _ in range(2))
    ticket = mint(one, "token-a")["ticket"]
    assert status(two, ticket) == 200
    head = {"authorization": f"Bearer {ticket}"}
    assert two.post("/mcp/session/revoke", headers=head, json={}).json()["revoked"]
    assert status(one, ticket) == 401


def test_booting_a_channel_with_redis_keeps_the_sessions_of_the_first():
    a = boot("a", "token-a")
    ticket = mint(a, "token-a")["ticket"]
    boot("b", "token-b", "redis://cache:6379/0")
    assert status(a, ticket) == 200
