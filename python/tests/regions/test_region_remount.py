"""A Region that is mounted again swaps its actions in one step (#140)."""

from __future__ import annotations

import threading

import pytest

from ux_channel import Channel, ChannelConfig, Region
from ux_channel.host import region_component


@pytest.fixture
def ch():
    return Channel.boot(
        config=ChannelConfig.development(
            secret="region-remount-secret-32-bytes!!!!", allow_memory_stores=True
        )
    )


class Line(Region):
    uid = "line"

    def render(self, ctx):
        return "x"

    @Region.action(roles=("clerk",), summary="Bump")
    def bump(self):
        return None


class Till(Region):
    def render(self, ctx):
        return "x"

    @Region.action(name="pay")
    def pay(self):
        return None


def in_the_gap(ch, fn):
    """Run ``fn`` once, when a mount is about to register its first action."""
    real, todo = ch.on, [fn]

    def on(*args, **kwargs):
        if todo:
            todo.pop()()
        return real(*args, **kwargs)

    ch.on = on


@pytest.mark.parametrize("mounted", [False, True], ids=["new key", "same key again"])
def test_two_threads_can_make_the_same_keyed_region(ch, mounted):
    if mounted:
        Line.make(ch, "42")
    in_the_gap(ch, lambda: Line.make(ch, "42"))
    Line.make(ch, "42")
    assert ch.registry.action_meta("line.42.bump")["region_uid"] == "line:42"


def test_the_action_and_its_rules_stay_during_a_remount(ch):
    Line.make(ch, "42")
    before, seen = ch.registry.action_meta("line.42.bump"), []

    def call():
        cap = ch.mint("line.42.bump", {})
        seen.append(ch.registry.dispatch({"action": "line.42.bump", "args": {}, "cap": cap}))
        seen.append(ch.registry.action_meta("line.42.bump"))

    in_the_gap(ch, call)
    Line.make(ch, "42")
    assert seen[0].error.code == "unauthorized"  # nobody is signed in; it was not_found
    assert seen[1] == before == ch.registry.action_meta("line.42.bump")


def test_two_regions_still_cannot_take_one_action_name(ch, monkeypatch):
    real, blocked, errors = threading.RLock(), threading.Event(), []

    class Spy:
        def __enter__(self):
            if threading.current_thread() is rival:
                blocked.set()
            real.acquire()

        def __exit__(self, *exc):
            real.release()

    def mount_b():
        try:
            Till(ch, uid="b").mount()
        except ValueError as exc:
            errors.append(str(exc))

    def start_rival():
        rival.start()
        assert blocked.wait(10), "the other mount did not wait for this one"

    rival = threading.Thread(target=mount_b)
    monkeypatch.setattr(region_component, "_BIND", Spy())
    in_the_gap(ch, start_rival)
    Till(ch, uid="a").mount()
    rival.join(10)
    assert len(errors) == 1 and "already bound to region 'a'" in errors[0]
    assert ch.registry.action_meta("pay")["region_uid"] == "a"


def test_a_summary_that_was_taken_out_does_not_stay(ch):
    Line(ch).mount()

    class NoSummary(Line):
        @Region.action
        def bump(self):
            return None

    NoSummary(ch).mount()
    meta = ch.registry.action_meta("line.bump")
    assert not meta["summary"] and meta["roles"] == []
