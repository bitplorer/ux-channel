"""Cap claims through the public doors (ch.mint, attenuate_control, dispatch), on both Cap machines."""

from __future__ import annotations

import time

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig, Intent, Principal
from ux_channel.cek.host_adapter import CekHostCapService
from ux_channel.protocol.capability import CapError, CapService
from ux_channel.security.attenuate import AttenuationError, attenuate, verify_attenuated
from ux_channel_ux_dom.tree import attenuate_control

SECRET = "cap-claims-public-secret-key-32bytes!!"
ARGS = {"sku": "X"}


class Desk:
    """One Channel with an ``add_line`` action that records the claims it ran under."""

    def __init__(self, cek: str) -> None:
        config = ChannelConfig.development(
            secret=SECRET, allow_memory_stores=True, require_cap=True, cek=cek
        )
        self.ch = Channel.boot(FastAPI(), config=config)
        self.caps = self.ch.registry._caps
        self.ran: list = []
        self.ch.registry.register("add_line", self._record)
        self.ch.registry.register("kv.write", self._record)

    def _record(self, ctx):
        self.ran.append(ctx.verified.claims)
        return self.ch.done()

    def run(self, cap, action="add_line", args=ARGS, principal=None):
        intent = Intent(action=action, args=args, cap=cap)
        return self.ch.registry.dispatch(intent, principal=principal)

    def child(self, parent, **kw):
        attrs = attenuate_control(
            self.ch, "add_line", parent_cap=parent, trust_sku="X", **kw
        )
        return attrs["data_channel_cap"]


@pytest.fixture(params=["require", "off"])
def desk(request):
    return Desk(request.param)


@pytest.fixture
def cek_desk():
    return Desk("require")


# --- 1. no claim is lost on the way through ch.mint


def test_minted_not_after_is_enforced(desk):
    r = desk.run(desk.ch.mint("add_line", ARGS, not_after=time.time() - 1))
    assert r.error.code == "unauthorized" and desk.ran == []
    not_after = int(time.time()) + 1000
    assert desk.run(desk.ch.mint("add_line", ARGS, not_after=not_after)).ok
    assert desk.ran[0]["not_after"] == not_after


@pytest.mark.parametrize("name", ["subject", "scope", "expires", "tier"])
def test_unknown_mint_keyword_is_a_type_error(desk, name):
    for mint in (desk.ch.mint, desk.ch.registry.mint, desk.caps.mint):
        with pytest.raises(TypeError, match=name):
            mint("add_line", ARGS, **{name: "x"})
    with pytest.raises(TypeError, match=name):
        desk.ch.registry.mint_loose("add_line", **{name: "x"})


# --- 2. a child carries its parent's extra


def test_child_carries_the_parents_extra(desk):
    parent = desk.ch.mint("add_line", ARGS, extra={"read_only": True, "n": {"a": [1]}})
    grandchild = desk.child(desk.child(parent))
    assert desk.run(grandchild).ok
    (claims,) = desk.ran
    assert claims["extra"]["read_only"] is True
    assert claims["extra"]["n"] == {"a": (1,)}
    assert claims["extra"].keys() == {"read_only", "n", "parent_fp"}


@pytest.mark.parametrize("extra", [{"tenant": "t2"}, {"admin": True}])
def test_child_cannot_change_or_add_extra(desk, extra):
    parent = desk.ch.mint("add_line", ARGS, extra={"tenant": "t1"})
    with pytest.raises(AttenuationError, match="extra"):
        attenuate(desk.caps, "add_line", ARGS, parent_token=parent, extra=extra)


def test_parent_claim_a_child_cannot_carry_is_refused():
    caps = CapService(SECRET)
    parent = caps._ser.dumps(
        {"action": "pay", "args_hash": caps.hash_args(ARGS), "iat": 1, "max_hops": 1}
    )
    with pytest.raises(AttenuationError, match="max_hops"):
        attenuate(caps, "pay", ARGS, parent_token=parent)


# --- 3. a child never gains a scope


@pytest.mark.parametrize("caveat", ["admin", "action", "add_line", "claim:admin", "*"])
def test_child_of_a_scopeless_cap_gains_no_scope(desk, caveat):
    with pytest.raises(AttenuationError):
        desk.child(desk.ch.mint("add_line", ARGS), caveats=[caveat])


def test_child_reports_the_scopes_of_its_parent(desk):
    parent = desk.ch.mint("add_line", ARGS)
    child = desk.child(parent)
    assert desk.run(parent).ok and desk.run(child).ok
    assert [c.get("scopes") for c in desk.ran] == [None, None]
    assert verify_attenuated(desk.caps, child, "add_line", ARGS).caveats == ()
    with pytest.raises(CapError, match="scopes"):
        desk.caps.verify(child, "add_line", ARGS, required_scopes=["admin"])


def test_star_parent_and_its_child_agree_on_required_scopes(desk):
    parent = desk.ch.mint("add_line", ARGS, scopes=["*"])
    child = desk.child(parent, caveats=["add_line"])
    for token, need in ((parent, "admin"), (child, "add_line")):
        assert desk.caps.verify(token, "add_line", ARGS, required_scopes=[need])
    with pytest.raises(CapError, match="scopes"):
        desk.caps.verify(child, "add_line", ARGS, required_scopes=["admin"])


# --- 5. the signed extra never matches a cek resource


def test_no_visitor_key_can_match_the_signed_extra(cek_desk):
    """A visitor who knows every token of an earlier Cap still cannot name one as the key."""
    args, seen = {"key": "a"}, set()
    for _ in range(3):
        cap = cek_desk.ch.mint("kv.write", args, scopes=["refund"], extra={"a": 1})
        assert cek_desk.run(cap, "kv.write", args).error.code == "unauthorized"
        tokens = cek_desk.caps.host.caps.decode(cap)["scopes"]
        assert args["key"] not in tokens
        seen.update(tokens)
        args = {"key": tokens[-1]}
    assert len(seen) == 4  # "refund" and three different carriers
    old = {"key": 'extra:{"a": 1}'}
    cap = cek_desk.ch.mint("kv.write", old, scopes=["refund"], extra={"a": 1})
    assert cek_desk.run(cap, "kv.write", old).error.code == "unauthorized"
    assert cek_desk.ran == []


# --- 8, 9 and the size limit


def test_attenuate_control_narrows_a_subject_bound_cap(desk):
    parent = desk.ch.mint("add_line", ARGS, sub="clerk")
    child = desk.child(parent, sub="clerk")
    assert desk.run(child, principal=Principal.of("clerk")).ok
    assert desk.run(child, principal=Principal.of("mallory")).error.code == "unauthorized"


@pytest.mark.parametrize("tail", ["zz", "[]", "{}"])
def test_malformed_signed_extra_is_a_cap_error(cek_desk, tail):
    host = cek_desk.caps.host
    for prefix in ("extra", cek_desk.caps.hash_args(ARGS)):
        cap = host.mint("add_line", args=ARGS, seal_args=True, scopes=["admin", "*", f"{prefix}:{tail}"])
        if prefix == "extra":  # an ordinary scope: nothing parses it
            assert cek_desk.run(cap).ok
        else:
            assert cek_desk.run(cap).error.code == "unauthorized"


@pytest.mark.parametrize("extra", [{"x": "a" * 5000}, {("a",): 1}])
def test_oversized_or_non_json_extra_is_refused(desk, extra):
    with pytest.raises(CapError, match="extra"):
        desk.ch.mint("add_line", ARGS, extra=extra)


def test_extra_reads_back_the_same_on_both_machines():
    extra = {"at": 1.5, "who": "é", "none": None, "deep": {"b": [True]}}
    for caps in (CapService(SECRET), CekHostCapService(SECRET)):
        assert caps.verify(caps.mint("pay", ARGS, extra=extra), "pay", ARGS)["extra"] == extra
