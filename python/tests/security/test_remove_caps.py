"""``remove_caps`` takes the Caps of one key out of a text, and nothing else."""

from __future__ import annotations

import pytest

from ux_channel.cek.host_adapter import CekHostCapService
from ux_channel.protocol.capability import CapService

KEY, OLD, OTHER = "remove-caps-key-32-bytes-long!!!", "the-key-before-the-rotation-32-b", "another-app-with-its-own-key-32b"
KINDS = {
    "channel": lambda key, **kw: CapService(key, **kw),
    "cek": lambda key, **kw: CekHostCapService(key, **kw),
}


@pytest.fixture(params=KINDS)
def make(request):
    return KINDS[request.param]


def _some(caps):
    """Short and long Caps, so that the Channel format is once plain and once compressed."""
    yield caps.mint("a")
    yield caps.mint("Cart.add", {"sku": "tee"}, sub="ann", once=True)
    yield caps.mint("a", extra={"action": "b", "next": [{"action": i} for i in range(4)]})
    yield caps.mint("pay", {"note": "x" * 50}, scopes=["read"] * 30, extra={"k": "v" * 300})


@pytest.mark.parametrize("around", ['"%s"', "?cap=%s&x=1", "x%sy", "a.%s.b", "0f%s0f", "-%s_", "\\u00e9%s\\u00e9"])
def test_a_cap_goes_wherever_it_stands(make, around):
    caps = make(KEY)
    for cap in _some(caps):
        text = around % cap
        assert caps.remove_caps(text + " and " + text) == around % "" + " and " + around % ""


STARTS = ["eyJhY3Rpb24iO", ".eJ", "7b22616374696f6e223a"]


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("more", ["", "x.abcd", "x.abcd.", "00.", "." + "0" * 64])
def test_text_before_a_cap_cannot_hide_it(make, start, more):
    caps = make(KEY)
    for cap in _some(caps):
        for before in (start + more, (start + more) * 40):
            left = caps.remove_caps(before + cap + cap)
            assert cap[-27:] not in left and left.startswith(before[:-1])


@pytest.mark.parametrize("piece", [*STARTS, "a", "a.", "eyJhY3Rpb24iO.abcdef.", "0" * 30 + "."])
def test_a_long_text_is_read_once(make, piece):
    """Read again from every start, this takes minutes."""
    text = piece * (2_000_000 // len(piece))
    assert make(KEY).remove_caps(text) == text


def test_an_expired_cap_goes_too(make):
    caps = make(KEY)
    old = caps.mint("a", not_after=1.0)
    assert caps.remove_caps(f"[{old}]") == "[]"


def test_a_cap_of_the_key_before_a_rotation_goes_too():
    caps = CapService(KEY, previous_secrets=[OLD])
    assert caps.remove_caps(f"[{CapService(OLD).mint('a')}]") == "[]"


def test_what_only_looks_like_a_cap_stays(make):
    caps = make(KEY)
    broken = [cap[:i] + ("0" if cap[i] != "0" else "1") + cap[i + 1 :] for cap in _some(caps) for i in [cap.rindex(".") + 1]]
    for cap in [*_some(make(OTHER)), *broken]:
        assert caps.remove_caps(cap) == cap
    for text in ("", "v1.eJ.x", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0." + "a" * 43, "7b22.ff", "file.eJ-name.2026-01-01." + "z" * 27):
        assert caps.remove_caps(text) == text
