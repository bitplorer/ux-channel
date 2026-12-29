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
                  r"|setHTMLUnsafe|parseHTMLUnsafe|createContextualFragment"
                  r"|srcdoc|parseFromString|bindPopup")
EMPTIES = re.compile(r'\b\w+\.innerHTML = "";')
STRING = re.compile(r"""'[^'\n]*'|"[^"\n]*\"""")

GUARDED = "guardedHtml checked it"
READ = "only reads"
MODE = "the name of a swap mode"
CHANNEL = [
    ("return global.uxBridge && global.uxBridge.html ? global.uxBridge.html(el) : el.outerHTML;", READ),
    ("tpl.innerHTML = String(html).trim();", GUARDED),
    ("target.innerHTML = guardedHtml(html, target);", GUARDED),
    ('mode = mode || "outerHTML";', MODE),
    ('if (mode === "innerHTML") {', MODE),
    ("root.innerHTML = guardedHtml(html, root);", GUARDED),
    ('if (mode === "outerHTML") { applyMorph(targetSel, html); return; }', MODE),
    ("target.insertAdjacentHTML(mode, guardedHtml(html, into));", GUARDED),
    ('if (token === "srcdoc") return true;', "the guard's list of refused attributes"),
    ('var cleaned = nativeRead(context ? global.Element : global.HTMLTemplateElement, "innerHTML", root);', READ),
    ('var doc = new DOMParser().parseFromString("<!doctype html>", "text/html");', "a constant"),
    ("root.innerHTML = raw;", "the guard itself, in a document where nothing loads or runs"),
    ('var page = new DOMParser().parseFromString(html, "text/html");', "a page of its own, where nothing runs"),
    ('ops.push({ op: "morph", target: target, html: fresh.outerHTML });', READ),
]
ALLOWED = {
    "ux-channel.js": CHANNEL,
    "ux-channel.min.js": CHANNEL,
    "ux-bridge.js": [("return copy.outerHTML;", READ)],
    "ux-inspector.js": [("dock.innerHTML = strings;", "fixed markup without a value")],
    "ux-peer-dom-drivers.js": [
        ("if (!el._uxcRealHtml) el._uxcRealHtml = el.innerHTML;", READ),
        ("el.innerHTML = html;", "HTML that the page's own script passes"),
        ("if (el && op.html != null) el.innerHTML = op.html;", "HTML of a result, without the client's check: #396"),
    ],
    "adapters/widgets.js": [
        ("return box.innerHTML;", "reads text back as escaped HTML"),
        ("if (m.popup) mk.bindPopup(markup(m.popup));", "markup escapes all but {html: ...}"),
        ("if (it.html) li.innerHTML = it.html;", "the app passes it as html"),
        ("slide.innerHTML = markup(s);", "markup escapes all but {html: ...}"),
    ],
}


def _joined(expression: str) -> str:
    return re.sub(r"\s*S(\s*\+\s*S)*", "strings", STRING.sub("S", expression))


@pytest.mark.parametrize("name", sorted(p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*.js")))
def test_every_html_sink_has_a_reason(name):
    text = (STATIC / name).read_text(encoding="utf-8")
    # A statement over several lines is one line here, and strings that are only joined are one word.
    text = re.sub(r"(innerHTML =)\n([^;]*;)", lambda m: f"{m[1]} {_joined(m[2])}", text)
    lines = (line.strip() for line in text.splitlines())
    found = [line for line in lines if not line.startswith(("//", "*", "/*")) and SINK.search(EMPTIES.sub("", line))]
    assert found == [line for line, _reason in ALLOWED.get(name, [])]
