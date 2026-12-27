"""Gate: host handshake + negotiate projection."""
from __future__ import annotations

import pytest

from ux_channel.enhance.handshake import HandshakeRegistry, PeerSession
from ux_channel.enhance import PeerHello


def test_accept_hello_and_project_drops_delta():
    reg = HandshakeRegistry()
    hello = PeerHello(surfaces=["dom.morph", "dom.toast"], features=["perception.v1"])
    reg.accept_hello("s1", hello)
    result = {
        "v": "1",
        "ok": True,
        "ops": [
            {"op": "morph", "target": "#a", "html": "x"},
            {"op": "delta.patch", "target": "#a", "patch": []},
            {"op": "toast", "message": "ok"},
        ],
    }
    out = reg.project_result("s1", result)
    kinds = [o["op"] for o in out["ops"]]
    assert kinds == ["morph", "toast"]


def test_default_session_keeps_classic():
    sess = PeerSession()
    ops, warnings = sess.project_ops([{"op": "morph", "target": "#x", "html": "1"}])
    assert ops[0]["op"] == "morph"
    assert warnings == []


def test_drop_session():
    reg = HandshakeRegistry()
    reg.accept_hello("s2", {"surfaces": ["dom.toast"]})
    reg.drop("s2")
    assert "s2" not in reg.sessions


def test_drop_waits_for_the_lock():
    """accept_hello iterates the sessions, so no other thread may change them then."""
    class Sessions(dict):
        def pop(self, *args):
            assert reg._lock.locked()
            return super().pop(*args)

    reg = HandshakeRegistry(sessions=Sessions(s=None))
    reg.drop("s")
    assert reg.sessions == {}


def _kinds(reg, session_id):
    ops = [{"op": "morph", "target": "#x", "html": "1"}, {"op": "toast", "message": "m"}]
    return [op["op"] for op in reg.project_result(session_id, {"ops": ops})["ops"]]


def test_the_longest_unused_session_is_dropped_and_can_say_hello_again():
    reg = HandshakeRegistry(max_sessions=2, idle_s=0)
    hello = {"surfaces": ["dom.toast"]}
    reg.accept_hello("ann", hello)
    reg.accept_hello("bob", hello)
    assert _kinds(reg, "ann") == ["toast"]  # in use, so bob is the oldest now
    reg.accept_hello("cat", hello)
    assert list(reg.sessions) == ["ann", "cat"]
    assert _kinds(reg, "bob") == ["morph", "toast"]  # as before a hello
    reg.accept_hello("bob", hello)
    assert _kinds(reg, "bob") == ["toast"]
    assert len(reg.sessions) == 2


def test_a_new_hello_never_pushes_out_a_session_in_use():
    reg = HandshakeRegistry(max_sessions=2)
    hello = {"surfaces": ["dom.toast"]}
    reg.accept_hello("ann", hello)
    reg.accept_hello("bob", hello)
    with pytest.raises(OverflowError):
        reg.accept_hello("cat", hello)
    reg.accept_hello("ann", hello)  # one that is kept may say hello again
    assert list(reg.sessions) == ["bob", "ann"]
    for sess in reg.sessions.values():
        sess.used -= reg.idle_s
    assert _kinds(reg, "bob") == ["toast"]  # a result is a use too
    reg.accept_hello("cat", hello)
    assert list(reg.sessions) == ["bob", "cat"]


def test_one_address_cannot_fill_the_table():
    reg = HandshakeRegistry(max_sessions=4, max_per_address=2)
    for sid, address in [("ann", "1"), ("eve1", "6"), ("eve2", "6")]:
        reg.accept_hello(sid, {}, address=address)
    _kinds(reg, "eve1")  # still in use
    with pytest.raises(OverflowError):
        reg.accept_hello("eve3", {}, address="6")
    reg.accept_hello("eve1", {}, address="7")  # moves to no other address
    with pytest.raises(OverflowError):
        reg.accept_hello("eve3", {}, address="6")
    reg.accept_hello("bob", {}, address="1")
    for sess in reg.sessions.values():
        sess.used -= reg.idle_s
    reg.accept_hello("eve3", {}, address="6")  # takes the place of its own, not of ann
    assert list(reg.sessions) == ["ann", "eve1", "bob", "eve3"]


def test_a_result_for_a_client_without_a_hello_keeps_nothing():
    reg = HandshakeRegistry()
    assert _kinds(reg, "nobody") == ["morph", "toast"]
    assert reg.sessions == {}
