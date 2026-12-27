"""Every setting the code reads is one a ChannelConfig has.

``getattr(config, "name", default)`` hides a name that does not exist: the default
always wins, and whoever sets the option gets a TypeError.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest

import ux_channel
from ux_channel import ChannelConfig

SRC = Path(ux_channel.__file__).parent
KNOWN = {f.name for f in dataclasses.fields(ChannelConfig)} | set(vars(ChannelConfig))


def _is_config(node: ast.expr | None, aliases: set[str]) -> bool:
    """``config``, ``cfg_bus``, ``ch.config``, ``getattr(ch, "config", None)``, or one of them behind an ``or``."""
    if isinstance(node, ast.BoolOp):
        given = node.values if isinstance(node.op, ast.Or) else node.values[-1:]
        return any(_is_config(value, aliases) for value in given)
    if isinstance(node, ast.IfExp):
        return _is_config(node.body, aliases) or _is_config(node.orelse, aliases)
    if isinstance(node, ast.Call):
        if getattr(node.func, "id", "") != "getattr":
            return False  # registry_from_config(...) makes something else
        node = node.args[1]
    name = getattr(node, "id", None) or getattr(node, "attr", None) or getattr(node, "value", None)
    return isinstance(name, str) and (
        name in aliases or any(w in ("config", "cfg") for w in name.lower().split("_"))
    )


def _aliases(tree: ast.AST) -> set[str]:
    """Other names that the file gives to a config, as in ``limits = registry.config or config``."""
    names: set[str] = set()
    while True:
        more = {
            target.id
            for node in ast.walk(tree)
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and _is_config(node.value, names)
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        if more <= names:
            return names
        names |= more


def bad_reads(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    aliases = _aliases(tree)
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("getattr", "hasattr")):
            continue
        if node.func.id == "getattr" and len(node.args) < 3:
            continue  # raises by itself
        name = node.args[1]
        if _is_config(node.args[0], aliases) and getattr(name, "value", None) not in KNOWN:
            found.append((node.lineno, ast.unparse(name)))
    return found


def test_every_setting_that_is_read_exists():
    bad = [
        f"{path.relative_to(SRC)}:{line} reads {name}"
        for path in sorted(SRC.rglob("*.py"))
        for line, name in bad_reads(path.read_text(encoding="utf-8"))
    ]
    assert not bad, "not a ChannelConfig field, or not a literal name:\n" + "\n".join(bad)


@pytest.mark.parametrize("source, bad", [
    ("getattr(config, 'secret', None)", 0),
    ("getattr(config, 'max_batch_items', 16)", 1),
    ("getattr(self.config, 'nope', 1)", 1),
    ("getattr(live_config, 'nope', 1)", 1),
    ("getattr(getattr(ch, 'config', None), 'nope', 1)", 1),
    ("hasattr(cfg, 'nope')", 1),
    ("getattr(config, name, None)", 1),
    ("getattr(config, name)", 0),
    ("getattr(getattr(registry, 'config', None) or config, 'nope', 1)", 1),
    ("getattr(config if config else other, 'nope', 1)", 1),
    ("limits = registry.config or config\ngetattr(limits, 'nope', 1)", 1),
    ("a = ch.config\nb = a\ngetattr(b, 'nope', 1)", 1),
    ("secret = config and config.secret\ngetattr(secret, 'nope', 1)", 0),
    ("store = store_from_config(app, config)\ngetattr(store, 'nope', 1)", 0),
    ("getattr(channel, 'nope', None)", 0),
])
def test_the_check_itself(source, bad):
    assert len(bad_reads(source)) == bad
