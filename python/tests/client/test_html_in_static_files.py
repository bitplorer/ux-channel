"""Every place where our own scripts turn a string into HTML or code, and why it may.

A new one fails here. Use ``textContent`` or ``createElement``; if it has to be HTML, add the line with its reason.
"""

from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path

import pytest

STATIC = Path(str(files("ux_channel"))) / "static"
SINK = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\s*\(|new Function\b"
                  r"|setHTMLUnsafe|parseHTMLUnsafe|createContextualFragment")
EMPTIES = re.compile(r'\b\w+\.innerHTML = "";')

GUARDED = "guardedHtml checked it"
READ = "only reads"
MODE = "the name of a swap mode"
CHANNEL = [
    ("tpl.innerHTML = String(html).trim();", GUARDED),
    ("target.innerHTML = guardedHtml(html, target);", GUARDED),
    ('mode = mode || "outerHTML";', MODE),
    ('if (mode === "innerHTML") {', MODE),
    ("target.innerHTML = guardedHtml(html, target);", GUARDED),
    ('if (mode === "outerHTML") { applyMorph(targetSel, html); return; }', MODE),
    ("target.insertAdjacentHTML(mode, guardedHtml(html, into));", GUARDED),
    ('var cleaned = nativeRead(context ? global.Element : global.HTMLTemplateElement, "innerHTML", root);', READ),
    ("root.innerHTML = raw;", "the guard itself, in a document where nothing loads or runs"),
    ("if (el) optimisticStack.push({ target: target, html: el.outerHTML });", READ),
    ('ops.push({ op: "morph", target: target, html: fresh.outerHTML });', READ),
    ("var prev = el.outerHTML;", READ),
]
ALLOWED = {
    "ux-channel.js": CHANNEL,
    "ux-channel.min.js": CHANNEL,
    "ux-inspector.js": [("dock.innerHTML =", "fixed markup without a value")],
    "ux-peer-dom-drivers.js": [
        ("if (!el._uxcRealHtml) el._uxcRealHtml = el.innerHTML;", READ),
        ("el.innerHTML = html;", "HTML that the page's own script passes"),
        ("if (el && op.html != null) el.innerHTML = op.html;", "HTML that the page's own script passes"),
    ],
    "adapters/widgets.js": [
        ("return box.innerHTML;", "reads text back as escaped HTML"),
        ("li.innerHTML = markup(it.html ? it : it.label || it.id);", "markup escapes all but {html: ...}"),
        ("slide.innerHTML = markup(s);", "markup escapes all but {html: ...}"),
    ],
}


@pytest.mark.parametrize("name", sorted(p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*.js")))
def test_every_html_sink_has_a_reason(name):
    lines = (line.strip() for line in (STATIC / name).read_text(encoding="utf-8").splitlines())
    found = [line for line in lines if not line.startswith(("//", "*", "/*")) and SINK.search(EMPTIES.sub("", line))]
    assert found == [line for line, _reason in ALLOWED.get(name, [])]
