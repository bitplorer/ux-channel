"""attenuate(parent_token=) only narrows, on both Cap machines (#92)."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig
from ux_channel.cek.host_adapter import CekHostCapService
from ux_channel.host.nonce import MemoryNonceStore
from ux_channel.protocol.capability import CapError, CapService
from ux_channel.security.attenuate import attenuate, verify_attenuated
from ux_channel_ux_dom.tree import attenuate_control

SECRET = "attenuate-narrows-secret-key-32bytes!!"
ARGS = {"order_id": "1"}


@pytest.fixture(params=["cek", "classic"])
def caps(request):
    if request.param == "cek":
        return CekHostCapService(SECRET)
    return CapService(SECRET, nonce_store=MemoryNonceStore())


def test_child_verifies_and_is_bound_to_its_parent(caps):
    parent = attenuate(caps, "pay", ARGS, caveats=["pay", "refund"])
    child = attenuate(caps, "pay", ARGS, parent_token=parent, caveats=["pay"])
    env = verify_attenuated(caps, child, "pay", ARGS, parent_token=parent)
    assert env.caveats == ("pay",)
    other = attenuate(caps, "pay", ARGS, caveats=["pay", "other"])
    with pytest.raises(CapError, match="fingerprint"):
        verify_attenuated(caps, child, "pay", ARGS, parent_token=other)


@pytest.mark.parametrize(
    "action, args, kw",
    [
        ("pay", ARGS, {"caveats": ["pay", "admin"]}),
        ("pay", ARGS, {"caveats": ["*"]}),
        ("pay", {"order_id": "2"}, {}),
        ("refund", ARGS, {}),
        ("pay", ARGS, {"sub": "mallory"}),
    ],
)
def test_widened_child_is_refused(caps, action, args, kw):
    parent = caps.mint("pay", ARGS, scopes=["pay"], sub="alice")
    with pytest.raises(CapError):
        attenuate(caps, action, args, parent_token=parent, **{"sub": "alice", **kw})


def test_child_without_caveats_inherits_the_parents(caps):
    parent = attenuate(caps, "pay", ARGS, caveats=["pay"])
    child = attenuate(caps, "pay", ARGS, parent_token=parent)
    assert verify_attenuated(caps, child, "pay", ARGS).caveats == ("pay",)


def test_child_keeps_the_subject(caps):
    parent = caps.mint("pay", ARGS, sub="alice")
    child = attenuate(caps, "pay", ARGS, parent_token=parent, sub="alice")
    assert verify_attenuated(caps, child, "pay", ARGS, expected_sub="alice").sub == "alice"
    with pytest.raises(CapError):
        caps.verify(child, "pay", ARGS, expected_sub="mallory")


def test_omitted_subject_never_unbinds_the_child():
    classic = CapService(SECRET)
    parent = classic.mint("pay", ARGS, sub="alice")
    child = attenuate(classic, "pay", ARGS, parent_token=parent)
    assert classic.verify(child, "pay", ARGS)["sub"] == "alice"
    # cek refuses the parent itself when its subject is not stated.
    cek = CekHostCapService(SECRET)
    with pytest.raises(CapError, match="subject"):
        attenuate(cek, "pay", ARGS, parent_token=cek.mint("pay", ARGS, sub="alice"))


def test_child_never_outlives_its_parent(caps):
    not_after = int(time.time()) + 1000
    parent = caps.mint("pay", ARGS, not_after=not_after)
    child = attenuate(caps, "pay", ARGS, parent_token=parent)
    assert caps.verify(child, "pay", ARGS)["not_after"] == not_after
    with pytest.raises(CapError, match="expired"):
        caps.verify(caps.mint("pay", ARGS, not_after=1), "pay", ARGS)


def test_once_parent_and_its_children_are_one_use(caps):
    parent = caps.mint("pay", ARGS, once=True)
    first = attenuate(caps, "pay", ARGS, parent_token=parent)
    second = attenuate(caps, "pay", ARGS, parent_token=parent)
    caps.verify(first, "pay", ARGS)
    for token in (first, second, parent):
        with pytest.raises(CapError):
            caps.verify(token, "pay", ARGS)


def test_once_children_of_a_reusable_parent_are_separate(caps):
    parent = caps.mint("pay", ARGS)
    for _ in range(2):
        child = attenuate(caps, "pay", ARGS, parent_token=parent, once=True)
        caps.verify(child, "pay", ARGS)


def test_empty_parent_is_refused(caps):
    with pytest.raises(CapError):
        attenuate(caps, "pay", ARGS, parent_token="")


def test_empty_parent_cap_never_becomes_a_root_control():
    config = ChannelConfig.development(secret=SECRET, allow_memory_stores=True)
    ch = Channel.boot(FastAPI(), config=config)
    with pytest.raises(CapError):
        attenuate_control(ch, "pay", parent_cap="", trust_order_id="1")


def test_cek_extra_is_signed_and_grants_nothing():
    caps = CekHostCapService(SECRET)
    claims = caps.verify(caps.mint("pay", ARGS, extra={"tenant": "t1"}), "pay", ARGS)
    assert claims["extra"] == {"tenant": "t1"}
    with pytest.raises(CapError, match="scope"):
        caps.verify(caps.mint("pay", ARGS, scopes=["refund"], extra={"a": 1}), "pay", ARGS)
    with pytest.raises(CapError, match="reserved"):
        caps.mint("pay", ARGS, scopes=['extra:{"parent_fp": "x"}'])
