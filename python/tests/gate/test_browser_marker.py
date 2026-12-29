"""CI picks the browser tests by their marker, and none of them can be missed."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

GATE = Path(__file__).resolve().parent
TESTS = GATE.parent
STARTS = re.compile(r"google-chrome|msedge|CHROME_PATH|\brun_cases\b|\b_dump_dom\b")

WAYS = {
    "a browser": "def test_it():\n    shutil.which('google-chrome')\n",
    "a list of browsers": "def test_it():\n    for b in ('/usr/bin/google-chrome', 'x'):\n        pass\n",
    "a constant": "NAMES = ['google-chrome']\ndef test_it():\n    NAMES\n",
    "a node script": "def test_it():\n    [HERE / 'cases.mjs']\n",
    "a helper": "def find():\n    return lambda: 'google-chrome'\ndef test_it():\n    find()\n",
    "a cached helper": "@functools.cache\ndef find():\n    return 'google-chrome'\ndef test_it():\n    find()\n",
    "a decorated helper": "@contextlib.contextmanager\ndef find():\n    yield 'google-chrome'\ndef test_it():\n    find()\n",
    "a fixture": "@pytest.fixture(scope='module')\ndef seen():\n    return run_cases('x')\ndef test_it(seen):\n    pass\n",
    "a module": "def test_it():\n    dialog.run_cases('x')\n",
    "a class": "class TestIt:\n    def test_it(self):\n        run_cases('x')\n",
}
HEAD = "import contextlib\nimport functools\nimport shutil\nimport pytest\nimport gate.test_dialog as dialog\nfrom gate.test_dialog import run_cases\n"


def _pytest(path: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(path), "-q", "-p", "no:cacheprovider"],
        cwd=path.parent, capture_output=True, text=True, encoding="utf-8", check=False,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(TESTS), str(TESTS.parent / "src")]), **env},
    )


def _folders(tmp_path: Path) -> tuple[Path, Path]:
    """One with the conftest of the gate, and one beside it."""
    inside, outside = tmp_path / "inside", tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    shutil.copy(GATE / "conftest.py", inside)
    return inside, outside


def test_a_browser_test_without_the_marker_stops_the_run(tmp_path):
    inside, outside = _folders(tmp_path)
    (outside / "test_node.py").write_text(HEAD + WAYS["a node script"], encoding="utf-8")
    for i, body in enumerate(WAYS.values()):
        (inside / f"test_way_{i}.py").write_text(HEAD + body, encoding="utf-8")
    (inside / "test_marked.py").write_text(HEAD + "@pytest.mark.browser\n" + WAYS["a browser"], encoding="utf-8")
    (inside / "test_other.py").write_text(HEAD + "def test_it():\n    pass\n", encoding="utf-8")
    ran = _pytest(tmp_path)
    assert ran.returncode == pytest.ExitCode.USAGE_ERROR
    assert "needs @pytest.mark.browser" in ran.stderr
    assert sorted(re.findall(r"test_\w+\.py", ran.stderr)) == [f"test_way_{i}.py" for i in range(len(WAYS))]


def test_a_browser_test_that_skips_fails_where_a_browser_is_required(tmp_path):
    path = _folders(tmp_path)[0] / "test_it.py"
    path.write_text("import pytest\n@pytest.mark.browser\ndef test_it():\n    pytest.skip('no browser')\n", encoding="utf-8")
    assert "1 skipped" in _pytest(path, UX_KEEP_VALUE_REQUIRE_BROWSER="0").stdout
    ran = _pytest(path, UX_KEEP_VALUE_REQUIRE_BROWSER="1")
    assert ran.returncode == pytest.ExitCode.TESTS_FAILED and "must not skip" in ran.stdout


def test_the_marked_files_are_those_that_name_a_browser():
    text = {p.relative_to(TESTS).as_posix(): p.read_text(encoding="utf-8") for p in TESTS.rglob("test_*.py")}
    del text["gate/test_browser_marker.py"]
    marked = {name for name, code in text.items() if "pytest.mark.browser" in code}
    assert marked == {name for name, code in text.items() if STARTS.search(code)}
    assert marked and all(name.startswith("gate/") for name in marked)  # the CI job looks there


def test_ci_runs_them_by_the_marker():
    ci = (TESTS.parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest tests/gate -m browser" in ci
    assert 'UX_KEEP_VALUE_REQUIRE_BROWSER: "1"' in ci
