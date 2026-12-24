"""Workplace.control Caps carry the room claim scopes, and cek enforces them (#94)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.host.context import current_verified
from ux_channel.workplace import WorkplaceError, workplace

SECRET = "workplace-cap-scopes-secret-key-32b!!"


@pytest.fixture
def desk():
    """``post(claim_scopes, **control_kw)``: mint add_line under a claim, then POST it."""
    app = FastAPI()
    config = ChannelConfig.development(
        secret=SECRET, allow_memory_stores=True, require_cap=True
    )
    ch = Channel.boot(app, config=config)
    ch.registry.auth_resolver = lambda _request: Principal.of("clerk")

    @ch.on
    def add_line(sku: str = ""):
        return ch.done(notice=",".join(current_verified().claims.get("scopes") or ()))

    client = TestClient(app)

    def post(claim_scopes, **control_kw):
        wp = workplace(ch, ticket={"room": "pos", "peer_id": "clerk", "scopes": claim_scopes})
        attrs = wp.control(add_line, trust_sku="X", **control_kw).as_dict()
        intent = {"v": "1", "action": "add_line", "args": {"sku": "X"}}
        intent["cap"] = attrs["data-channel-cap"]
        return client.post("/ux-channel/action", json=intent)

    return post


@pytest.mark.parametrize("scopes", [["pos", "add"], ["add_line"], ["*"], []])
def test_allowed_action_runs(desk, scopes):
    r = desk(scopes)
    assert r.status_code == 200, r.text


def test_claim_scopes_are_signed_into_the_cap(desk):
    assert "claim:add,claim:pos,action" in desk(["pos", "add"]).text


@pytest.mark.parametrize(
    "scopes, kw",
    [
        (["pos"], {"enforce": False}),
        (["action"], {"enforce": False}),  # a cek resource kind, not a room permission
        (["pos", "add"], {"scopes": ["pos"]}),
    ],
)
def test_cap_without_the_needed_claim_scope_is_refused(desk, scopes, kw):
    r = desk(scopes, **kw)
    assert r.status_code == 401
    assert "scope does not allow resource" in r.text


def test_control_refuses_an_action_outside_the_claim(desk):
    with pytest.raises(WorkplaceError):
        desk(["pos"])


def test_scopes_outside_the_claim_never_mint_an_unrestricted_cap(desk):
    with pytest.raises(WorkplaceError):
        desk(["pos", "add"], scopes=["admin"])
