"""Every uvicorn start we hand out gives each request a fresh context."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ux_channel.devtools.cli import _SCAFFOLD
from ux_channel.scaffold import ScaffoldOptions, create_app

ROOT = Path(__file__).resolve().parents[3]
# A command (not a name in running text), or a call. templates_src.py keeps whole files on one line.
_START = re.compile(
    r"^\s*(?:\$ |exec |[A-Z_]+=\S+ )*uvicorn [\w.]+:\w+.*"
    r"|uvicorn [\w.]+:\w+ --.*|-m uvicorn .*|uvicorn\.(?:run|Config)\(.*"
)


def _starts(text: str) -> list[str]:
    return [m.group() for line in re.split(r"\n|\\n", text) if (m := _START.search(line))]


def _forgets(start: str) -> bool:
    return not re.search(r"--reset-contextvars|reset_contextvars=True", start)


def test_source_and_docs():
    files = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md"), *(ROOT / "python" / "docs").rglob("*.md")]
    files += [p for p in (ROOT / "python" / "src").rglob("*") if p.suffix in (".py", ".txt", ".md")]
    starts = [(p.relative_to(ROOT).as_posix(), s) for p in files for s in _starts(p.read_text(encoding="utf-8"))]
    assert len(starts) >= 20, starts
    assert [s for s in starts if _forgets(s[1])] == []


@pytest.mark.parametrize("template", ["minimal", "live", "webrtc", "full", "media"])
def test_generated_app(template, tmp_path):
    root = create_app(ScaffoldOptions(app_name="demo", dest=tmp_path / "demo", template=template))
    starts = [s for p in root.rglob("*") if p.is_file() for s in _starts(p.read_text(encoding="utf-8"))]
    assert starts
    assert [s for s in starts if _forgets(s)] == []
    # The option exists since uvicorn 0.45.
    assert "uvicorn[standard]>=0.45" in (root / "requirements.txt").read_text(encoding="utf-8")


def test_single_file_app():
    starts = _starts(_SCAFFOLD)
    assert starts and not any(map(_forgets, starts))
