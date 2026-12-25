"""Generated apps and examples keep every click."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ux_channel.devtools.cli import _SCAFFOLD
from ux_channel.host.config import ChannelConfig
from ux_channel.scaffold import ScaffoldOptions, create_app

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
SECRET = "dev-secret-key-32chars-minimum!!!!"


def _source(template, tmp_path):
    if template == "single-file":
        return _SCAFFOLD.replace("{secret}", SECRET)
    root = create_app(ScaffoldOptions(app_name="demo", dest=tmp_path / "demo", template=template))
    return (root / "app" / "main.py").read_text(encoding="utf-8")


def _click_twice_at_once(click, store, monkeypatch):
    get, second = store.get, []

    def click_again_after_the_first_read(name, default=None):
        value = get(name, default)
        if not second:
            second.append(1)
            click()
        return value

    monkeypatch.setattr(store, "get", click_again_after_the_first_read)
    click()
    if not second:  # nothing was read outside the store's own lock
        second.append(1)
        click()
    return get


@pytest.mark.parametrize(
    ("template", "action", "key"),
    [
        ("single-file", "inc", "n"),
        ("minimal", "inc", "n"),
        ("full", "add_item", "n"),
        ("live", "ping", "clicks"),
    ],
)
def test_two_clicks_at_once_both_count(template, action, key, tmp_path, monkeypatch):
    config = ChannelConfig.development(secret=SECRET, allow_memory_stores=True)
    monkeypatch.setitem(sys.modules, "app", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "app.config", SimpleNamespace(get_channel_config=lambda: config))
    app = {"__name__": "generated"}
    exec(compile(_source(template, tmp_path), "main.py", "exec"), app)
    get = _click_twice_at_once(app[action], app["ch"].state, monkeypatch)
    assert get(key) == 2
    if template == "live":
        assert len(get("feed")) == 2


@pytest.mark.parametrize(
    ("example", "action", "key", "field"),
    [
        ("sarrafa_market", "tick_market", "market", "ticks"),
        ("sse_live_ticker", "do_tick", "live", "ticks"),
        ("ux_dom_threejs", "pulse", "scene3d", "pulses"),
    ],
)
def test_examples_keep_two_actions_at_once(example, action, key, field, monkeypatch):
    spec = importlib.util.spec_from_file_location(f"example_{example}", EXAMPLES / example / "app.py")
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    getattr(app, action)()  # the first state is saved
    get = _click_twice_at_once(getattr(app, action), app.ch.state, monkeypatch)
    assert get(key)[field] == 3
