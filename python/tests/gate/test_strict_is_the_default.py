"""Strict, the default, keeps ordinary markup and escaped text, and nothing gets round it (#306)."""

from __future__ import annotations

import asyncio
import html as stdlib_html
import itertools
import json
import random
from pathlib import Path

import pytest

from gate.test_strict_html_payloads import PAYLOADS, live_vectors
from ux_channel import Channel, ChannelConfig, Result
from ux_channel.protocol.types import Intent
from ux_channel.render import morph_policy
from ux_channel.render.morph_policy import apply_morph_policy, strip_dangerous_html, strip_off_html
from ux_channel.security.security import _URL_ATTRS, filter_outbound_ops
from ux_channel.transport.push import PushBus, stream_filter_args
from ux_channel.transport.stream import format_sse

BOTH = pytest.mark.parametrize("strip", [strip_dangerous_html, strip_off_html], ids=["strict", "off"])
# From the 265 patches that the kit of ux-compose sent in its tests: every element, and every
# attribute whose value has a colon, a brace or a "<".
KIT = json.loads((Path(__file__).with_name("kit_patches.json")).read_text(encoding="utf-8"))


def _tree(html):
    html_parser, _, builder, _ = morph_policy._import_html5lib()
    return morph_policy._parse_fragment(html, html_parser, builder, morph_policy._container(html))


def _same(left, right):
    return morph_policy._same_tree(_tree(left), _tree(right))


@pytest.mark.parametrize("make", [ChannelConfig.development, ChannelConfig.production])
def test_an_app_that_sets_nothing_is_strict_in_every_environment(make):
    config = make("test-only-0123456789-abcdefghijklm", allow_memory_stores=True, require_cap=False)
    ch = Channel.boot(config=config)

    @ch.on("Probe.go")
    def go():
        return Result.success({"op": "swap", "target": "#t", "html": '<iframe src="/x"></iframe><b>ok</b>'})

    assert ch.registry.dispatch(Intent(action="Probe.go")).ops[0]["html"] == "<b>ok</b>"
    assert apply_morph_policy([{"op": "swap", "html": "<base><b>ok</b>"}])[0]["html"] == "<b>ok</b>"


@pytest.mark.parametrize("html", KIT)
def test_strict_changes_no_patch_of_the_kit(html):
    assert _same(strip_dangerous_html(html), html)


@BOTH
@pytest.mark.parametrize(
    "attribute",
    [
        'class="p-1 hover:bg-red md:flex"', 'data-channel-id="Counter:root"', 'style="color:red"',
        'style="background:url(/a.png)"', 'value="Time: 10:30"', 'title="javascript: the good parts"',
        'data-ux-on="click:toggle"', 'aria-label="Note: onclick=x"', 'to="Ann: the boss"',
        'srcset="a.png 1x, data:image/png;base64,AA 2x"', 'href="mailto:a@b.c"', 'src="data:image/png;base64,AA"',
        'data-channel-args="{&quot;note&quot;: &quot;<b>&quot;}"', 'hidden="until-found"', "checked",
    ],
)
def test_an_ordinary_attribute_stays(strip, attribute):
    html = f"<x-a {attribute}>x</x-a>"
    assert _same(strip(html), html) and strip(html) != ""


SAID = ['<script>x</script>', '<img src=x onerror="x">', 'use onclick="x" here', "srcdoc", "javascript:x", "</p><b>", "-->"]


@BOTH
@pytest.mark.parametrize("said", SAID)
@pytest.mark.parametrize("wrap", ["<p>{}</p>", "<textarea>{}</textarea>", "<title>{}</title>", '<input value="{}">'])
def test_escaped_text_stays_whatever_it_says(strip, said, wrap):
    html = wrap.format(stdlib_html.escape(said))
    assert _same(strip(html), html) and strip(html) != ""


@BOTH
def test_a_field_keeps_the_empty_line_at_its_start(strip):
    html = "<textarea>\n\nx</textarea><pre>\n\ny</pre>"
    assert strip(html) == html


@BOTH
@pytest.mark.parametrize("message", ["Tom & Jerry", "2 < 3", "a > b"])
def test_a_toast_is_shown_as_it_was_written(strip, message):
    policy = "strict" if strip is strip_dangerous_html else "off"
    assert apply_morph_policy([{"op": "toast", "message": message}], policy=policy)[0]["message"] == message


@BOTH
@pytest.mark.parametrize("name", sorted(_URL_ATTRS | {"xlink:href", "srcset", "imagesrcset"}))
@pytest.mark.parametrize(
    "url",
    [
        "javascript:x", "JaVaScRiPt:x", "&#106;avascript:x", "&#x6A;avascript&colon;x", "java&Tab;script:x",
        "java&NewLine;script:x", "java&#13;script:x", "&#1;javascript:x", " javascript:x", "java&#0;script:x",
        "vbscript:x", "data:text/html,x", "data:image/svg+xml,x", "&amp;#106;avascript:x",
    ],
)
def test_a_url_attribute_with_a_script_goes(strip, name, url):
    if "srcset" in name and url.startswith("java&"):
        pytest.skip("white space ends a srcset URL, so this is no script URL")
    assert _tree(strip(f'<p {name}="{url}">x</p>'))[0].attrib == {}


@pytest.mark.parametrize(
    "html",
    [
        "<script>x</script>", "<SCRIPT\n>x</script\t>", "<script>x", "<iframe src=/x></iframe>", "<object/>", "<embed>",
        "<link rel=stylesheet href=//x>", "<meta http-equiv=refresh content=0>", "<base href=//x>", "<base/>",
        "<svg><script>x</script></svg>", "<p onclick='x'></p>", "<p onclick=x></p>", "<p\nonclick\n=\n'x'></p>",
        "<p a=''onclick=x></p>", "<p/onclick=x></p>", "<a href='javascript:x'></a>", "<a href=javascript:x></a>",
    ],
)
def test_the_parser_finds_what_the_regular_expressions_looked_for(html):
    """Every pattern of the net that was here, with the spellings it missed."""
    out = _tree(strip_dangerous_html(html + "<b>ok</b>"))
    assert not morph_policy._scrub(out)
    assert {name for node in out.iter() for name in node.attrib} <= {"a"}


@pytest.mark.parametrize("inside", ["<img src=x onerror=x>", "<title>x</title>", "<![CDATA[x]]>", "<!--x-->", "</b>", "<?x"])
def test_a_style_that_hides_markup_goes(inside):
    """In an svg its text is elements, and by other rules than in HTML."""
    assert strip_dangerous_html(f"<style>{inside}</style><b>ok</b>") == "<b>ok</b>"


def test_a_style_with_a_comparison_stays():
    html = "<style>@media (width < 600px) { p > b { color: red } }</style>"
    assert strip_dangerous_html(html) == html


@BOTH
@pytest.mark.parametrize("one", ["<br>", '<input class="a:b">', "<hr/>", "<IMG src=/a.png>"])
def test_many_elements_without_an_end_tag_are_not_deep(strip, one):
    assert strip(one * 300).lower().count(one[:3].lower()) == 300


@BOTH
@pytest.mark.parametrize("html", [
    '<tr id="r1"><td>Ann</td><td>3</td></tr>',
    "<tr><td>1</td></tr><tr><td>2</td></tr>",
    '\n  <tr class="a:b"><th>1</th></tr>\n',
    "<td>1</td><th>2</th>",
    '<tbody id="b"><tr><td>1</td></tr></tbody>',
    "<thead><tr><th>a</th></tr></thead><tbody><tr><td>1</td></tr></tbody><tfoot></tfoot>",
    "<caption>c</caption>",
    '<colgroup><col span="2"></colgroup>',
    '<col span="2"><col>',
    '<option value="a">A</option><option>B</option>',
    '<optgroup label="g"><option>A</option></optgroup>',
    "<li>1</li><li>2</li>",
    "<dt>a</dt><dd>b</dd>",
])
def test_a_patch_may_be_a_part_of_a_table_or_a_list(strip, html):
    assert strip(html) == html
    assert strip(html.upper()) != "" and _same(strip(html.upper()), html.upper())


def test_a_comment_before_a_row_does_not_cost_the_row():
    assert strip_dangerous_html("<!-- row --> <tr><td>1</td></tr>").strip() == "<tr><td>1</td></tr>"
    assert strip_off_html("<!-- row --><tr><td>1</td></tr>") == "<!-- row --><tr><td>1</td></tr>"
    assert strip_dangerous_html("<!---->" * 20000 + "x") == "x"  # and many of them cost no time


@BOTH
def test_only_what_is_refused_goes_from_a_row(strip):
    html = '<tr id="r" onclick="x()"><td><a href="javascript:x()">a</a></td></tr>'
    assert strip(html) == '<tr id="r"><td><a>a</a></td></tr>'


@BOTH
@pytest.mark.parametrize("html", [
    "<ul>" + "<li>x" * 300 + "</ul>",
    "<p>x" * 300,
    "<dl>" + "<dt>a<dd>b" * 300 + "</dl>",
    "<table>" + "<tr><td>1<td>2" * 300 + "</table>",
    "<select>" + "<option>x" * 300 + "</select>",
], ids=["li", "p", "dl", "table", "select"])
def test_a_long_list_without_end_tags_is_not_deep(strip, html):
    assert _same(strip(html), html) and strip(html) != ""


@BOTH
@pytest.mark.parametrize("one", ["<input>", "<tr>", "<col>"])
def test_the_depth_is_that_of_the_tree(strip, one):
    """In an svg these have no meaning and nest."""
    assert strip("<svg>" + one * 255) != ""
    assert strip("<svg>" + one * 256) == ""


@BOTH
def test_many_elements_that_go_leave_the_text_between_them(strip):
    out = strip("<p>a" + "<noscript>n</noscript>b" * 3 + "<i>d</i><noscript></noscript>e</p>")
    assert out == "<p>abbb<i>d</i>e</p>"


def test_removing_many_elements_reads_the_list_once():
    """It searched the whole list for each one: 23 s for 216 KB."""
    class Children(list):
        reads = 0
        text = ""

        def __iter__(self):
            Children.reads += 1
            return super().__iter__()

    children = list(_tree("<link>x" * 50))
    parent = Children(children)
    morph_policy._drop_elements(parent, children)
    assert parent == [] and parent.text == "x" * 50 and Children.reads == 1


def test_two_trees_with_the_same_html_are_not_the_same():
    """The old check compared the HTML. Here it is equal, and only one tree has the element."""
    text, element = _tree("<p></p>"), _tree("<p><i></i></p>")
    text[0].text = "<i></i>"
    assert not morph_policy._same_tree(text, element)


PARTS = [
    "<tbody>", "<caption>", "<colgroup>", "<col>", "<th>", "</tr>", "</td>", "</tbody>", "<li>",
    "<svg>", "<math>", "<mtext>", "<mglyph>", "<annotation-xml encoding=text/html>", "<foreignObject>", "<title>", "<desc>",
    "<style>", "<table>", "<tr>", "<td>", "<select>", "<option>", "<form>", "<a>", "<p>", "<textarea>", "<noscript>",
    "<template>", "<!--", "-->", "--!>", "<![CDATA[", "]]>", "</style>", "</svg>", "</math>", "</p>", "</form>", "</table>",
    "</textarea>", "</title>", "</noscript>", '<a id="</style><img src=x onerror=x>">', "<img src=x onerror=x>",
    "<a href=javascript:x>", "<iframe src=//x>", "<script>x</script>", "&lt;img src=x onerror=x&gt;", '<p title="-->">', "x",
]


def _mixed():
    """The payloads in every wrapper, then random orders of the parts that make parsers disagree."""
    wrappers = ["<svg>{}", "<math><mtext>{}", "<table>{}", "<select>{}", "<style>{}", "<svg><title>{}", "<form><p>{}"]
    wrappers += ["<tr>{}", "<td>{}", "<tbody>{}", "<caption>{}", "<col>{}", "<tr><td>{}"]
    yield from (w.format(p) for w, p in itertools.product(wrappers, PAYLOADS))
    rng = random.Random(303)
    for _ in range(1500):
        yield "".join(rng.choices(PARTS, k=rng.randint(3, 9)))


def test_the_output_parses_to_a_clean_tree_that_stays_the_same():
    kept = 0
    for html in _mixed():
        for strip in (strip_dangerous_html, strip_off_html):
            out = strip(html)
            kept += bool(out)
            tree = _tree(out)
            check = morph_policy._scrub if strip is strip_dangerous_html else morph_policy._scrub_attrs
            check(tree)
            assert morph_policy._same_tree(tree, _tree(out)), (html, out)
            assert strip(out) == out, (html, out)
        assert live_vectors(strip_dangerous_html(html)) == [], html
    assert kept > 1000


@pytest.mark.parametrize("wrap", [
    lambda op: {"op": "seq", "ops": (op,)},
    lambda op: {"op": "timer.set", "ops": [{"op": "seq", "ops": (op,)}]},
])
@pytest.mark.parametrize("policy", ["strict", "off"])
def test_ops_in_a_tuple_are_filtered_too(policy, wrap):
    """JSON sends a tuple as a list."""
    link = {"op": "navigate", "href": "javascript:x"}
    morph = {"op": "morph", "target": "#a", "html": "<b onclick=x>b</b>"}
    queue = asyncio.Queue()
    bus = PushBus()
    bus.morph_html_policy = policy
    bus.subscribe("public.x", queue)
    for op in (link, morph):
        bus.publish("public.x", {"ok": True, "ops": (wrap(op),)})
        bus.publish("public.x", Result(ok=True, ops=(op,)))
        sent = [
            json.dumps(queue.get_nowait()),
            json.dumps(queue.get_nowait()),
            json.dumps(filter_outbound_ops([wrap(op)], policy=policy)),
            json.dumps(apply_morph_policy([wrap(op)], policy=policy)) if op is morph else "",
            str(format_sse({"ok": True, "ops": (wrap(op),)}, policy=policy)),
            str(format_sse({"events": ({"ops": (op,)},)}, policy=policy)),
        ]
        assert not [s for s in sent if "javascript" in s or "onclick" in s]


def test_a_bus_and_a_channel_without_a_config_are_strict():
    assert PushBus().outbound_policy() == stream_filter_args(None)[0] == "strict"
