"""ux-bridge.js in node: what happens to an island while its library still loads (#169)."""

from __future__ import annotations

import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

_STATIC = Path(str(files("ux_channel"))) / "static"

# ``hosts`` is the page. Each mount logs, then waits until the scenario ends its load.
_PAGE = """
const { readFileSync } = require("node:fs");
const vm = require("node:vm");
const load = (path) => vm.runInThisContext(readFileSync(path, "utf8"), path);
let hosts = [];
const host = (name, pkg) => ({
  name, style: {}, appendChild() {},
  get isConnected() { return hosts.includes(this); },
  getAttribute(a) { return { "data-channel-bridge-id": "w", "data-channel-bridge-package": pkg }[a]; },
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

def test_a_shipped_widget_requests_its_library_again_after_a_failure():
    scenario = (
        "load(process.argv[2] + '/adapters/widgets.js'); await settle();"
        "scripts[0].onerror('offline'); await settle(); await scan();"
        "log.push(`requests ${scripts.length}`);"
    )
    assert _run(scenario, "leaflet") == [["reported offline", "requests 2"], []]