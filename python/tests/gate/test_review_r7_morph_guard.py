"""Q85: the raw payload corpus goes through morph, and the client guard holds.

``applyMorph`` calls ``guardedHtml`` before insertion. Swap is a different
call. Both ``ux-channel.js`` and ``ux-channel.min.js`` must show 0 hits
and 0 dangerous attributes. The client script is the only filter: the
HTML is the raw corpus, not a server-stripped patch.
"""

from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from gate.test_strict_html_payloads import PAYLOADS
from ux_channel.render.morph_policy import apply_morph_policy

pytestmark = pytest.mark.browser

_STATIC = (
    Path(__file__).resolve().parents[2] / "src" / "ux_channel" / "static"
)

_PAGE = """<!doctype html>
<html><body>
<div id="stage"></div>
<pre id="score">PENDING</pre>
<script src="{js}"></script>
<script>
const cases = {cases};
window.__hits = [];
window.PWN = function (n) {{ window.__hits.push(n); }};
function liveName(name) {{
  const token = String(name || "").replace(/^\\s+|\\s+$/g, "").toLowerCase();
  if (token === "srcdoc") return true;
  return token.length > 2 && token.indexOf("on") === 0;
}}
function scan(node, item, attrs) {{
  if (!node) return;
  const all = [node].concat(Array.from(node.querySelectorAll("*")));
  all.forEach(function (el) {{
    if (!el.attributes) return;
    for (let i = 0; i < el.attributes.length; i++) {{
      const a = el.attributes[i];
      const value = String(a.value || "");
      if (liveName(a.name) || /javascript:|vbscript:|data:\\s*text\\/html/i.test(value)) {{
        attrs.push(item.n + ":" + a.name);
      }}
    }}
  }});
}}
(async function () {{
  const attrs = [];
  let n = 0;
  for (const html of cases) {{
    const id = "slot" + (n++);
    const host = document.createElement("div");
    host.id = id;
    document.getElementById("stage").appendChild(host);
    await window.uxChannel.applyResult({{
      ok: true,
      ops: [{{ op: "morph", target: "#" + id, html: html }}]
    }});
    scan(document.getElementById("stage"), {{ n: n }}, attrs);
  }}
  document.getElementById("score").textContent = JSON.stringify({{
    hits: window.__hits,
    attrs: attrs
  }});
}})().catch(function (err) {{
  document.getElementById("score").textContent = JSON.stringify({{
    error: String(err && err.stack || err)
  }});
}});
</script>
</body></html>
"""


def _chrome_bin() -> str:
    for candidate in (
        "/opt/google/chrome/chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
    ):
        if Path(candidate).is_file():
            return candidate
    found = shutil.which("google-chrome") or shutil.which("chrome") or shutil.which("msedge")
    if found:
        return found
    if os.environ.get("UX_CHANNEL_REQUIRE_CHROME") == "1":
        pytest.fail("chrome is not installed")
    pytest.skip("chrome is not installed")
    return ""


def _score(template: str, script: str, cases: object) -> dict:
    """What the page wrote into #score."""
    binary = _chrome_bin()
    js = (_STATIC / script).resolve().as_uri()
    encoded = json.dumps(cases).replace("<", "\\u003c")
    page = template.format(js=js, cases=encoded)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "morph.html"
        path.write_text(page, encoding="utf-8")
        proc = subprocess.run(
            [
                binary,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                f"--user-data-dir={Path(tmp) / 'profile'}",
                "--virtual-time-budget=8000",
                "--dump-dom",
                path.as_uri(),
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
    text = proc.stdout
    marker = '<pre id="score">'
    start = text.find(marker)
    assert start >= 0, text[-1500:]
    raw = text[start + len(marker) : text.find("</pre>", start)]
    assert raw and raw != "PENDING", raw or text[-1500:]
    score = json.loads(html.unescape(raw))
    assert "error" not in score, score
    return score


@pytest.mark.parametrize("script", ("ux-channel.js", "ux-channel.min.js"))
def test_raw_corpus_through_morph_has_no_hits(script: str) -> None:
    assert len(PAYLOADS) == 70
    score = _score(_PAGE, script, list(PAYLOADS))
    assert score["hits"] == [], score["hits"]
    assert score["attrs"] == [], score["attrs"][:20]


_SWAP_PAGE = """<!doctype html>
<html><body id="body">
<div id="html"></div><svg id="svg"></svg><table><tbody id="rows"></tbody></table><form id="form"></form>
<pre id="score">PENDING</pre>
<script src="{js}"></script>
<script>
window.__hits = [];
window.PWN = function (n) {{ window.__hits.push(n); }};
(async function () {{
  const out = [];
  for (const [id, html, mode = "innerHTML"] of {cases}) {{
    await window.uxChannel.applyResult({{
      ok: true, ops: [{{ op: "swap", target: "#" + id, swap: mode, html: html }}]
    }});
    await new Promise(function (r) {{ setTimeout(r, 30); }});
    const at = document.getElementById(id), next = at.nextElementSibling;
    const html_ = Object.getOwnPropertyDescriptor(Element.prototype, "innerHTML").get;
    out.push(mode === "innerHTML" ? html_.call(at) : next ? next.outerHTML : "");
  }}
  document.getElementById("score").textContent = JSON.stringify({{ hits: window.__hits, out: out }});
}})().catch(function (err) {{
  document.getElementById("score").textContent = JSON.stringify({{ error: String(err) }});
}});
</script>
</body></html>
"""

# Text, and attributes that are not URLs. Each arrives as it was sent.
_KEPT = [
    '<p>use onclick="x" here, or srcdoc, or javascript:x</p>',
    "<p>&lt;img src=x onerror=x&gt;</p>",
    '<p class="p-1 hover:bg-red" title="javascript: the good parts">x</p>',
    '<a href="/find?q=javascript:">x</a>',
    "<textarea>&lt;b onclick=x&gt;</textarea>",
    "<style>p { color: red }</style>",
    '<template><p title="on=1">srcdoc</p><template><a href="/x">x</a></template></template>',
]
# Elements where they arrive, and not in a div or a template: in an svg, in a tbody, with scripting on.
_READ = (
    "attributes", "content", "innerHTML", "localName", "nodeType",
    "parentElement", "querySelectorAll", "removeAttribute", "tagName",
)
_HIDDEN = [
    ["svg", "<style><img src=x onerror=window.PWN(1)></style>"],
    ["svg", "<title><img src=x onerror=window.PWN(2)></title>"],
    ["html", '<noscript><p title="</noscript><img src=x onerror=window.PWN(3)>"></noscript>'],
    ["html", """<noscript><p title='</noscript><img src="x"onerror=window.PWN(8)>'></noscript>"""],
    ["html", "<template><img src=x onerror=window.PWN(4)></template>"],
    ["svg", '<style><title><img src="x"onerror=window.PWN(9)></title></style>'],
    ["svg", '<style><![CDATA[ > <!-- ]]><img src="x"onerror=window.PWN(10)> --></style>'],
    ["html", '<template><template><a href="java\tscript:window.PWN(11)">x</a></template></template>'],
    ["html", """<table><noscript><tbody><p title='</noscript><img src="x"onerror=window.PWN(12)>'>"""],
    ["body", '<frameset><image src="x"onerror=window.PWN(13)><xmp>', "afterend"],
    # A field with the name of a property that the guard reads.
    *[["html", f'<form onclick=PWN(1) action="javascript:PWN(1)"><{tag}={name}></form>']
      for tag in ("input name", "input id", "img name") for name in _READ],
    *[["form", f"<input name={name}><img src=x onerror=window.PWN(14)>"]
      for name in _READ],
    ["html", "<col><img src=x onerror=window.PWN(5)>"],
    ["rows", "<tr onclick=window.PWN(6)><td onclick=window.PWN(7)>x</td></tr>"],
]


@pytest.mark.parametrize("script", ("ux-channel.js", "ux-channel.min.js"))
def test_the_guard_judges_markup_and_not_what_a_text_says(script: str) -> None:
    score = _score(_SWAP_PAGE, script, [["html", kept] for kept in _KEPT] + _HIDDEN)
    assert score["hits"] == []
    assert score["out"][: len(_KEPT)] == _KEPT
    assert not any("PWN" in out for out in score["out"][len(_KEPT) :]), score["out"]
    assert score["out"][-1] == "<tr><td>x</td></tr>"


_TABLE_PAGE = """<!doctype html>
<html><body>
<table id="t"><tbody id="b"><tr id="r1"><td>Ann</td><td id="c">1</td></tr></tbody></table>
<select id="s"><option id="o" value="a">A</option></select>
<pre id="score">PENDING</pre>
<script src="{js}"></script>
<script>
window.uxChannel.applyResult({{ ok: true, ops: {cases} }}).then(function () {{
  const table = document.getElementById("t"), select = document.getElementById("s");
  document.getElementById("score").textContent = JSON.stringify({{
    rows: Array.from(table.rows, function (row) {{
      return [row.id, row.parentNode.localName].concat(Array.from(row.cells, function (c) {{ return c.textContent; }}));
    }}),
    text: Array.from(table.querySelectorAll("tbody, tr")).some(function (e) {{
      return Array.from(e.childNodes).some(function (n) {{ return n.nodeType === 3 && n.data.trim(); }});
    }}),
    options: Array.from(select.options, function (o) {{ return o.text; }})
  }});
}}).catch(function (err) {{
  document.getElementById("score").textContent = JSON.stringify({{ error: String(err) }});
}});
</script>
</body></html>
"""


@pytest.mark.parametrize("policy", ("strict", "off"))
@pytest.mark.parametrize("script", ("ux-channel.js", "ux-channel.min.js"))
def test_a_table_is_updated_row_by_row_and_cell_by_cell(script: str, policy: str) -> None:
    """From the server filter to the table in the browser."""
    ops = [
        {"op": "morph", "target": "#r1", "html": '<tr id="r1"><td>Ann</td><td id="c">2</td></tr>'},
        {"op": "morph", "target": "#c", "html": '<td id="c">3</td>'},
        {"op": "swap", "target": "#r1", "swap": "afterend", "html": '<tr id="r2"><td>Bob</td></tr>'},
        {"op": "swap", "target": "#b", "swap": "beforeend", "html": '<tr id="r3"></tr>'},
        {"op": "swap", "target": "#r3", "swap": "innerHTML", "html": "<td>Cy</td><td>4</td>"},
        {"op": "morph", "target": "#o", "html": '<option id="o" value="a">New</option>'},
    ]
    score = _score(_TABLE_PAGE, script, apply_morph_policy(ops, policy=policy))
    assert score["rows"] == [["r1", "tbody", "Ann", "3"], ["r2", "tbody", "Bob"], ["r3", "tbody", "Cy", "4"]]
    assert score["text"] is False
    assert score["options"] == ["New"]
