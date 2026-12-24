"""Workplace.control mints a Cap only for what the room claim allows (#94)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig, Principal
from ux_channel.host.context import current_verified
from ux_channel.workplace import WorkplaceError, workplace

SECRET = "workplace-cap-scopes-secret-key-32b!!"


@pytest.fixture(params=["require", "off"])
def desk(request):
    """``post(claim_scopes, **control_kw)``: mint a Cap under a claim, then POST it."""
    app = FastAPI()
    config = ChannelConfig.development(
        secret=SECRET, allow_memory_stores=True, require_cap=True, cek=request.param
    )
    ch = Channel.boot(app, config=config)
    ch.registry.auth_resolver = lambda _request: Principal.of("clerk")

    def handler():
        claims = current_verified().claims
        scopes = claims.get("extra", {}).get("claim_scopes", ())
        return ch.done(notice=f"claim={','.join(scopes)} cap={claims.get('scopes')}")

    ch.registry.register("add_line", handler)
    ch.registry.register("kv.write", handler)
    client = TestClient(app)

    def post(claim_scopes, *, action="add_line", args=None, exp=None, **control_kw):
        args = args or {"sku": "X"}
        ticket = {"room": "pos", "peer_id": "clerk", "scopes": claim_scopes, "exp": exp}
        attrs = workplace(ch, ticket=ticket).control(action, trust=args, **control_kw)
        cap = attrs.as_dict()["data-channel-cap"]
        intent = {"v": "1", "action": action, "args": args, "cap": cap}
        return client.post("/ux-channel/action", json=intent)

    return post


@pytest.mark.parametrize("scopes", [["pos", "add"], ["add_line"], ["*"], []])
def test_allowed_action_runs(desk, scopes):
    r = desk(scopes)
    assert r.status_code == 200, r.text


def test_claim_scopes_are_signed_but_are_not_cap_scopes(desk):
    assert "claim=add,pos cap=None" in desk(["pos", "add"]).text


@pytest.mark.parametrize("enforce", [True, False])
@pytest.mark.parametrize(
    "scopes, kw",
    [
        (["pos"], {}),
        (["action"], {}),  # a cek resource kind, not a room permission
        (["pos", "add"], {"scopes": ["pos"]}),
        (["pos", "add"], {"scopes": ["admin"]}),
        (["pos", "add"], {"scopes": []}),
        ([], {"scopes": []}),
        (["pos"], {"action": "kv.write", "args": {"key": "claim:pos"}}),
        (["pos"], {"action": "kv.write", "args": {"key": "pos"}}),
        (["add"], {"exp": 1.0}),
        ([], {"exp": 1.0}),  # an expired claim without scopes is not an open desk
    ],
)
def test_no_cap_without_the_needed_claim_scope(desk, scopes, kw, enforce):
    with pytest.raises(WorkplaceError):
        desk(scopes, enforce=enforce, **kw)
