"""HTML escaping helpers (SafeHtml, esc, mark_safe) for channel render paths.

Soft 1: HTML lowering prefers ux-dom (pin e8be99a) when importable.
Stdlib ``html.escape`` if ux-dom is absent. Channel does not own HTML.
Private helpers below are not public API — do not add them to ``__all__``.
"""

from __future__ import annotations

import html as html_lib
import re
from typing import Any, Mapping

_Q = chr(34)
_A = chr(39)
_UNSET = object()
_UX_ESCAPE: Any = _UNSET
_UX_SERIALIZE: Any = _UNSET


class SafeHtml(str):
    def __html__(self) -> str:
        return str(self)


def esc(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, SafeHtml):
        return str(value)
    s = str(value)
    s = s.replace("&", "&" + "amp;")
    s = s.replace("<", "&" + "lt;")
    s = s.replace(">", "&" + "gt;")
    s = s.replace(_Q, "&" + "quot;")
    s = s.replace(_A, "&#x27;")
    return s


def safe_text(value: Any) -> str:
    return esc(value)


def attr_name(name: str) -> str:
    """The attribute for a Python keyword, by the rule of ux-dom (``clean_attribute``)."""
    given = name
    name = {
        **dict.fromkeys(("cls", "className", "classname", "classes", "class_name"), "class"),
        **dict.fromkeys(("fr", "html_for", "htmlFor"), "for"),
    }.get(name, name)
    name = name.removeprefix("_").removesuffix("_") or name  # hyperscript uses the attribute "_"
    if name.startswith(("aria_", "data_", "hx_")) or name == "http_equiv":
        name = name.replace("_", "-")
        if on := re.match("(data-)?hx-on-", name):  # for htmx hx-on::x is the event htmx:x, and hx-on:x another one
            name = on[0][:-1] + ":" + re.sub("^-|--", ":", name[on.end():])
    elif name.startswith(("xlink_", "xml_", "xmlns_")):
        name = name.replace("_", ":", 1)
    if not re.fullmatch(r"[^\s\x00-\x1f\x7f\"'<>/=]+", name):
        raise ValueError(f"{given!r} cannot be the name of an HTML attribute")
    return name


def attr_names(*given: Mapping[str, Any]) -> dict[str, Any]:
    """The attributes of one element under their HTML names. A name given twice is refused."""
    out: dict[str, Any] = {}
    seen: set[str] = set()  # HTML does not tell class from CLASS
    for attrs in given:
        for keyword, value in attrs.items():
            name = attr_name(str(keyword))
            if name.lower() in seen:
                raise ValueError(f"the attribute {name!r} is given twice")
            seen.add(name.lower())
            out[name] = value
    return out


def attr_keyword(name: str) -> str:
    """``data_x`` for ``data-x``; a name that ``attr_name`` would not give back stays as it is."""
    keyword = name.replace("-", "_")
    # ux-dom writes ``data_a__b`` as ``data-a:b``, so two dashes stay.
    return keyword if attr_name(keyword) == name and "--" not in name else name


# On these a word for "off" has a meaning. ux-channel.js and true_false_words of ux-dom have the same list.
_TRUE_FALSE = re.compile(
    r"aria-.*|data-.*|contenteditable|draggable|focusable|spellcheck|writingsuggestions"
    r"|hx-(boost|history|push-url|replace-url|validate)",
    re.I | re.S,
)
_OTHER_WORDS = {
    **dict.fromkeys(("autocapitalize", "autocomplete", "autocorrect"), ("on", "off")),
    "translate": ("yes", "no"),
}


def attr_value(name: str, value: Any) -> str | bool | None:
    """What ``set_attr`` makes of a value: its text, True for present without a text, None for left out."""
    if isinstance(value, bool):
        words = ("true", "false") if _TRUE_FALSE.fullmatch(name) else _OTHER_WORDS.get(name.lower())
        return words[not value] if words else value or None
    return None if value is None or isinstance(value, (list, tuple, dict)) else str(value)


def attr_values(*given: Mapping[str, Any]) -> dict[str, str | bool]:
    """``attr_names`` with each value as ``attr_value`` gives it, without those that are left out."""
    read = {name: attr_value(name, value) for name, value in attr_names(*given).items()}
    return {name: value for name, value in read.items() if value is not None}


def attr(name: str, value: Any) -> str:
    return name + "=" + _Q + esc(value) + _Q


def user_content(value: Any, *, tag: str = "span", class_name: str = "") -> str:
    cls = (" class=" + _Q + esc(class_name) + _Q) if class_name else ""
    return "<" + tag + cls + ">" + esc(value) + "</" + tag + ">"


def mark_safe(html: str) -> SafeHtml:
    return SafeHtml(html)


def _html_escape(data: Any, *, quote: bool = True) -> str:
    """Prefer ux-dom ``escape``; stdlib ``html.escape`` if ux-dom is absent."""
    global _UX_ESCAPE
    if _UX_ESCAPE is _UNSET:
        try:
            from ux_dom.dom.src.utils import escape as ux_escape

            _UX_ESCAPE = ux_escape
        except Exception:
            _UX_ESCAPE = None
    if _UX_ESCAPE is not None:
        if data is None:
            data = ""
        return _UX_ESCAPE(data, quote=quote)
    if data is None:
        return ""
    return html_lib.escape(str(data), quote=quote)


def _ux_dom_to_html(value: Any) -> str | None:
    """Owner serialize when ux-dom can render ``value``. None if absent/n/a."""
    global _UX_SERIALIZE
    if _UX_SERIALIZE is _UNSET:
        try:
            from ux_dom.response.serialize import is_html_renderable, to_html_bytes

            _UX_SERIALIZE = (is_html_renderable, to_html_bytes)
        except Exception:
            _UX_SERIALIZE = None
    if _UX_SERIALIZE is None:
        return None
    is_html_renderable, to_html_bytes = _UX_SERIALIZE
    if not is_html_renderable(value):
        return None
    return to_html_bytes(value).decode("utf-8")
