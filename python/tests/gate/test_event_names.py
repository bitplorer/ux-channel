"""Every client event that the docs and examples name is one the client sends (#313)."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[3]
STATIC = ROOT / "python" / "src" / "ux_channel" / "static"
EMITTED = re.compile(r"""(?:emitChannel|new CustomEvent)\(["']([^"']+)["']""")
LISTENED = re.compile(r"""(?:uxChannel\.on|document\.addEventListener)\(\s*["'](\w+:\w+)["']""")
IN_PROSE = re.compile(r"\b(?:uid|channel):[A-Za-z]+\b(?!:)")  # channel:sig: is a storage key


def _text(path):
    return path.read_text(encoding="utf-8")


def test_the_docs_name_only_events_that_the_client_sends():
    sent = {name for js in STATIC.rglob("*.js") for name in EMITTED.findall(_text(js))}
    assert "channel:error" in sent
    docs = [p for top in ("docs", "python/docs", "python/examples") for p in (ROOT / top).rglob("*.md")]
    code = [p for p in (ROOT / "python" / "examples").rglob("*") if p.suffix in (".py", ".js", ".html")]
    named = {(p.name, name) for p in [*docs, *ROOT.glob("*.md")] if p.name != "CHANGELOG.md" for name in IN_PROSE.findall(_text(p))}
    named |= {(p.name, name) for p in [*docs, *code] for name in LISTENED.findall(_text(p))}
    assert sorted(pair for pair in named if pair[1] not in sent) == []
    assert ("CLIENT_ERRORS.md", "channel:error") in named
