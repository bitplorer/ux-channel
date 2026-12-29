"""An empty list of rights gives no rights, and a narrowed claim never gets more than it had."""

from __future__ import annotations

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig
from ux_channel.foundations.io_channel import (
    IoChannelError,
    IoRoomClaim,
    event_args_for_intent,
    protocol_from_mapping,
)
from ux_channel.protocol.capability import CapError
from ux_channel.security.attenuate import AttenuationError, attenuate
from ux_channel.security.tree_cap import TreeCapError, TreeEnvelope, nest_envelope, validate_control
from ux_channel.workplace import (
    WorkplaceError,
    claim_from_workplace_ticket,
    issue_mesh_membership,
    workplace,
    workplace_from_membership,
)
from ux_channel_ux_dom import compile_capability_tree, nest_page

ARGS = {"sku": "X"}
NONE = [list, lambda: filter(None, [])]  # an iterator is true, also when it gives nothing


@pytest.fixture(params=["require", "off"])
def ch(request):
    config = ChannelConfig.development(
        secret="empty-is-not-everything-key-32bytes!!", allow_memory_stores=True, cek=request.param
    )
    ch = Channel.boot(FastAPI(), config=config)
    ch.registry.register("pos.add", lambda sku="": ch.done())
    return ch


def desk(ch, *scopes, exp=None):
    return workplace(ch, ticket={"room": "pos", "peer_id": "clerk", "scopes": scopes, "exp": exp})


def test_a_claim_without_scopes_allows_nothing(ch):
    assert not desk(ch).allows_action("pos.add")
    assert desk(ch, "*").allows_action("pos.add")


@pytest.mark.parametrize("prefer", ["workplace_ticket", "rtc"])
def test_a_membership_without_scopes_allows_nothing(ch, prefer):
    member = issue_mesh_membership(ch, "pos", sub="clerk")
    assert not workplace_from_membership(ch, member, prefer=prefer).allows_action("pos.add")


@pytest.mark.parametrize("claim", ["pos", "*"])
@pytest.mark.parametrize("none", NONE)
def test_a_ticket_that_would_be_empty_is_refused(ch, claim, none):
    with pytest.raises(WorkplaceError):
        desk(ch, claim).mint_ticket(scopes=none())
    with pytest.raises(WorkplaceError):
        desk(ch, "pos").mint_ticket(scopes=["reports"])


def test_a_ticket_keeps_only_the_scopes_of_the_claim(ch):
    ticket = desk(ch, "pos", "view").mint_ticket(scopes=["pos", "admin"])
    claim = claim_from_workplace_ticket(ch.config, ticket, revocations=ch.registry.revocations)
    assert claim.scopes == {"pos"}


def test_an_expired_claim_gives_no_new_ticket(ch):
    with pytest.raises(WorkplaceError):
        desk(ch, "pos", exp=1.0).mint_ticket()


@pytest.mark.parametrize("none", NONE)
def test_narrow_to_nothing_is_an_error(ch, none):
    with pytest.raises(IoChannelError):
        IoRoomClaim(room="pos", scopes=frozenset({"pos"}), peer_id="p").narrow(none())
    with pytest.raises(IoChannelError):
        desk(ch, "pos").narrow(none())


def test_a_claim_to_everything_can_be_narrowed(ch):
    member = desk(ch, "*").narrow(["view"])
    assert not member.allows_action("pos.add")


def test_a_peer_without_scopes_does_not_get_those_of_the_claim(ch):
    assert desk(ch, "pos").peer("agent", scopes=[]).scopes == ()
    assert desk(ch, "pos").peer("agent").scopes == ("pos",)


@pytest.mark.parametrize("none", NONE)
def test_an_empty_scope_list_mints_no_cap(ch, none):
    for mint in (
        lambda: ch.mint("pos.add", ARGS, scopes=none()),
        lambda: ch.control("pos.add", trust=ARGS, scopes=none()),
        lambda: ch.enhance.mint_continuation(event="e", action="pos.add", args=ARGS, scopes=none()),
    ):
        with pytest.raises(CapError):
            mint()


@pytest.mark.parametrize("none", NONE)
def test_empty_caveats_do_not_inherit_those_of_the_parent(ch, none):
    caps = ch.registry._caps
    parent = attenuate(caps, "pos.add", ARGS, caveats=["pos"])
    with pytest.raises(AttenuationError):
        attenuate(caps, "pos.add", ARGS, parent_token=parent, caveats=none())


@pytest.mark.parametrize("parent", ["pay", "*"])
@pytest.mark.parametrize("none", NONE)
def test_a_tree_node_cannot_be_narrowed_to_nothing(parent, none):
    with pytest.raises(TreeCapError):
        nest_envelope(TreeEnvelope(scopes=frozenset({parent})), scopes=none())


@pytest.mark.parametrize("none", NONE)
def test_a_tree_without_scopes_allows_no_control(none):
    with pytest.raises(TreeCapError):
        validate_control(nest_page(scopes=none()), action="pay")
    page = {"tag": "button", "control": {"action": "pay"}}
    with pytest.raises(TreeCapError):
        compile_capability_tree(page, scopes=none())
    compile_capability_tree(page)


def test_empty_trust_lets_no_trust_value_through():
    page = nest_page(scopes=["pay"], trust={"order_id": "9"})
    for env in (nest_envelope(page, trust={}), nest_page(scopes=["pay"], trust={})):
        validate_control(env, action="pay")
        with pytest.raises(TreeCapError):
            validate_control(env, action="pay", trust={"order_id": "10"})
        with pytest.raises(TreeCapError):
            nest_envelope(env, trust={"order_id": "10"})
    validate_control(nest_page(scopes=["pay"]), action="pay", trust={"order_id": "10"})


def test_an_empty_key_list_lets_no_event_key_through():
    assert event_args_for_intent("scan", {"sku": "X"}, allow_keys=()) == {"event": "scan"}
    assert event_args_for_intent("scan", {"sku": "X"}) == {"event": "scan", "sku": "X"}
    methods = {"read": {"allow_event_keys": []}, "write": {}}
    loaded = protocol_from_mapping({"name": "p", "methods": methods}).methods
    assert loaded["read"].allow_event_keys == ()
    assert loaded["write"].allow_event_keys is None
