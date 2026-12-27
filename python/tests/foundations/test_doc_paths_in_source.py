"""Every doc file that the sources name is there to read (#297)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SOURCES = REPO / "python" / "src"
# "python -m ux_channel new" writes this one into the new project.
SCAFFOLDED = {"docs/ARCHITECTURE.md"}


def test_every_doc_that_the_sources_name_exists():
    named = [
        (path, name)
        for path in SOURCES.rglob("*")
        if path.suffix in {".py", ".js", ".md", ".pyi"}
        for name in re.findall(r"(?<![\w@./-])[\w@./-]+\.md\b", path.read_text(encoding="utf-8"))
    ]
    assert len(named) > 50
    assert [
        f"{path.relative_to(REPO).as_posix()}: {name}"
        for path, name in named
        # From the root of the repository, or beside the file that names it.
        if name not in SCAFFOLDED and not (REPO / name).is_file() and not (path.parent / name).is_file()
    ] == []
