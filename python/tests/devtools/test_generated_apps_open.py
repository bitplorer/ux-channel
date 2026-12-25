"""Everything ``uxchannel`` generates runs: each page opens with its regions in it."""

from __future__ import annotations

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.cli import main as cli
from ux_channel.host.region_component import Region
from ux_channel.scaffold import available_templates


@pytest.fixture
def generated(tmp_path, monkeypatch):
    """Import a module generated as the package or file ``app`` in ``tmp_path``."""
    monkeypatch.syspath_prepend(tmp_path)
    yield importlib.import_module
    for name in [name for name in sys.modules if name.partition(".")[0] == "app"]:
        del sys.modules[name]


def _open_every_page(main):
    pages = [
        route.path
        for route in main.app.routes
        if getattr(getattr(route, "endpoint", None), "__module__", None) == main.__name__
    ]
    assert "/" in pages
    client = TestClient(main.app, raise_server_exceptions=False)
    assert {path: client.get(path).status_code for path in pages} == dict.fromkeys(pages, 200)
    html = client.get("/").text
    for uid in main.ch.regions._regions:
        assert html.count(f'data-channel-id="{uid}"') == 1


def test_the_single_file_app_opens(generated, tmp_path):
    assert cli(["new", "--path", str(tmp_path / "app.py")]) == 0
    _open_every_page(generated("app"))


@pytest.mark.parametrize("template", available_templates())
def test_every_page_of_a_template_opens(template, generated, tmp_path):
    assert cli(["create-app", "demo", "--dir", str(tmp_path), "-t", template, "--force"]) == 0
    _open_every_page(generated("app.main"))


def test_the_call_page_logs_with_an_escaped_line_break(generated, tmp_path):
    assert cli(["create-app", "demo", "--dir", str(tmp_path), "-t", "full", "--force"]) == 0
    html = TestClient(generated("app.main").app).get("/call").text
    assert r'textContent += t + "\n";' in html  # a raw one is a SyntaxError in JS


@pytest.mark.parametrize("recipe", ["default", "payment", "learn", "banner"])
def test_a_region_of_every_recipe_renders(recipe, generated, tmp_path):
    out = tmp_path / "app"
    assert cli(["region", "add", "demo/box", "--recipe", recipe, "--out", str(out)]) == 0
    module = generated("app.demo.box")
    assert issubclass(module.Box, Region)
    ch = Channel.boot(
        config=ChannelConfig.development(secret="s" * 32, allow_memory_stores=True)
    )
    assert 'data-channel-id="demo.box"' in str(ch.use(module.Box).html())