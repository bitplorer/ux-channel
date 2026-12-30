"""What ux-compose and ux-behavior rely on (PUBLIC_API_FREEZE.md, "For a framework on top")."""

from __future__ import annotations

import asyncio
import threading

import pytest

from ux_channel import ActionPolicy, Channel, ChannelConfig, Intent, Principal, state
from ux_channel.host import current_verified, no_visitor, reading_as
from ux_channel.host.ssr_state import NoSessionSubject
from ux_channel.protocol.targets import having
from ux_channel.security import client_ip_from_scope

ANN = Principal(id="ann")


def boot(**settings):
    config = ChannelConfig.development(secret="framework-names-secret-32-chars!", **{"cek": "off", **settings})
    return Channel.boot(config=config)


def call(ch, name, who=ANN):
    return ch.registry.dispatch(Intent(action=name, cap=ch.mint(name, {}, sub=who.id)), principal=who)


def test_a_page_is_read_as_its_visitor_and_as_nobody():
    ch = boot()
    note = state(ch).session("note", "none yet")
    ch.on("write")(lambda: note.set("of ann"))
    assert call(ch, "write").ok
    assert note.get() == "none yet"
    with reading_as("ann"):
        assert note.get() == "of ann"
        with pytest.raises(NoSessionSubject):
            note.set("a page writes nothing")
        with no_visitor():
            assert note.get() == "none yet"
        assert note.get() == "of ann"
    with reading_as("bob"):
        assert note.get() == "none yet"
    assert note.get() == "none yet"


def test_the_cap_of_an_action_wins_and_shared_values_are_of_the_app():
    ch, seen = boot(), []
    note, news = state(ch).session("note", "none yet"), state(ch).shared("news", "none")

    @ch.on("write")
    def write():
        with reading_as("bob"):
            note.set("of ann")
            seen.append(current_verified().subject)

    assert call(ch, "write").ok and seen == ["ann"]
    with reading_as("bob"):
        assert note.get() == "none yet"
        news.set("for all")
    assert news.get() == "for all"


def test_no_visitor_also_hides_the_visitor_of_an_action():
    ch, seen = boot(), []
    note = state(ch).session("note", "none yet")

    @ch.on("write")
    def write():
        note.set("of ann")
        with no_visitor():
            seen.extend([note.get(), current_verified()])
        seen.append(note.get())

    assert call(ch, "write").ok
    assert seen == ["none yet", None, "of ann"]


def test_the_verified_cap_belongs_to_the_action_that_runs():
    ch, seen, late = boot(), [], []

    @ch.on("look")
    async def look():
        async def after():
            await ended.wait()
            late.append(current_verified())

        late.append(asyncio.create_task(after()))
        seen.append(current_verified().subject)

    async def run():
        nonlocal ended
        ended = asyncio.Event()
        intent = Intent(action="look", cap=ch.mint("look", {}, sub="ann"))
        assert (await ch.registry.async_dispatch(intent, principal=ANN)).ok
        ended.set()
        await late[0]

    ended = None
    asyncio.run(run())
    assert seen == ["ann"] and late[1] is None and current_verified() is None


@pytest.mark.parametrize("scope, trusted, address", [
    ({"client": ("192.0.2.7", 5000)}, False, "192.0.2.7"),
    ({"client": ("2001:db8:1:2:3::4", 5000)}, False, "2001:db8:1:2::/64"),
    ({"client": ("192.0.2.7", 1), "headers": [(b"x-forwarded-for", b"198.51.100.1")]}, False, "192.0.2.7"),
    ({"client": ("192.0.2.7", 1), "headers": [(b"x-forwarded-for", b"198.51.100.1")]}, True, "198.51.100.1"),
    ({}, False, "unknown"),
])
def test_the_client_of_a_scope(scope, trusted, address):
    assert client_ip_from_scope(scope, trusted) == address


@pytest.mark.parametrize("value, written", [
    ("cart", "cart"),
    (7, "7"),
    ("a.b #c:d 'é'", "a.b #c:d 'é'"),
    ('a"b', r'a\"b'),
    ("a\\b", r"a\\b"),
    ('\\"], *', r'\\\"], *'),
    ("a\nb", r"a\a b"),
    ("a\fb", r"a\c b"),
    ("a\r\nb", r"a\d \a b"),
])
def test_a_selector_holds_any_value(value, written):
    assert having("data-row", value) == f'[data-row="{written}"]'


def test_a_policy_is_given_with_the_action():
    ch = boot()
    ch.registry.register("pay", lambda: None, policy=ActionPolicy(once=True))
    intent = Intent(action="pay", cap=ch.mint("pay", {}, sub="ann"))
    first, second = (ch.registry.dispatch(intent, principal=ANN) for _ in range(2))
    assert first.ok and not second.ok


@pytest.mark.parametrize("cek, host", [("off", False), ("adapt", False), ("require", True)])
def test_the_registry_says_who_checks_the_caps(cek, host):
    if cek != "off":
        pytest.importorskip("cek_host")
    assert boot(cek=cek).registry.uses_cap_host() is host


@pytest.mark.parametrize("limit", [None, 7])
@pytest.mark.parametrize("way", ["sync", "async", "request gone"])
def test_a_call_counts_until_it_has_ended(limit, way):
    ch = boot(max_in_flight=limit)
    count, inside, leave = ch.registry.actions_running, threading.Event(), threading.Event()

    @ch.on("slow")
    def slow():
        inside.set()
        assert leave.wait(30)

    async def run():
        intent = Intent(action="slow", cap=ch.mint("slow", {}, sub="ann"))
        task = asyncio.create_task(ch.registry.async_dispatch(intent, principal=ANN))
        assert await asyncio.to_thread(inside.wait, 30)
        assert count() == 1
        if way == "request gone":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert count() == 1
        leave.set()
        await ch.registry.join_actions(30)
        assert count() == 0
        await asyncio.gather(task, return_exceptions=True)

    if way == "sync":
        thread = threading.Thread(target=call, args=(ch, "slow"))
        thread.start()
        assert inside.wait(30) and count() == 1
        leave.set()
        thread.join(30)
    else:
        asyncio.run(run())
    assert count() == 0


def test_a_call_inside_a_call_counts_too():
    ch, seen = boot(), []
    ch.on("inner")(lambda: seen.append(ch.registry.actions_running()))

    @ch.on("outer")
    async def outer():
        seen.append(ch.registry.actions_running())
        await ch.registry.async_dispatch(Intent(action="inner", cap=ch.mint("inner", {}, sub="ann")))

    intent = Intent(action="outer", cap=ch.mint("outer", {}, sub="ann"))
    assert asyncio.run(ch.registry.async_dispatch(intent, principal=ANN)).ok
    assert seen == [1, 2] and ch.registry.actions_running() == 0


def test_a_call_that_fails_or_is_refused_is_not_counted_on():
    ch = boot()
    ch.on("boom")(lambda: 1 / 0)
    assert not call(ch, "boom").ok
    assert not ch.registry.dispatch(Intent(action="nothing of this name")).ok
    with pytest.raises(RuntimeError, match="async_dispatch"):
        asyncio.run(_sync_on_a_loop(ch))
    assert ch.registry.actions_running() == 0


async def _sync_on_a_loop(ch):
    ch.registry.dispatch(Intent(action="boom"))


def test_html_is_escaped_by_the_public_escape_of_ux_dom(monkeypatch):
    dom = pytest.importorskip("ux_dom.dom")
    from ux_channel.render import html_safe

    monkeypatch.setattr(html_safe, "_UX_ESCAPE", html_safe._UNSET)
    assert html_safe._html_escape("<a href='x'>&") == "&lt;a href=&#39;x&#39;&gt;&amp;"
    assert html_safe._UX_ESCAPE is dom.escape
