"""The soak harness runs in-process and every answer is right. How fast is for a soak run by hand."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parents[2] / "scripts/soak/harness.py"


def test_inline_pass(tmp_path):
    options = "--mode inline --pairs 5 --actions 20 --peers-ws 1 --no-time-limits --report soak-report.json"
    r = subprocess.run(
        [sys.executable, str(HARNESS), *options.split()],
        cwd=tmp_path,  # the report goes there
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert r.returncode == 0 and "PASS" in r.stdout, r.stdout + r.stderr
    assert (tmp_path / "soak-report.json").exists()
