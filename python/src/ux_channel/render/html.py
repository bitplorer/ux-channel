"""
HTML wiring helpers — attributes and demo tags, not a design system.

First principles
----------------
Product UI is rendered by ux-dom (or templates). This module provides:

- ``action_attrs`` / ``ControlAttrs`` — data-channel-* protocol attributes (ux-channel ownership — not data-dom-*)
- ``form_open`` — form tag for ux-channel.js, with cap
- ``button`` — **demo** raw HTML only (prefer ux-dom + control attrs)

``ch.control(...)`` is the product API.

See: python/docs/start/HOW_TO.md, python/docs/start/DESIGN.md.
"""
from __future__ import annotations

def _serde():
    from ux_channel.protocol import serde as _m
    return _m



import html
import re
from typing import Any, Mapping, Optional

from ux_channel.render.html_safe import attr_keyword, attr_values


def json_attr(value: Any) -> str:
    """JSON for embedding in a double-quoted HTML attribute."""
    raw = _serde().dumps(value, default=str)
    return html.escape(raw, quote=True)


def json_script(value: Any) -> str:
    """JSON for embedding in a ``<script>`` element, as data or as a JavaScript value.

    The same JSON value, written without the characters that could end the element.
    """
    raw = _serde().dumps(value, default=str)
    return re.sub("[<>&\u2028\u2029]", lambda m: f"\\u{ord(m[0]):04x}", raw)


def attr_escape(value: str) -> str:
    return html.escape(str(value), quote=True)


def _written(values: Mapping[str, str | bool]) -> str:
    texts = {name: "" if value is True else attr_escape(value) for name, value in values.items()}
    return " ".join(f'{name}="{text}"' for name, text in texts.items())


def attrs_html(*given: Mapping[str, Any]) -> str:
    """``name="value"`` for each attribute, with the names and values of ``attr_values``."""
    return _written(attr_values(*given))


class Attrs(dict):
    """Attributes as a dict. In a string template they are their HTML: ``<body {ch.body_attrs()}>``."""

    def __str__(self) -> str:
        return attrs_html(self)

    __html__ = __str__


class ControlAttrs:
    """
    Ingestible control binding for any UI library.

    * ``str(attrs)`` / ``__html__`` → ``data-channel-action="…" data-channel-cap="…"``
    * ``**attrs`` → the same as ``**attrs.as_dict()``
    * ``attrs.as_dict()`` → ``{"data-channel-action": "...", ...}``
    * ``attrs.as_ux_dom()`` → underscore keys some Python HTML DSLs prefer

    ux-dom example::

        button("Add", **ch.control(badge.add, trust_sku=sku))
        # or:
        raw(f'<button type="button" {ch.control(badge.add)}>Add</button>')
    """

    __slots__ = ("_parts", "_map")

    def __init__(
        self,
        *,
        action: str,
        trust: Optional[Mapping[str, Any]] = None,
        cap: Optional[str] = None,
        target: Optional[str] = None,
        uploads: Optional[Mapping[str, Any]] = None,
        extra: Optional[Mapping[str, Any]] = None,
    ) -> None:
        m: dict[str, str] = {"data-channel-action": str(action)}
        if trust is not None:
            m["data-channel-args"] = _serde().dumps(dict(trust), default=str)
        if cap:
            m["data-channel-cap"] = str(cap)
        if target:
            m["data-channel-target"] = str(target)
        if uploads:
            m["data-channel-uploads"] = _serde().dumps(uploads)
        self._map = attr_values(m, extra or {})
        self._parts = _written(self._map)

    def __str__(self) -> str:
        return self._parts

    def __html__(self) -> str:
        return self._parts

    def __render__(self, *a: Any, **k: Any) -> str:
        return self._parts

    def keys(self) -> Any:
        """With ``__getitem__`` what ``**attrs`` needs."""
        return self._map.keys()

    def __getitem__(self, name: str) -> str | bool:
        return self._map[name]

    def as_dict(self) -> dict[str, str | bool]:
        """Raw attribute map for **kwargs** (ux-dom / builders that HTML-escape).

        Values are **not** HTML-escaped. Do **not** embed with
        ``f'{k}="{v}"'`` — JSON in ``data-channel-args`` will break the
        attribute and the browser client will send empty args (401 cap mismatch).

        ``True`` stands for an attribute without a text, such as ``hidden``.

        For raw HTML strings use ``str(attrs)`` / ``attr_string`` (escaped).
        """
        return dict(self._map)

    @property
    def attr_string(self) -> str:
        """Same as ``str(self)`` — ready for HTML attribute dump."""
        return self._parts

    def as_html(self) -> str:
        """Escaped ``data-channel-*=…`` string for raw HTML templates."""
        return self._parts

    @property
    def cap(self) -> str | None:
        """Signed capability token if minted."""
        return self._map.get("data-channel-cap")

    @property
    def action(self) -> str:
        """Action name bound on this control."""
        return self._map.get("data-channel-action", "")

    def as_ux_dom(self) -> dict[str, str | bool]:
        """
        Underscore form: ``data_channel_action`` (if your tag lib maps _ → -).
        """
        return {attr_keyword(k): v for k, v in self._map.items()}

    def __add__(self, other: Any) -> str:
        return self._parts + str(other)

    def __radd__(self, other: Any) -> str:
        return str(other) + self._parts


def action_attrs(
    action: str,
    *,
    trust: Optional[Mapping[str, Any]] = None,
    cap: Optional[str] = None,
    target: Optional[str] = None,
    extra: Optional[Mapping[str, Any]] = None,
) -> str:
    """String form of control attrs (for f-strings). Prefer ``ControlAttrs``."""
    return str(
        ControlAttrs(action=action, trust=trust, cap=cap, target=target, extra=extra)
    )


def button(
    label: str,
    action: str,
    *,
    trust: Optional[Mapping[str, Any]] = None,
    cap: Optional[str] = None,
    target: Optional[str] = None,
    type: str = "button",
    class_name: str = "",
    **attrs: Any,
) -> str:
    """
    Demo-only HTML button. Real apps: ux-dom/your button + ``ch.control(...)``.

    Kept for golden-path tests and channel-only demos.
    """
    core = ControlAttrs(action=action, trust=trust, cap=cap, target=target).as_dict()
    named = attrs_html({"type": type}, core, {"class": class_name} if class_name else {}, attrs)
    return f"<button {named}>{html.escape(label)}</button>"


def form_open(
    action: str,
    *,
    cap: Optional[str] = None,
    target: Optional[str] = None,
    method: str = "post",
    class_name: str = "",
    uid_id: Optional[str] = None,
    **attrs: Any,
) -> str:
    """Open form tag with protocol attrs — still not a full form widget.

    ux-channel.js posts it. To also work without JavaScript, a form needs ``action=`` and
    hidden fields: python/docs/asgi/FASTAPI.md, "Forms without JavaScript".
    """
    own = {"method": method}
    if class_name:
        own["class"] = class_name
    own.update(ControlAttrs(action=action, cap=cap, target=target).as_dict())
    if uid_id:
        own["data-channel-id"] = uid_id
    return f"<form {attrs_html(own, attrs)}>"
