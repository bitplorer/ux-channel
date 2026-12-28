"""Gate: examples, recipes and doc snippets call only what the package has.

People copy these. Every ``ch.*`` / ``st.*`` chain and every name imported from
``ux_channel`` is resolved against the real object, and each call's arguments
are bound to the real signature. Nothing here runs a snippet.
"""
from __future__ import annotations

import ast
import importlib
import inspect
import re
import textwrap
from pathlib import Path

import pytest

import ux_channel
from ux_channel import Channel, ChannelConfig, agents, state
from ux_channel.host.patterns import RECIPE_NAMES, recipe_text

ROOT = Path(__file__).resolve().parents[3]
FENCE = re.compile(r"^([ \t]*)```(?:python|py)\n(.*?)^[ \t]*```", re.S | re.M)
COMMENT_CHAIN = re.compile(r"(?<![\w.])ch(?:\.[A-Za-z]\w*)+")
SKIP_DIRS = {".git", ".venv", "node_modules", "target"}


def _sources():
    for path in sorted((ROOT / "python" / "examples").rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), 0, path.read_text(encoding="utf-8")
    for path in sorted(ROOT.rglob("*.md")):
        rel = path.relative_to(ROOT)
        if SKIP_DIRS.intersection(rel.parts):
            continue
        text = path.read_text(encoding="utf-8")
        for m in FENCE.finditer(text):
            yield rel.as_posix(), text.count("\n", 0, m.start(2)), textwrap.dedent(m[2])
    for name in RECIPE_NAMES:
        yield f"recipe {name}", 0, recipe_text(name)


@pytest.fixture(scope="module")
def names():
    ch = Channel.boot(config=ChannelConfig.development(secret="n" * 40, audit=True))
    public = {n: getattr(ux_channel, n) for n in ux_channel.__all__}
    return {**public, "ch": ch, "st": state(ch), "ag": agents(ch)}


def _lookup(node, env):
    """(object or None when unknown, dotted name); raises AttributeError if absent."""
    if isinstance(node, ast.Name):
        return env.get(node.id), node.id
    if not isinstance(node, ast.Attribute):
        return None, ""
    if ast.unparse(node) == "self.ch":
        return env["ch"], "self.ch"
    owner, dotted = _lookup(node.value, env)
    dotted += f".{node.attr}"
    if owner is None:
        return None, dotted
    if not hasattr(owner, node.attr):
        raise AttributeError(dotted)
    value = getattr(owner, node.attr)
    named = inspect.isroutine(value) or inspect.isclass(value)
    module = getattr(value if named else type(value), "__module__", None) or ""
    return (value if module.startswith("ux_channel") else None), dotted


def _import(node, env):
    """Bind the names of ``from ux_channel… import a, b``; yield what is missing."""
    try:
        module = importlib.import_module(node.module)
    except ModuleNotFoundError as exc:
        if (exc.name or "").startswith("ux_channel"):
            yield node.lineno, f"no module {exc.name}"
        return  # an optional dependency is not installed
    for alias in node.names:
        if alias.name != "*" and not hasattr(module, alias.name):
            try:
                importlib.import_module(f"{node.module}.{alias.name}")
            except ModuleNotFoundError:
                yield node.lineno, f"{node.module} has no {alias.name}"
                continue
        env[alias.asname or alias.name] = getattr(module, alias.name, None)


def _rebound(tree):
    """Names the snippet defines itself, so they are not the package's."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
        elif isinstance(node, ast.arg):
            yield node.arg
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            yield node.id


def _problems(src, names):
    env = dict(names)
    # "…" marks an omission in the docs
    tree = ast.parse(src.replace("\u2026", "..."))
    state_calls = {
        t.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign) and ast.unparse(n.value).startswith(("state(", "agents("))
        for t in n.targets
        if isinstance(t, ast.Name)
    }
    for name in set(_rebound(tree)) - {"ch"} - state_calls:
        env.pop(name, None)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "ux_channel":
            yield from _import(node, env)
    for node in ast.walk(tree):
        try:
            if isinstance(node, ast.Attribute):
                _lookup(node, env)
            if not isinstance(node, ast.Call):
                continue
            func, dotted = _lookup(node.func, env)
        except AttributeError as exc:
            yield node.lineno, f"{exc} does not exist"
            continue
        open_args = any(isinstance(a, ast.Starred) or ast.unparse(a) == "..." for a in node.args)
        if func is None or open_args or any(k.arg is None for k in node.keywords):
            continue
        try:
            inspect.signature(func).bind(*node.args, **{k.arg: None for k in node.keywords})
        except (TypeError, ValueError) as exc:
            yield node.lineno, f"{dotted}(): {exc}"
    for number, line in enumerate(src.split("\n"), 1):
        for chain in COMMENT_CHAIN.findall(line.partition("#")[2]):
            try:
                _lookup(ast.parse(chain, mode="eval").body, env)
            except AttributeError as exc:
                yield number, f"{exc} does not exist"


def test_snippets_use_only_real_names(names):
    found, seen = set(), 0
    for where, offset, src in _sources():
        seen += 1
        try:
            found.update(f"{where}:{offset + n}: {msg}" for n, msg in _problems(src, names))
        except SyntaxError as exc:
            found.add(f"{where}:{offset + (exc.lineno or 0)}: not Python: {exc.msg}")
    assert seen > 200
    assert not found, "\n" + "\n".join(sorted(found))


@pytest.mark.parametrize(
    "src, message",
    [
        ("ch.fail.validation('x')", "ch.fail.validation does not exist"),
        ("ch.control(f, trust={}, nope=1).nope", None),  # control takes any trust_*
        ("ch.fail.auth(message='x', field='y')", "ch.fail.auth(): got an unexpected"),
        ("f'{ch.scripts()}'", "ch.scripts does not exist"),
        ("x = 1  # then ch.scripts()", "ch.scripts does not exist"),
        ("from ux_channel import nope", "ux_channel has no nope"),
    ],
)
def test_checker_sees(src, message, names):
    got = [msg for _, msg in _problems(src, names)]
    assert bool(got) == bool(message), got
    assert not message or got[0].startswith(message)


HEADER = r"x-(?:channel|uid|ux)(?:-[a-z]+)*"
HISTORY = ("CHANGELOG.md", "changelog.d/", "docs/archive/")  # names what is gone


def test_documented_headers_exist_in_the_code():
    # Quoted literals only: a wrong name in a help text is not a header the code knows.
    code = {
        name.lower()
        for path in (ROOT / "python" / "src").rglob("*.[pj][ys]")
        for name in re.findall(rf"[\"']({HEADER})[\"']", path.read_text(encoding="utf-8"), re.I)
    }
    assert "x-channel" in code
    code.add("x-channel-agent-id")  # MCP_VERTICALS.md says that it is not read
    paths = [*ROOT.rglob("*.md"), *(ROOT / "python" / "examples").rglob("*.py")]
    wrong = set()
    for path in paths:
        rel = path.relative_to(ROOT)
        if SKIP_DIRS.intersection(rel.parts) or rel.as_posix().startswith(HISTORY):
            continue
        found = re.findall(rf"(?<![\w-]){HEADER}\b", path.read_text(encoding="utf-8"), re.I)
        wrong.update(f"{rel.as_posix()}: {name}" for name in found if name.lower() not in code)
    assert not wrong, "\n" + "\n".join(sorted(wrong))
