"""Generated bridge adapters, executed in node next to the shipped scripts (#70, #71)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from ux_channel.bridge.bridge_preset_gen import (
    create_bridge_preset,
    list_known_presets,
    resolve_preset_spec,
)
from ux_channel.bridge.bridge_scaffold import (
    _WIDGETS_JS_PACKAGES,
    create_bridge_package,
    render_adapter_js,
)
from ux_channel.devtools.errors import DxValidationError
from ux_channel.scaffold import ScaffoldOptions, create_app

_STATIC = Path(str(files("ux_channel"))) / "static"
_WIDGETS_JS = _STATIC / "adapters" / "widgets.js"

# Loads the channel scripts, then the generated adapters, then runs one of each op.
_HARNESS = """
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import vm from "node:vm";

const { scripts, adapters, mount } = JSON.parse(process.argv[2]);
const el = () => ({ style: {}, dataset: {}, children: [], appendChild(c) { this.children.push(c); } });
globalThis.document = {
  createElement: el, head: el(),
  getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
};
globalThis.calls = [];
const registered = [];
const load = (path) => vm.runInThisContext(readFileSync(path, "utf8"), path);
load(scripts[0]);
const bridge = globalThis.uxBridge;
const register = bridge.register;
bridge.register = (name, adapter) => { registered.push(name); register(name, adapter); };
scripts.slice(1).forEach(load);
for (const path of adapters) await import(pathToFileURL(path));
for (const name of mount) {
  const op = { id: name, package: name, _el: el() };
  await bridge.apply({ ...op, op: "bridge.mount", props: { a: 1 } });
  await bridge.apply({ ...op, op: "bridge.update", props: { a: 2 } });
  await bridge.apply({ ...op, op: "bridge.call", method: "ping", args: [3] });
  await bridge.apply({ ...op, op: "bridge.destroy" });
}
process.stdout.write(JSON.stringify({ registered, calls: globalThis.calls }));
"""

_LIB = """class Lib {
  constructor(root, props) { calls.push(["new", root.className, props]); }
  update(props) { calls.push(["update", props]); }
  ping(n) { calls.push(["ping", n]); }
  destroy() { calls.push(["destroy"]); }
}
"""
_ONE_OF_EACH = [["new", "ux-bridge-root", {"a": 1}], ["update", {"a": 2}], ["ping", 3], ["destroy"]]


def _install(root: Path, npm: str) -> None:
    """A fake npm package. chart.js has a default export only at ``chart.js/auto``, as upstream."""
    pkg = root / "node_modules" / npm
    pkg.mkdir(parents=True)
    exports = {".": "./index.js", "./auto": "./auto.js"}
    (pkg / "package.json").write_text(json.dumps({"name": npm, "type": "module", "exports": exports}))
    (pkg / "auto.js").write_text(_LIB + "export default Lib;")
    index = "export { Lib as Chart };" if npm == "chart.js" else "export default Lib;"
    (pkg / "index.js").write_text(_LIB + index)


def _run(root: Path, mount: list[str]) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    harness = root / "harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")
    spec = {
        "scripts": [
            str(_STATIC / "ux-bridge.js"),
            str(_STATIC / "adapters" / "builtins.js"),
            str(_WIDGETS_JS),
        ],
        "adapters": sorted(str(p) for p in root.glob("*/ux-bridge-*.js")),
        "mount": mount,
    }
    proc = subprocess.run(
        [node, str(harness), json.dumps(spec)],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_generated_adapter_drives_its_npm_library(tmp_path):
    _install(tmp_path, "my-lib")
    create_bridge_preset(tmp_path, "my-lib", npm="my-lib", methods=("update", "destroy", "ping"))
    assert _run(tmp_path, ["my-lib"])["calls"] == _ONE_OF_EACH


def test_every_catalog_preset_has_one_adapter_that_mounts(tmp_path):
    presets = list_known_presets()
    for row in presets:
        if row["npm"]:
            _install(tmp_path, row["npm"])
        create_bridge_preset(tmp_path, row["key"])
    # The npm name of a widget whose catalog key differs must not shadow it either.
    create_bridge_preset(tmp_path, "lottie-web", npm="lottie-web")

    out = _run(tmp_path, ["chart.js"])

    names = out["registered"]
    assert sorted(names) == sorted(set(names)), "a generated adapter replaced a shipped one"
    assert {row["package"] for row in presets} <= set(names)
    assert out["calls"] == _ONE_OF_EACH


def test_widget_package_list_matches_widgets_js():
    keys = re.findall(r'^  reg\("([^"]+)"', _WIDGETS_JS.read_text(encoding="utf-8"), re.M)
    assert sorted(keys) == sorted(_WIDGETS_JS_PACKAGES)


def test_create_app_widget_preset_ships_no_adapter_and_names_widgets_js(tmp_path):
    root = create_app(ScaffoldOptions("app", dest=tmp_path / "app", bridges=["leaflet"]))
    assert not list(root.rglob("ux-bridge-*.js"))
    readme = (root / "bridges" / "leaflet" / "README.md").read_text(encoding="utf-8")
    assert "adapters/widgets.js" in readme
    assert "ux-bridge-leaflet.js" not in readme


_EVIL = ('x"; alert(1); "', "x */ alert(1) /*", "x\\", "x\nalert(1)", 'x"""\nimport os\n"""', "x</script>")


@pytest.mark.parametrize("evil", _EVIL)
@pytest.mark.parametrize("field", ["package", "methods", "npm_import", "global_name", "npm_dep"])
def test_names_cannot_inject_code(tmp_path, field, evil):
    args = {"package": "my-lib", "methods": ("update",)}
    args[field] = (evil,) if field == "methods" else evil
    with pytest.raises(DxValidationError) as exc:
        create_bridge_package(tmp_path / "out", force=True, **args)
    assert exc.value.code == "bridge.unsafe_name"
    assert not (tmp_path / "out").exists()
    if field != "npm_dep":  # the two below do not take an npm_dep
        with pytest.raises(DxValidationError):
            render_adapter_js(**args)
        name = args.pop("package")
        with pytest.raises(DxValidationError):
            resolve_preset_spec(name, npm="my-lib", **args)