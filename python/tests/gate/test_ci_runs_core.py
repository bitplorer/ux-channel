"""CI must run python/tests/core, not only the gate suite, and the tests that need ux-dom.

Before this guard, verify.sh ran pytest on tests/gate only, so tests/core
(drift, compile and wire tests) could go red on main without CI noticing.
The ux-dom tests were skipped in CI, and two of them were red on main.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _pytest_lines() -> list[str]:
    text = (ROOT / "verify.sh").read_text(encoding="utf-8")
    return [ln for ln in text.splitlines() if "-m pytest" in ln]


def test_verify_sh_runs_gate_and_core() -> None:
    lines = _pytest_lines()
    assert any("python/tests/gate" in ln for ln in lines), lines
    assert any("python/tests/core" in ln for ln in lines), lines


def test_verify_sh_dep_probe_covers_core_test_deps() -> None:
    text = (ROOT / "verify.sh").read_text(encoding="utf-8")
    probe = re.search(r'python3 -c "import ([^"]+)"', text)
    assert probe, "verify.sh lost its dependency probe"
    mods = {m.strip() for m in probe.group(1).split(",")}
    assert {"hypothesis", "pytest_asyncio"} <= mods, mods


def test_core_test_deps_declared() -> None:
    req = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    for dep in ("hypothesis", "pytest-asyncio"):
        assert re.search(rf"^{dep}>=", req, re.M), dep


def test_ci_runs_the_ux_dom_tests_with_ux_dom() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    _, installed, after = ci.partition("ux-dom @ git+https://github.com/bitplorer/ux-dom.git@")
    assert installed and re.match(r"[0-9a-f]{40}\b", after), "ux-dom at a full commit id"
    # Without it these files skip, so the import must fail the step first.
    step = after.split("\n  keep-value-browser:")[0]
    assert re.search(
        r'python3 -c "import ux_dom"\n +python3 -m pytest [^\n]*'
        r"tests/devtools/test_example_apps\.py tests/ux_dom_glue\b",
        step,
    ), step
