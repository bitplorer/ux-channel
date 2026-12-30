"""ux-bridge.js in node: what happens to an island while its library still loads (#169)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from ux_channel.bridge.bridge_scaffold import _WIDGETS_JS_PACKAGES

_STATIC = Path(str(files("ux_channel"))) / "static"

# ``hosts`` is the page. Each mount logs, then waits until the scenario ends its load.
_PAGE = """
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const load = (path) => vm.runInThisContext(readFileSync(path, "utf8"), path);
let hosts = [];
const host = (name, pkg, attrs = { "data-channel-bridge-id": "w", "data-channel-bridge-package": pkg }) => ({
  name, style: {}, classList: { add() {} }, appendChild() {}, cloneNode() { return this; },
  get isConnected() { return hosts.includes(this); },
  getAttribute: (a) => attrs[a] ?? null, hasAttribute: (a) => a in attrs, setAttribute(a, v) { attrs[a] = v; },
});
const scripts = [];
globalThis.document = {
  getElementById: () => null,
  createElement: () => ({ style: {} }),
  head: { appendChild(el) { if (el.src) scripts.push(el); } },
  querySelector: () => hosts[0] || null,
  querySelectorAll: () => hosts,
};
const log = [];
const loads = [];
console.warn = console.info = (...args) => log.push(args.join(" "));
process.on("unhandledRejection", (e) => log.push("reported " + (e.message || e)));
load(process.argv[2] + "/ux-bridge.js");
const bridge = globalThis.uxBridge;
const pending = () => new Promise((ok, no) => loads.push({ ok, fail: (m) => no(new Error(m)) }));
const handle = (name, extra) => ({
  update: (p) => log.push(`update ${name} ${p}`),
  destroy: () => log.push(`destroy ${name}`),
  ...extra,
});
bridge.register("slow", {
  mount(el) { log.push(`mount ${el.name}`); return pending().then(() => handle(el.name)); },
});
bridge.register("ready", { // as widgets.js: the handle is there at once, the library later
  mount(el) { log.push(`mount ${el.name}`); return handle(el.name, { ready: pending() }); },
});
const settle = () => new Promise((ok) => setTimeout(() => setImmediate(ok), 0));
const scan = () => { bridge.scan(document); return settle(); };
const mounted = () => Object.values(bridge.instances).map((i) => i.el.name);
(async () => {
  const pkg = process.argv[3];
  const a = host("a", pkg), b = host("b", pkg);
  hosts = [a];
  SCENARIO
  process.stdout.write(JSON.stringify([log, mounted()]));
})();
"""


def _run(scenario: str, package: str) -> list:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.run(
        [node, "-", str(_STATIC), package],
        input=_PAGE.replace("SCENARIO", scenario),
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("package", ["slow", "ready"])
@pytest.mark.parametrize(
    ("scenario", "log", "mounted"),
    [
        pytest.param(
            "bridge.scan(document); bridge.scan(document); await scan();"
            "loads[0].ok(); await settle(); await scan();",
            ["mount a"], ["a"],
            id="scans mount a host once",
        ),
        pytest.param(
            "const op = { op: 'bridge.mount', id: 'w', package: pkg };"
            "bridge.apply(op); const last = bridge.apply(op); await settle();"
            "loads[0].ok(); await settle(); loads[1].ok(); await last;",
            ["mount a", "destroy a", "mount a"], ["a"],
            id="the second of two mounts disposes the first",
        ),
        pytest.param(
            "await scan(); hosts = []; await settle(); loads[0].ok(); await settle();",
            ["mount a", "destroy a"], [],
            id="a removed host is disposed when its load ends",
        ),
        pytest.param(
            "await scan(); hosts = [b]; await scan(); loads[0].ok(); await settle(); await settle();"
            "loads[1].ok(); await settle();",
            ["mount a", "destroy a", "mount b"], ["b"],
            id="the host that replaced it is mounted",
        ),
        pytest.param(
            "await scan(); await bridge.apply({ op: 'bridge.update', id: 'w', props: 1 });"
            "loads[0].ok(); await settle();",
            ["mount a", "update a 1"], ["a"],
            id="an update waits for the load and its caller does not",
        ),
    ],
)
def test_while_the_library_loads(scenario, log, mounted, package):
    assert _run(scenario, package) == [log, mounted]


@pytest.mark.parametrize(
    ("package", "cleanup"), [("slow", []), ("ready", ["destroy a"])]
)
def test_a_failed_load_is_reported_and_the_next_scan_retries(package, cleanup):
    scenario = (
        "await scan(); loads[0].fail('offline'); await settle();"
        "await scan(); loads[1].ok(); await settle();"
    )
    assert _run(scenario, package) == [
        ["mount a", *cleanup, "reported offline", "mount a"], ["a"]
    ]


def test_a_remount_that_fails_leaves_no_dead_instance():
    scenario = (
        "await scan(); loads[0].ok(); await settle();"
        "bridge.apply({ op: 'bridge.mount', id: 'w', package: pkg }); await settle();"
        "loads[1].fail('offline'); await settle();"
    )
    assert _run(scenario, "slow") == [
        ["mount a", "destroy a", "mount a", "reported offline"], []
    ]


def test_a_host_replaced_after_the_load_is_mounted():
    scenario = (
        "await scan(); loads[0].ok(); await settle();"
        "hosts = [b]; await scan(); loads[1].ok(); await settle(); await scan();"
    )
    assert _run(scenario, "slow") == [["mount a", "destroy a", "mount b"], ["b"]]


_CHANNEL = """
const text = {};
document.readyState = "complete";
const body = { getAttribute: () => null, hasAttribute: () => false };
globalThis.Document = class { get body() { return body; } };
globalThis.HTMLFormElement = class {};
document.addEventListener = document.dispatchEvent = () => {};
globalThis.window = globalThis;
window.addEventListener = () => {};
document.querySelector = (sel) => sel.startsWith("#")
  ? { set textContent(v) { text[sel] = v; } } : host(sel, pkg);
globalThis.CustomEvent = class {};
hosts = [];
load(process.argv[2] + "/ux-channel.js");
const results = {};
globalThis.fetch = async (url, { body }) => ({
  status: 200, headers: { get: (h) => (h === "content-type" ? "application/json" : null) },
  json: async () => ({ v: "1", ok: true, ops: results[JSON.parse(body).action] }),
});
const set = (id) => ({ op: "set_text", target: "#" + id, text: "done" });
"""


@pytest.mark.parametrize("package", ["slow", "ready"])
def test_libraries_that_never_load_do_not_stop_the_page(package):
    """The client runs three actions at once; five of them mount a dead library."""
    scenario = _CHANNEL + (
        "for (let i = 0; i < 5; i++) {"
        "  results['m' + i] = [{ op: 'bridge.mount', id: 'w' + i, package: pkg }, set('m' + i)];"
        "  uxChannel.runAction('m' + i, {});"
        "}"
        "results.other = [set('other')]; uxChannel.runAction('other', {});"
        "for (let i = 0; i < 20; i++) await settle();"
        "log.length = 0; log.push(loads.length, Object.keys(text).sort().join());"
    )
    assert _run(scenario, package) == [[5, "#m0,#m1,#m2,#m3,#m4,#other"], []]


def test_a_mount_that_fails_after_its_result_is_reported():
    scenario = _CHANNEL + (
        "results.m = [{ op: 'bridge.mount', id: 'w', package: pkg }];"
        "uxChannel.runAction('m', {}); for (let i = 0; i < 9; i++) await settle();"
        "loads[0].fail('offline'); await settle(); log.length = 0;"
        "log.push(...uxChannel.lastErrors().map((e) => e.message));"
    )
    assert _run(scenario, "slow") == [["Op failed: bridge.mount \u2014 offline"], []]


def test_an_update_that_remounts_does_not_make_its_caller_wait():
    scenario = (
        "bridge.register('bare', { mount() { return pending().then(() => null); } });"
        "bridge.apply({ op: 'bridge.mount', id: 'w', package: 'bare' }); await settle();"
        "loads[0].ok(); await settle();"
        "let went = false;"
        "bridge.apply({ op: 'bridge.update', id: 'w', props: 1 }).then(() => { went = true; });"
        "await settle(); log.push(loads.length, went);"
    )
    assert _run(scenario, "bare") == [[2, True], []]


def test_a_shipped_widget_requests_its_library_again_after_a_failure():
    scenario = (
        "load(process.argv[2] + '/adapters/widgets.js'); await settle();"
        "scripts[0].onerror('offline'); await settle(); await scan();"
        "log.push(`requests ${scripts.length}`);"
    )
    assert _run(scenario, "leaflet") == [["reported offline", "requests 2"], []]


@pytest.mark.parametrize("package", _WIDGETS_JS_PACKAGES)
def test_a_shipped_widget_takes_only_the_file_it_was_written_for(package):
    scenario = (
        "const add = document.head.appendChild; const files = [];"
        "document.head.appendChild = (el) => { files.push(el); add(el); };"
        "load(process.argv[2] + '/adapters/widgets.js'); await settle(); log.length = 0;"
        "log.push(...files.map((f) => [f.src || f.href, f.integrity, f.crossOrigin]));"
    )
    files, _ = _run(scenario, package)
    assert files
    for url, integrity, cross_origin in files:
        assert re.search(r"[@/]\d+\.\d+\.\d+/.+\.(js|css)$", url), url
        assert re.fullmatch(r"sha256-[\w+/]{43}=|sha512-[\w+/]{86}==", integrity), url
        assert cross_origin == "anonymous"  # without it the browser cannot check the hash


@pytest.mark.parametrize("package", ["leaflet", "tom-select"])
def test_an_update_without_props_changes_nothing(package):
    """The library is a stand-in that logs each call on the widget."""
    scenario = (
        "const calls = []; const widget = new Proxy({}, {"
        "  get: (_, name) => (name === 'then' ? undefined : () => { calls.push(name); return widget; }),"
        "});"
        "globalThis.L = { map: () => widget, tileLayer: () => widget };"
        "globalThis.TomSelect = function () { return widget; };"
        "load(process.argv[2] + '/adapters/widgets.js');"
        "bridge.apply({ op: 'bridge.mount', id: 'w', package: pkg }); await settle();"
        "calls.length = 0; await bridge.apply({ op: 'bridge.update', id: 'w', props: null });"
        "await bridge.apply({ op: 'bridge.update', id: 'w', props: { center: [1, 2], value: 'b' } });"
        "log.length = 0; log.push(...calls.filter((name) => /^set|^clear/.test(name)));"
    )
    assert _run(scenario, package) == [[{"leaflet": "setView", "tom-select": "setValue"}[package]], ["a"]]


_LATE = "const late = (n) => bridge.register('late', { mount(el) { log.push(`mount ${el.name} ${n}`); return handle(el.name); } });"


@pytest.mark.parametrize(
    ("scenario", "log"),
    [
        pytest.param(
            "await scan(); late(1); await settle();",
            ["[ux-bridge] no adapter for package: late", "mount a 1"],
            id="a host waits for an adapter that comes after the scan",
        ),
        pytest.param("late(1); late(2); await settle();", ["mount a 2"], id="the last one of a script counts"),
        pytest.param(
            "late(1); await settle(); late(2); await settle();", ["mount a 1"], id="a mounted host stays"
        ),
        pytest.param(
            "bridge.register('other', { mount() {} }); await settle();", [], id="only the hosts of its package"
        ),
    ],
)
def test_register_mounts_the_hosts_that_wait_for_it(scenario, log):
    assert _run(_LATE + scenario, "late")[0] == log


# A host that a mount op names: only the op says its package.
_OPS = """
const id = { "data-channel-bridge-id": "w" }, props = "data-channel-bridge-props";
const bare = host("bare", null, { ...id });
const full = host("full", null, { ...id, "data-channel-bridge-package": "late", [props]: '{"a":1,"b":1}' });
const other = host("other", null, { ...id, "data-channel-bridge-package": "other", [props]: '{"n":1}' });
const op = (name, more) => bridge.apply({ op: "bridge." + name, id: "w", ...more });
const mount = (values, more) => op("mount", { package: "late", props: values, ...more });
const late = async (name = "late") => {
  bridge.register(name, { mount(el, p) { log.push(`mount ${el.name} ${JSON.stringify(p)}`); return handle(el.name); } });
  await settle();
};
"""


@pytest.mark.parametrize(
    ("scenario", "log"),
    [
        pytest.param(
            "hosts = [full]; await scan(); await op('update', { props: { b: 2 } });",
            ['mount full {"a":1,"b":2}'],
            id="an update is merged into the props of the host",
        ),
        pytest.param(
            "hosts = [full]; await op('update', { props: { b: 2 }, replace: true });",
            ['mount full {"b":2}'],
            id="an update that replaces them",
        ),
        pytest.param("hosts = [full]; await mount({ c: 3 });", ['mount full {"c":3}'], id="a mount op"),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); await op('update', { props: { d: 4 } });",
            ['mount bare {"c":3,"d":4}'],
            id="a mount op and an update for a host without a package",
        ),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); await op('update', { props: { d: 4 } });"
            "hosts = [host('painted', null, { ...id })];",
            ['mount painted {"c":3,"d":4}'],
            id="a paint without props keeps those of the ops",
        ),
        pytest.param(
            "hosts = [full]; await mount({ c: 3 }); full.setAttribute(props, '{\"n\":1}');",
            ['mount full {"n":1}'],
            id="the props of a later paint count",
        ),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); await op('destroy');", [], id="a destroyed one does not come back"
        ),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); await late('other'); await mount({ d: 4 }, { package: 'other' });",
            ['mount bare {"d":4}'],
            id="a mount of another package takes its place",
        ),
        pytest.param("hosts = [bare]; await mount({ c: 3 }); hosts = [];", [], id="a host that is gone"),
        pytest.param(
            "hosts = [other]; await mount({ c: 3 }); await late('other');",
            ['mount other {"n":1}', "destroy other", 'mount other {"c":3}'],
            id="a host that names another package keeps its props for that one",
        ),
        pytest.param(
            "hosts = [other]; await late('other'); await mount({ c: 3 }); await op('update', { props: { n: 2 } });",
            ['mount other {"n":1}', "destroy other", 'mount other {"c":3,"n":2}'],
            id="an update goes to the widget that was asked for last",
        ),
        pytest.param(
            "let emit, over; globalThis.uxChannel = { sendEvent(i, e, asked) { over = asked.over; return true; } };"
            "bridge.register('other', { mount(el, p, e) { emit = e; return handle('other'); } });"
            "hosts = [other]; await settle(); await mount({ c: 3 }); emit('change'); over(true);",
            ["update other [object Object]", "destroy other", 'mount other {"c":3}'],
            id="a refused event takes back only the mounted widget",
        ),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); hosts = [other]; await late('other'); await op('update', { props: { n: 2 } });",
            ['mount other {"n":1}', "update other [object Object]"],
            id="a paint that names another package takes the place of the op",
        ),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); hosts = [other]; await late(); await late('other');",
            ['mount other {"n":1}'],
            id="and so before either adapter is there",
        ),
        pytest.param(
            "hosts = [bare]; await mount({ c: 3 }); hosts = []; await scan(); hosts = [bare];",
            [],
            id="a host that was gone no longer waits",
        ),
        pytest.param(
            "hosts = [full]; await mount({ c: 3 }); late(); bridge.scan(document);",
            ['mount full {"c":3}'],
            id="an adapter that scans itself mounts it once",
        ),
    ],
)
def test_a_waiting_host_starts_with_the_newest_props(scenario, log):
    seen = _run(_OPS + scenario + "await late(); await scan();", "late")[0]
    assert [line for line in seen if not line.startswith("[ux-bridge] no adapter")] == log


def test_an_adapter_that_fails_for_one_host_mounts_the_others():
    scenario = (
        "hosts = ['1', '2', '3'].map((n) => host(n, null, { 'data-channel-bridge-id': n, 'data-channel-bridge-package': 'late' }));"
        "bridge.register('late', { mount(el) { if (el.name === '1') throw new Error('bad host'); return handle(el.name); } });"
        "await settle();"
    )
    assert _run(scenario, "late") == [["reported bad host"], ["2", "3"]]
