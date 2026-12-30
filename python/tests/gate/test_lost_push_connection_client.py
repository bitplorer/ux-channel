"""A page gets its live updates again after a lost connection, however old its ticket is (#354).

The real client in jsdom. The test answers every request and runs every timer by hand.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from gate.test_review_r8_client_safe_href import _jsdom_api
from ux_channel import Channel, ChannelConfig
from ux_channel.render.kit import attr_string

_CLIENT = Path(__file__).resolve().parents[2] / "src" / "ux_channel" / "static" / "ux-channel.js"

_RUNNER = r"""
const { JSDOM } = require(process.argv[1]);
const src = require("fs").readFileSync(process.argv[2], "utf8");
const { kind, attrs, tickets } = JSON.parse(process.argv[4]);
const board = (n) => `<div data-channel-id="board"><b>${n}</b><input name="text"></div>`;
const page = (n, ticket) => `<!doctype html><body ${attrs} ${kind === "ws" ? 'data-channel-ws="/ux-channel/ws"' : ""}
  ${ticket ? `data-channel-push-ticket="${ticket}"` : ""}>${board(n)}<p data-channel-id="mine">${n}</p>
  <button data-channel-action="add" data-channel-cap="add-${n}">x</button></body>`;
const win = new JSDOM(page(1, tickets.ann1), {
  url: "https://app.test/shop?q=1", runScripts: "dangerously", pretendToBeVisual: true }).window;
const turns = async (n) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };
// A compressed ticket is unpacked in a thread, which takes any number of turns.
let unpacking = 0;
class Unpacked extends Response {
  json() {
    const claims = super.json(), done = () => turns(5).then(() => { unpacking--; });
    unpacking++;
    claims.then(done, done);
    return claims;
  }
}
Object.assign(win, { Blob, Response: Unpacked, DecompressionStream, Uint8Array });
const settle = async () => { do await turns(5); while (unpacking); };

let timers = [], gets = [], posts = [], told = [], now = 1e12, random = 0.5, hidden = false;
win.Date.now = () => now;
win.Math.random = () => random;
Object.defineProperty(win.document, "hidden", { get: () => hidden });
win.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers[timers.length - 1]; };
win.clearTimeout = (t) => { timers = timers.filter((x) => x !== t); };
win.fetch = (url, init) => new Promise((resolve, reject) => {
  const reply = (status, body) => { resolve({ ok: status === 200, status, headers: { get: () => "application/json" },
    text: async () => body, json: async () => body }); return settle(); };
  (init.method ? posts : gets).push({ reply, html: (body) => reply(200, body),
    fail: () => { reject(new Error("down")); return settle(); } });
});

// Both transports look the same to a test.
const lines = [];
class Line {
  constructor(url) { this.url = url; this.readyState = 0; lines.push(this); }
  get ticket() { return new URL(this.url, "https://app.test").searchParams.get("ticket"); }
  opened() { this.readyState = 1; this.onopen(); return settle(); }
  push(ops) { this.onmessage({ data: JSON.stringify({ type: "result", ok: true, ops }) }); return settle(); }
  lost() { this.readyState = 2; (this.onclose || this.onerror)({}); return settle(); }
  send() {}
  close() { this.readyState = 2; if (this.onclose) this.onclose({}); }
}
win.EventSource = win.WebSocket = Line;
win.eval(src);
const signs = [];
win.uxChannel.on("channel:connection", (d) => signs.push(d.online));
win.uxChannel.on("channel:error", (d) => told.push(d.entry.code));

const $ = (sel) => win.document.querySelector(sel);
const env = { win, $, page, board, tickets, lines, gets, posts, told, settle, turns,
  timers: () => timers,
  set: (o) => { if (o.now) now = o.now; if (o.random) random = o.random; },
  live: () => lines.filter((l) => l.readyState !== 2).length,
  // Runs the timer that a lost connection started.
  back: async () => { const t = timers.pop(); if (t) { t.fn(); await settle(); return t.ms; } },
  morph: (id, html) => [{ op: "morph", target: `[data-channel-id="${id}"]`, html }],
  type: (text) => { $("input").value = text; $("input").dispatchEvent(new win.Event("input", { bubbles: true })); },
  net: (name) => { win.dispatchEvent(new win.Event(name)); return settle(); },
  sign: () => $("html").hasAttribute("data-channel-offline"), signs,
  show: (yes) => { hidden = !yes; win.document.dispatchEvent(new win.Event("visibilitychange")); return settle(); } };

(async () => {
  await settle();
  timers = [];
  await lines[0].opened();
  const out = await (new Function("t", "with (t) { return (async () => {" + process.argv[3] + "})() }"))(env);
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
})().catch((err) => { console.error(err && err.stack || err); process.exit(1); });
"""


@pytest.fixture(scope="module")
def ch():
    channel = Channel.boot(
        config=ChannelConfig.development(secret="dev-secret-key-32chars-minimum!!!!", allow_memory_stores=True)
    )
    channel.live.bind("board", "board")
    return channel


@pytest.fixture(params=["sse", "ws"])
def run(request, ch):
    def _run(steps: str, topic: str = "board"):
        tickets = {
            "ann1": ch.sign_push("board", sub="ann"),
            "ann2": ch.sign_push("board", sub="ann"),
            "eve": ch.sign_push("board", sub="eve"),
            "packed": ch.sign_push("board", sub="ann", extra={"x": "y" * 400}),
        }
        assert tickets["packed"].startswith(".")  # compressed
        page = {
            "kind": request.param,
            "attrs": attr_string(ch.body_attrs(push_topic=topic, dev=False)),
            "tickets": tickets,
        }
        api = _jsdom_api()
        proc = subprocess.run(
            [shutil.which("node"), "-e", _RUNNER, str(api), str(_CLIENT), steps, json.dumps(page)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        return json.loads(proc.stdout)

    return _run


@pytest.mark.parametrize("ticket", ["ann2", "packed"])
def test_the_page_goes_on_with_a_fresh_ticket_and_what_it_missed(run, ticket):
    out = run(f"""
      await lines[0].lost(); await back();
      const early = lines.length;
      await gets[0].html(page(7, tickets.{ticket}));
      await lines[1].opened();
      const missed = $("b").textContent;
      await lines[1].push(morph("board", board(8)));
      return {{ early, missed, now: $("b").textContent, mine: $("[data-channel-id=mine]").textContent,
        fresh: lines[1].ticket === tickets.{ticket}, cap: $("button").getAttribute("data-channel-cap"),
        gets: gets.length, told }};
    """)
    assert out == {
        "early": 1,
        "missed": "7",
        "now": "8",
        "mine": "1",  # no push paints it
        "fresh": True,
        "cap": "add-7",  # one renewal for all
        "gets": 1,
        "told": [],
    }


def test_typed_text_stays_and_an_untouched_field_is_new(run):
    out = run("""
      const field = (v) => `<p data-channel-id="mine"><input name="n" value="${v}"></p>`;
      await lines[0].push(morph("mine", field(1))); // not bound: known from this push
      type("typed long ago");
      await lines[0].lost(); await back();
      await gets[0].html(page(7, tickets.ann2).replace('<p data-channel-id="mine">7</p>', field(2)));
      return [$("b").textContent, $("input[name=text]").value, $("input[name=n]").value, told];
    """)
    assert out == ["7", "typed long ago", "2", []]


@pytest.mark.parametrize(
    "answer",
    ["reply(0, '')", "reply(401, '')", "html(page(7, tickets.eve))", "html(page(7))", "html(page(7, 'x.y.z'))"],
    ids=["login ended", "refused", "another visitor", "no ticket", "unreadable ticket"],
)
def test_another_sign_in_ends_the_updates_and_tells_the_visitor(run, answer):
    out = run(f"""
      await lines[0].lost(); await back(); await gets[0].{answer};
      const text = $("#ux-channel-toasts").textContent, stays = timers().map((t) => t.ms);
      await show(false); await show(true);
      return {{ told, text, stays, live: live(), gets: gets.length, seen: $("b").textContent,
        cap: $("button").getAttribute("data-channel-cap") }};
    """)
    assert out == {
        "told": ["push_ended"],
        "text": "This page gets no live updates any more. Reload it to go on.",
        "stays": [2147483647],
        "live": 0,
        "gets": 1,
        "seen": "1",
        "cap": "add-1",
    }


def test_an_expired_cap_takes_nothing_of_another_visitor(run):
    out = run("""
      win.document.querySelector("button").click(); await settle();
      await posts[0].reply(200, { ok: false, v: "1", ops: [], error: { code: "cap_expired", message: "x" } });
      await gets[0].html(page(7, tickets.eve));
      return [posts.length, $("button").getAttribute("data-channel-cap"), told];
    """)
    assert out == [1, "add-1", ["cap_expired"]]


def test_waits_grow_and_are_spread_while_the_server_is_down(run):
    out = run("""
      const waits = [];
      await lines[0].lost();
      for (let i = 0; i < 6; i++) { waits.push(await back()); await (i % 2 ? gets[i].fail() : gets[i].reply(503, "")); }
      await back(); await gets[6].html(page(7, tickets.ann2)); await lines[1].opened();
      set({ now: 1e12 + 60000, random: 0.25 }); // open for a minute: the next loss is a new one
      await lines[1].lost(); waits.push(await back());
      return [waits, told];
    """)
    assert out == [[2000, 4000, 8000, 15000, 15000, 15000, 1000], []]


def test_a_connection_that_is_refused_again_and_again_ends(run):
    out = run("""
      await lines[0].lost();
      for (let i = 0; i < 6; i++) { await back(); await gets[i].html(page(7, tickets.ann2)); await lines[i + 1].lost(); }
      await show(true);
      return [lines.length, gets.length, live(), told];
    """)
    assert out == [7, 6, 0, ["push_ended"]]


def test_it_connects_also_when_the_regions_cannot_be_painted(run):
    out = run("""
      win.document.body.setAttribute("data-channel-push-regions", '{"not": "a list"}');
      await lines[0].lost(); await back(); await gets[0].html(page(7, tickets.ann2));
      return [gets.length, live(), timers().length];
    """)
    assert out == [1, 1, 0]


def test_a_hidden_tab_waits_until_it_is_seen(run):
    out = run("""
      await show(false); await lines[0].lost();
      const asleep = timers().length;
      await show(true);
      const seen = gets.length;
      await gets[0].html(page(7, tickets.ann2)); await lines[1].opened();
      await lines[1].lost(); await show(false); await back(); // hidden while it waited
      return [asleep, seen, gets.length, timers().length];
    """)
    assert out == [0, 1, 1, 0]


def test_what_came_after_the_page_was_asked_for_is_not_overwritten(run):
    out = run("""
      await lines[0].lost(); await back();
      await win.uxChannel.applyResult({ ok: true, ops: morph("board", board(9)) }); // the answer of an action
      await gets[0].html(page(7, tickets.ann2));
      return [$("b").textContent, live()];
    """)
    assert out == ["9", 1]


@pytest.mark.parametrize("run", ["sse"], indirect=True)
def test_several_streams_share_one_load(run):
    out = run(
        """
      await lines[1].opened(); await lines[0].lost(); await lines[1].lost(); await back();
      await gets[0].html(page(7, tickets.ann2));
      return [gets.length, lines.length, live(), timers().length];
    """,
        topic="board, other",
    )
    assert out == [1, 4, 2, 0]


@pytest.mark.parametrize("run", ["sse"], indirect=True)
def test_a_stream_that_the_app_ended_stays_closed(run):
    out = run("""
      await lines[0].lost(); win.uxChannel.unsubscribePush("board"); await back();
      return [gets.length, lines.length];
    """)
    assert out == [0, 1]


@pytest.mark.parametrize("run", ["ws"], indirect=True)
def test_a_socket_that_the_app_closed_stays_closed_until_it_asks_again(run):
    out = run("""
      const socket = win.uxChannel.subscribeWs();
      await lines[0].lost(); await back(); await gets[0].html(page(7, tickets.ann2)); await lines[1].opened();
      socket.close(); await settle(); // the one from before the loss
      const closed = [live(), timers().length];
      win.uxChannel.subscribeWs(); await lines[2].opened(); await lines[2].lost();
      return [closed, timers().length];
    """)
    assert out == [[0, 0], 1]


@pytest.mark.parametrize("answer", ["fail()", "reply(503, '')"])
def test_the_page_shows_that_the_server_is_away_until_it_is_back(run, answer):
    out = run(f"""
      await lines[0].lost();
      const dropped = sign();
      await back(); await gets[0].{answer};
      const away = sign();
      await back(); await gets[1].{answer};
      await back(); await gets[2].html(page(7, tickets.ann2));
      const loaded = sign();
      await lines[1].opened();
      return [dropped, away, loaded, sign(), signs];
    """)
    assert out == [False, True, True, False, [False, True]]


def test_a_connection_that_only_drops_shows_nothing(run):
    out = run("""
      await lines[0].lost(); await back(); await gets[0].html(page(7, tickets.ann2)); await lines[1].opened();
      return signs;
    """)
    assert out == []


@pytest.mark.parametrize("end", ["html(page(7, tickets.eve))", "refused"])
def test_the_sign_goes_when_the_updates_end(run, end):
    out = run(f"""
      await lines[0].lost(); await back(); await gets[0].fail();
      if ("{end}" === "refused") for (let i = 1; i < 7; i++) {{ await back(); await gets[i].html(page(7, tickets.ann2)); await lines[i].lost(); }}
      else {{ await back(); await gets[1].{"fail()" if end == "refused" else end}; }}
      return [signs, told];
    """)
    assert out == [[False, True], ["push_ended"]]


@pytest.mark.parametrize("run", ["sse"], indirect=True)
def test_the_sign_goes_when_the_app_ends_the_lost_stream(run):
    out = run("""
      await lines[0].lost(); await back(); await gets[0].fail();
      win.uxChannel.unsubscribePush("board");
      return signs;
    """)
    assert out == [False, True]


@pytest.mark.parametrize("run", ["sse"], indirect=True)
@pytest.mark.parametrize("app", ['unsubscribePush("board")', 'subscribePush("board"); await lines[1].opened()'])
def test_a_load_that_fails_for_a_line_that_is_gone_shows_nothing(run, app):
    out = run(f"""
      await lines[0].lost(); await back();
      win.uxChannel.{app};
      await gets[0].fail();
      return signs;
    """)
    assert out == []


@pytest.mark.parametrize("run", ["sse"], indirect=True)
def test_the_app_ends_a_stream_while_the_network_is_gone(run):
    out = run("""
      Object.defineProperty(win.navigator, "onLine", { get: () => false });
      await net("offline"); win.uxChannel.unsubscribePush("board");
      const gone = sign();
      await net("online");
      return [gone, signs];
    """)
    assert out == [True, [False, True]]


def test_no_network_shows_at_once_and_a_lost_line_is_tried_at_once(run):
    out = run("""
      await net("offline"); await net("offline");
      const gone = sign();
      await lines[0].lost(); await net("online");
      const tried = [sign(), gets.length];
      await gets[0].html(page(7, tickets.ann2)); await lines[1].opened();
      return [gone, tried, signs];
    """)
    assert out == [True, [True, 1], [False, True]]


def test_no_network_for_a_moment_that_no_line_noticed(run):
    out = run("""
      await net("offline"); await net("online");
      return [signs, gets.length];
    """)
    assert out == [[False, True], 0]


@pytest.mark.parametrize("run", ["sse"], indirect=True)
def test_a_page_without_a_line_believes_the_browser_and_no_failed_call(run):
    out = run("""
      win.uxChannel.unsubscribePush("board");
      win.document.querySelector("button").click(); await settle(); await posts[0].fail();
      const failed = [...signs];
      await net("offline"); await net("online");
      return [told, failed, signs, gets.length];
    """)
    assert out == [["network"], [], [False, True], 0]


def test_the_body_names_the_regions_of_its_topics(ch):
    assert ch.body_attrs(push_topic="x, board")["data-channel-push-regions"] == '["board"]'
    assert "data-channel-push-regions" not in ch.body_attrs(push_topic="x")
