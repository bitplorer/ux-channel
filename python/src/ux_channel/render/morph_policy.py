"""HTML policy for morph, swap and toast.

Both modes parse the fragment with html5lib and remove ``on*``, ``srcdoc`` and
dangerous URLs (``javascript:``, ``vbscript:``, ``data:text/html``, a control
character in a URL attribute). Only URL attributes are judged as URLs, and
escaped text is text: neither is touched for what it looks like.

``strict``, the default, also drops comments and the elements of
``drop_names.json``: script, iframe, object, template, base, link, meta and so on.
``off`` keeps them, but not ``noscript``: a page that applies patches runs scripts
and never shows it. Neither replaces escaping: a fake form is not refused.

A fragment is refused when html5lib cannot be imported, the parse fails, or the
output does not parse to the same tree again. That last check is the one against
markup that changes its meaning between two parses (mutation XSS).
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger("ux_channel.render.morph_policy")
_html5lib_missing_logged = False

# One list for the scrubber, the regex pass, and the client arrays.
_DROP_NAMES = json.loads(
    (Path(__file__).with_name("drop_names.json")).read_text(encoding="utf-8")
)

__all__ = ["apply_morph_policy", "strip_dangerous_html"]

# Elements whose contents are script, raw text, or navigation context.
# ``style`` is not in this set: a browser treats it as raw text only in the
# HTML namespace. Inside svg/math it is dropped separately.
_DROP_CONTENT = frozenset(_DROP_NAMES["content"])
# Void elements that should not swallow the rest of the fragment.
_DROP_TAG = frozenset(_DROP_NAMES["void"])
_MAX_NESTING = 256
# Tags that need no end tag. The scan before the parse does not count them, the tree does.
_NO_END_TAG = re.compile(
    r"</?(area|base|br|col|embed|hr|img|input|link|meta|param|source|track|wbr"
    r"|li|p|dt|dd|option|optgroup|tr|td|th|tbody|thead|tfoot)[\s/>]", re.I
)
_SVG = "http://www.w3.org/2000/svg"
_MATH = "http://www.w3.org/1998/Math/MathML"
_SKIPS_NEWLINE = tuple("{http://www.w3.org/1999/xhtml}" + name for name in ("pre", "textarea", "listing"))
_TAG_NAME = re.compile(r"^[a-z][a-z0-9:-]*$")
# A parser drops the tag of a table part that is not in its parent.
_CONTAINER = {
    "caption": "table", "colgroup": "table", "thead": "table", "tbody": "table", "tfoot": "table",
    "col": "colgroup", "tr": "tbody", "td": "tr", "th": "tr",
}
_FIRST_TAG = re.compile(r"\s*(?:<!--(?:(?!-->).)*-->\s*)*<([a-z]+)(?=[\s/>])", re.I | re.S)

def _event_handler(name: str) -> bool:
    token = name.strip().lower()
    return len(token) > 2 and token.startswith("on")


def _named(attrs: list[tuple[str, str | None]]) -> list[tuple[str, str | None]]:
    return [(_local_name(key).strip().lower(), value) for key, value in attrs]


def _anim_target(named: list[tuple[str, str | None]]) -> str:
    for name, value in named:
        if name == "attributename" and value:
            return value.strip().lower()
    return ""


def _anim_url_dangerous(value: str | None) -> bool:
    """True when any ``;``-separated part is a dangerous URL."""
    if not value:
        return False
    parts = [value]
    parts.extend(value.split(";"))
    for part in parts:
        bit = part.strip()
        if bit and _attr_url_refused("href", bit):
            return True
    return False


def _drop_animation(local: str, named: list[tuple[str, str | None]]) -> bool:
    """Drop animate/set when it targets a URL or handler, or carries one.

    ``attributeName`` of href, xlink:href, or on* drops the element even
    when the URL itself would be safe. ``values``, ``to``, ``from``, and
    ``by`` drop it when any semicolon-separated part is a dangerous URL.
    """
    if local not in _ANIMATE:
        return False
    target = _anim_target(named)
    if (
        _event_handler(target)
        or target in _ANIMATE_NAME
        or target.endswith(":href")
    ):
        return True
    for name, value in named:
        if name in _ANIMATE_URL and _anim_url_dangerous(value):
            return True
    return False


def _attr_url_refused(name: str, value: str | None) -> bool:
    """Script-scheme URL attributes. Entities are decoded before the check.

    Imported inside the call so this module can load without a cycle:
    security imports apply_morph_policy at module level.
    """
    if value is None:
        return False
    from ux_channel.security.security import _is_url_attr, _unsafe_url_attr

    if name.strip().lower() in ("srcset", "imagesrcset"):
        # A URL is a run without spaces. "2x," is one too, and has no scheme.
        return any(_unsafe_url_attr("src", url) for url in re.findall(r"[^\s,]\S*", value))
    if not _is_url_attr(name):
        return False
    return _unsafe_url_attr(name, value)


def _local_name(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _namespace(tag: str) -> str:
    if tag.startswith("{") and "}" in tag:
        return tag[1:tag.index("}")]
    return "http://www.w3.org/1999/xhtml"


def _drop_elements(parent: Any, dropped: list[Any]) -> None:
    """Remove these children and keep the text that followed each. One pass, for a long list."""
    if not dropped:
        return
    gone = {id(child) for child in dropped}
    kept: list[Any] = []
    for child in parent:
        if id(child) not in gone:
            kept.append(child)
        elif child.tail and kept:
            kept[-1].tail = (kept[-1].tail or "") + child.tail
        elif child.tail:
            parent.text = (parent.text or "") + child.tail
    parent[:] = kept


def _refused_attr(name: str, value: str | None) -> bool:
    token = name.strip().lower()
    return (
        _event_handler(name)
        or token == "srcdoc"
        or _attr_url_refused(name, value)
    )


# One list with the element drop names. The client copies these arrays.
_ANIMATE = frozenset(_DROP_NAMES["animate"])
_ANIMATE_NAME = frozenset(_DROP_NAMES["animate_name"])
_ANIMATE_URL = frozenset(_DROP_NAMES["animate_url"])


def _scrub_attrs(node: Any) -> None:
    """Remove on*, srcdoc, dangerous URLs and noscript. Keep script and other elements."""
    dropped = []
    for child in node:
        tag = getattr(child, "tag", None)
        if not isinstance(tag, str):
            continue
        local = _local_name(tag).lower()
        attrs = list(child.attrib.items())
        if local == "noscript" or _drop_animation(local, _named(attrs)):
            dropped.append(child)
            continue
        for key, value in attrs:
            if _refused_attr(_local_name(key), value):
                del child.attrib[key]
        _scrub_attrs(child)
    _drop_elements(node, dropped)


def _scrub(node: Any) -> bool:
    """Drop dangerous elements and attributes in an html5lib tree. True if there were any."""
    found = False
    dropped = []
    for child in node:
        tag = getattr(child, "tag", None)
        if not isinstance(tag, str):
            dropped.append(child)
            continue
        local = _local_name(tag).lower()
        attrs = list(child.attrib.items())
        if (
            not _TAG_NAME.match(local)
            or local in _DROP_CONTENT
            or local in _DROP_TAG
            or (local == "style" and _style_refused(child))
            or _drop_animation(local, _named(attrs))
        ):
            dropped.append(child)
            found = True
            continue
        for key, value in attrs:
            if _refused_attr(_local_name(key), value):
                del child.attrib[key]
                found = True
        found = _scrub(child) or found
    _drop_elements(node, dropped)
    return found


def _style_refused(style: Any) -> bool:
    """A style in svg or math, or one with the start of a tag, a comment or CDATA in it.

    The text of an HTML style is CSS here. Swapped into an svg the browser parses it
    as elements, by the rules of svg, and the server does not know the target.
    """
    return _namespace(style.tag) in (_SVG, _MATH) or bool(re.search(r"<[a-z/!?]", style.text or "", re.I))


def _serialize(
    fragment: Any,
    *,
    html_serializer: Callable[..., Any],
    get_tree_walker: Callable[..., Any],
) -> str:
    serializer = html_serializer(
        omit_optional_tags=False,
        quote_attr_values="always",
        minimize_boolean_attributes=False,
        escape_lt_in_attrs=True,
    )
    return serializer.render(get_tree_walker("etree")(fragment))


def _import_html5lib() -> tuple[Any, Any, Any, Any]:
    """Load html5lib. Raises when the package is missing.

    html5lib 1.1 was last released on 2020-06-22 and is tracked as a
    dependency to watch. Both modes import it for HTML fragments. The
    first ImportError in a process logs once. Later refusals stay quiet.
    """
    global _html5lib_missing_logged
    try:
        from html5lib import HTMLParser
        from html5lib.serializer import HTMLSerializer
        from html5lib.treebuilders import getTreeBuilder
        from html5lib.treewalkers import getTreeWalker
    except ImportError:
        if not _html5lib_missing_logged:
            _html5lib_missing_logged = True
            logging.getLogger("ux_channel.render.morph_policy.html5lib").error(
                "HTML patches refused until installed"
            )
        raise
    return HTMLParser, HTMLSerializer, getTreeBuilder, getTreeWalker


def _container(html: str) -> str:
    """The element in which the first tag of ``html`` is allowed."""
    first = _FIRST_TAG.match(html)
    return _CONTAINER.get(first[1].lower(), "div") if first else "div"


def _parse_fragment(html: str, html_parser: Any, get_tree_builder: Any, container: str) -> Any:
    parser = html_parser(tree=get_tree_builder("etree"))
    return parser.parseFragment(html, container=container, scripting=True)


def _render(fragment: Any, html_serializer: Any, get_tree_walker: Any) -> str:
    # A parser skips one newline at the start of these. Write it, or a text that starts with one loses it.
    padded = [
        node for node in fragment.iter() if node.tag in _SKIPS_NEWLINE and (node.text or "").startswith("\n")
    ]
    for node in padded:
        node.text = "\n" + node.text
    try:
        return _serialize(
            fragment,
            html_serializer=html_serializer,
            get_tree_walker=get_tree_walker,
        )
    finally:
        for node in padded:
            node.text = node.text[1:]


def _same_tree(left: Any, right: Any) -> bool:
    """Equal elements, attributes and text. Two different trees can have the same HTML."""
    pairs = [(left, right)]
    while pairs:
        a, b = pairs.pop()
        if (a.tag, dict(a.attrib), a.text or "", a.tail or "", len(a)) != (
            b.tag, dict(b.attrib), b.text or "", b.tail or "", len(b)
        ):
            return False
        pairs.extend(zip(a, b))
    return True


def _checked_fragment(html: str, *, drop_elements: bool) -> str:
    """Return cleaned HTML, or ``""`` when the check cannot finish.

    ``drop_elements`` is the strict list. Off mode only removes attributes.
    Plain text never reaches the parser.
    """
    if not html:
        return html
    if "<" not in html:
        return html
    if _nesting_depth(html) > _MAX_NESTING:
        logger.error("morph html nesting refused")
        return ""
    try:
        html_parser, html_serializer, get_tree_builder, get_tree_walker = (
            _import_html5lib()
        )
    except Exception:
        return ""
    container = _container(html)
    try:
        fragment = _parse_fragment(html, html_parser, get_tree_builder, container)
    except Exception:
        return ""
    if len(fragment) == 0 and fragment.text == html:
        return html  # "2 < 3" is text to the parser too, and a toast shows it as it is
    if _too_deep(fragment):
        logger.error("morph html nesting refused")
        return ""
    try:
        (_scrub if drop_elements else _scrub_attrs)(fragment)
        rendered = _render(fragment, html_serializer, get_tree_walker)
    except Exception:
        logger.error("morph html serialize failed")
        return ""
    try:
        again = _parse_fragment(rendered, html_parser, get_tree_builder, container)
    except Exception:
        return ""
    if not _same_tree(fragment, again):
        logger.error("morph html changes when it is parsed again, refused")
        return ""
    return rendered


def strip_off_html(html: str) -> str:
    """Remove on*, srcdoc, dangerous URLs and noscript. Keep script and other markup.

    Refused when html5lib is missing, the parse fails, or the output parses to
    another tree. Plain text is returned unchanged.
    """
    return _checked_fragment(html, drop_elements=False)


def strip_dangerous_html(html: str) -> str:
    """Remove script-shaped markup. Leaves ux-dom data-* and custom tags.

    The tree is built with an HTML5 parser (scripting on, so ``noscript`` is
    raw text and svg/math are foreign content). Dangerous elements and
    attributes are removed, then the fragment is serialized. If that parses to
    another tree, or the parse fails, the fragment is refused.
    """
    return _checked_fragment(html, drop_elements=True)


def _too_deep(root: Any) -> bool:
    level, depth = list(root), 0
    while level and depth <= _MAX_NESTING:
        depth += 1
        level = [child for node in level for child in node]
    return depth > _MAX_NESTING


def _nesting_depth(html: str) -> int:
    """Rough open-tag depth, before the parse: its time grows with the square of the depth."""
    depth = 0
    deepest = 0
    index = 0
    size = len(html)
    while index < size:
        if html.startswith("</", index):
            end = html.find(">", index)
            if not _NO_END_TAG.match(html, index):
                depth = max(0, depth - 1)
            index = size if end < 0 else end + 1
            continue
        if html.startswith("<", index) and index + 1 < size and html[index + 1] not in "!/?":
            end = html.find(">", index)
            if end < 0:
                break
            token = html[index : end + 1]
            if not token.endswith("/>") and not _NO_END_TAG.match(token):
                depth += 1
                if depth > deepest:
                    deepest = depth
            index = end + 1
            continue
        index += 1
    return deepest


def _filter_one(op: Any, scrub: Callable[[str], str]) -> Any:
    """Run ``scrub`` on one op and any ops nested inside it."""
    body = op
    if not isinstance(op, Mapping):
        to_dict = getattr(op, "to_dict", None)
        if callable(to_dict):
            try:
                body = to_dict()
            except Exception:
                logger.error("morph op to_dict failed")
                return {"op": "noop", "meta": {"dropped": "to_dict"}}
    if not isinstance(body, Mapping):
        return op
    cloned = dict(body)
    name = str(cloned.get("op") or "")
    if name in ("morph", "swap") and "html" in cloned:
        cloned["html"] = scrub(str(cloned.get("html") or ""))
    elif name == "toast":
        for key in ("message", "text", "display"):
            if key in cloned and cloned[key] is not None:
                cloned[key] = scrub(str(cloned[key]))
    nested = cloned.get("ops")
    if isinstance(nested, (list, tuple)):
        cloned["ops"] = [_filter_one(child, scrub) for child in nested]
    return cloned


def apply_morph_policy(ops: list[Any], *, policy: str = "strict") -> list[Any]:
    """Remove refused vectors from morph, swap, and toast in both modes.

    Off removes ``on*``, ``srcdoc``, and dangerous URLs and keeps
    ``<script>`` and other markup. Strict applies the full drop list.
    Both walk ``seq``, ``timer.set``, ``invoke``, and any other op that
    carries an ``ops`` list. Plain text and non-HTML ops are unchanged.
    """
    if policy not in ("off", "strict"):
        raise ValueError('morph_html_policy must be "off" or "strict"')
    scrub = strip_dangerous_html if policy == "strict" else strip_off_html
    return [_filter_one(op, scrub) for op in ops]
