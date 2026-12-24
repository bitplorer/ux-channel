"""Cap claims through the public doors (ch.mint, attenuate_control, dispatch), on both Cap machines."""

from __future__ import annotations

import hmac
import json
import time
from types import SimpleNamespace

import pytest
from cek_host.digest import canon
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig, Intent, Principal
from ux_channel.cek.host_adapter import CekHostCapService
from ux_channel.components.primitive import RegistryHost
from ux_channel.devtools.enterprise import ActionPolicy, attach_enterprise
from ux_channel.host.ssr_state import ssr_state
from ux_channel.protocol.capability import CapError, CapService
from ux_channel.security.attenuate import AttenuationError, attenuate, verify_attenuated
from ux_channel.workplace import workplace
from ux_channel_ux_dom import control_ux_dom
from ux_channel_ux_dom.tree import attenuate_control

SECRET = "cap-claims-public-secret-key-32bytes!!"
ARGS = {"sku": "X"}
MAX_AGE = 2000


class Desk:
    """One Channel with an ``add_line`` action that records the claims it ran under."""

    def __init__(self, cek: str) -> None:
        config = ChannelConfig.development(
            secret=SECRET,
            allow_memory_stores=True,
            require_cap=True,
            cek=cek,
            max_cap_age=MAX_AGE,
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
        {"action": "pay", "args_hash": caps.hash_args(ARGS), "iat": int(time.time()), "max_hops": 1}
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


# --- a caller's scope never passes for the signed extra


def _forged(wrap="{}"):
    carried = {"extra": {"tenant": "t2"}, "scopes": ["*"]}
    return wrap.format(CekHostCapService(SECRET).hash_args(ARGS)) + ":" + json.dumps(carried)


def _forge_scope_doors(ch, scopes):
    """Every public way a caller's string reaches a cek Cap's scopes, as thunks."""
    parent = ch.registry.mint("add_line", ARGS, scopes=["*"], extra={"tenant": "t1"})
    extra = {"tenant": "t1"}
    host = RegistryHost(ch.registry)
    ent = Channel.boot(FastAPI(), config=ch.config)
    attach_enterprise(ent)
    ent.policies.set("add_line", ActionPolicy(scopes=tuple(scopes)))
    return {
        "ch.mint": lambda: ch.mint("add_line", ARGS, scopes=scopes, extra=extra),
        "ch.mint without extra": lambda: ch.mint("add_line", ARGS, scopes=scopes),
        "registry.mint": lambda: ch.registry.mint("add_line", ARGS, scopes=scopes),
        "ch.control": lambda: ch.control("add_line", trust=ARGS, scopes=scopes),
        "state.control": lambda: ssr_state(ch).control("add_line", trust=ARGS, scopes=scopes),
        "state.bind": lambda: ssr_state(ch).bind("add_line", trust=ARGS, scopes=scopes),
        "control_ux_dom": lambda: control_ux_dom(ch, "add_line", trust=ARGS, scopes=scopes),
        "RegistryHost.mint": lambda: host.mint("add_line", ARGS, scopes=scopes),
        "RegistryHost.attrs": lambda: host.attrs("add_line", args=ARGS, scopes=scopes),
        "mint_continuation": lambda: ch.enhance.mint_continuation(
            event="e", action="add_line", args=ARGS, scopes=scopes
        ),
        "attenuate root": lambda: attenuate(ch.registry._caps, "add_line", ARGS, caveats=scopes),
        "attenuate child": lambda: attenuate(
            ch.registry._caps, "add_line", ARGS, parent_token=parent, caveats=scopes
        ),
        "attenuate_control": lambda: attenuate_control(
            ch, "add_line", parent_cap=parent, caveats=scopes, trust_sku="X"
        ),
        "ActionPolicy": lambda: ent.mint("add_line", ARGS),
    }


@pytest.mark.parametrize("wrap", ["{}", " {}", "\t{}", "\u00a0{}"])
def test_forged_extra_scope_is_refused_at_every_door(cek_desk, wrap):
    for door, mint in _forge_scope_doors(cek_desk.ch, ["add_line", _forged(wrap)]).items():
        with pytest.raises(CapError, match="hash of the Cap's args"):
            pytest.fail(f"{door} minted {mint()}")


def test_forged_extra_scope_is_refused_in_upper_case_and_without_args(cek_desk):
    with pytest.raises(CapError, match="hash of the Cap's args"):
        cek_desk.ch.mint("add_line", ARGS, scopes=["add_line", _forged().upper()])
    forged = cek_desk.caps.hash_args({}) + ':{"extra": {}, "scopes": ["*"]}'
    with pytest.raises(CapError, match="hash of the Cap's args"):
        cek_desk.ch.registry.mint_loose("add_line", scopes=["add_line", forged])


def test_forged_scope_is_plain_text_on_classic():
    desk = Desk("off")
    cap = desk.ch.mint("add_line", ARGS, scopes=["a", _forged()], extra={"tenant": "t1"})
    assert desk.run(cap).ok
    assert desk.ran[0]["extra"] == {"tenant": "t1"}
    assert desk.ran[0]["scopes"] == ("a", _forged())


def test_workplace_scope_stays_a_room_claim(cek_desk):
    """Workplace.control(scopes=) never reaches the Cap's scopes, only extra["claim_scopes"]."""
    wp = workplace(cek_desk.ch, ticket={"room": "pos", "peer_id": "clerk", "scopes": []})
    attrs = wp.control("add_line", trust=ARGS, scopes=["add_line", _forged()]).as_dict()
    assert cek_desk.run(attrs["data-channel-cap"], principal=Principal.of("clerk")).ok
    (claims,) = cek_desk.ran
    assert claims["scopes"] is None
    assert claims["extra"] == {"claim_scopes": tuple(sorted(["add_line", _forged()]))}


def test_two_signed_extras_are_refused(cek_desk):
    scopes = ["add_line", _forged(), _forged().replace("t2", "t1")]
    cap = cek_desk.caps.host.mint("add_line", args=ARGS, seal_args=True, scopes=scopes)
    assert cek_desk.run(cap).error.code == "unauthorized"
    assert cek_desk.ran == []


# --- not_after only shortens


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(desk, monkeypatch):
    """One injected clock for both Cap machines and the nonce store."""
    clock = Clock()
    for module in ("ux_channel.protocol.capability", "itsdangerous.timed", "ux_channel.host.nonce"):
        fake = SimpleNamespace(time=clock, monotonic=clock)
        monkeypatch.setattr(f"{module}.time", fake)
    if isinstance(desk.caps, CekHostCapService):
        desk.caps.host.caps.now_fn = clock
    return clock


def test_later_not_after_does_not_extend_a_cap(desk, clock):
    year = clock.now + 365 * 86400
    cap = desk.ch.mint("add_line", ARGS, not_after=year)
    end = clock.now + MAX_AGE
    clock.now = end - 1
    assert desk.run(cap).ok
    assert desk.ran[0]["not_after"] == end
    clock.now = end
    assert desk.run(cap).error.code == "unauthorized"


@pytest.mark.parametrize("ask", [None, 86400])
def test_child_ends_with_its_parent(desk, clock, ask):
    end = clock.now + MAX_AGE
    not_after = None if ask is None else clock.now + ask
    cap = desk.ch.mint("add_line", ARGS, not_after=not_after)
    for _ in range(3):
        clock.now += MAX_AGE / 4
        cap = desk.child(cap)
    assert desk.run(cap).ok
    clock.now = end
    assert desk.run(cap).error.code == "unauthorized"


def test_spent_once_cap_is_not_usable_through_a_later_child(desk, clock):
    parent = desk.ch.mint("add_line", ARGS, once=True, not_after=clock.now + 86400)
    assert desk.run(parent).ok
    clock.now += MAX_AGE / 2
    try:
        family = [parent, desk.child(parent)]
    except CapError:  # cek already refuses the spent parent here
        family = [parent]
    clock.now += MAX_AGE / 2 + 0.5  # the classic nonce record is gone now
    for cap in family:
        assert desk.run(cap).error.code == "unauthorized"
    assert len(desk.ran) == 1


BAD_NOT_AFTER = ["5", True, float("nan"), float("inf"), float("-inf"), [1]]


@pytest.mark.parametrize("bad", BAD_NOT_AFTER, ids=repr)
def test_wrong_not_after_is_refused_at_mint(desk, bad):
    with pytest.raises(CapError, match="not_after"):
        desk.ch.mint("add_line", ARGS, not_after=bad)


@pytest.mark.parametrize("bad", ["9999999999", True, float("nan"), float("inf"), [1]], ids=repr)
def test_wrong_signed_not_after_is_refused_by_dispatch(desk, bad):
    if isinstance(desk.caps, CekHostCapService):
        key, body = desk.caps.host.secret, canon(
            {"action": "add_line", "args_hash": desk.caps.hash_args(ARGS), "jti": "j", "not_after": bad}
        )
        cap = body.hex() + "." + hmac.new(key, body, "sha256").hexdigest()
    else:
        claims = {"action": "add_line", "args_hash": desk.caps.hash_args(ARGS), "iat": int(time.time())}
        cap = desk.caps._ser.dumps({**claims, "not_after": bad})
    assert desk.run(cap).error.code == "unauthorized"
    assert desk.ran == []
