"""UX_CHANNEL_ENV counts in every way to build a Channel; what the code says wins."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.cli import main
from ux_channel.host.factory import create_channel
from ux_channel.host.registry import ActionRegistry

SECRET = "Zr8-kQ2vX_1mB7tLw5cN9pYd3hJf6gSA"
MEMORY = {"allow_memory_stores": True}
WAYS = {
    "boot": lambda **kw: Channel.boot(FastAPI(), secret=SECRET, **MEMORY, **kw).registry.config,
    "boot without an app": lambda **kw: Channel.boot(secret=SECRET, **MEMORY, **kw).registry.config,
    "create_channel": lambda **kw: create_channel(app=FastAPI(), secret=SECRET, **MEMORY, **kw)[0].config,
}
every_way = pytest.mark.parametrize("build", WAYS.values(), ids=WAYS)


@every_way
def test_the_variable_starts_production(monkeypatch, build):
    monkeypatch.setenv("UX_CHANNEL_ENV", "Production")
    config = build()
    assert config.environment == "production"
    assert config.require_channel_header and not config.expose_internal_errors


@every_way
def test_an_argument_wins_over_the_variable(monkeypatch, build):
    monkeypatch.setenv("UX_CHANNEL_ENV", "development")
    assert build(environment="production").environment == "production"


@pytest.mark.parametrize("build", [Channel.boot, create_channel])
def test_the_log_says_so_when_nobody_chose_development(monkeypatch, caplog, build):
    monkeypatch.delenv("UX_CHANNEL_ENV", raising=False)
    build(secret=SECRET, environment="development")
    assert "UX_CHANNEL_ENV" not in caplog.text
    build(secret=SECRET)
    assert caplog.text.count("environment is development: set UX_CHANNEL_ENV=production on a public server") == 1
    caplog.clear()
    monkeypatch.setenv("UX_CHANNEL_ENV", "development")
    build(secret=SECRET)
    assert "UX_CHANNEL_ENV" not in caplog.text

def test_boot_with_development_wins_over_the_variable(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_ENV", "production")
    assert WAYS["boot"](environment="development").environment == "development"


@every_way
def test_a_misspelt_variable_raises(monkeypatch, build):
    monkeypatch.setenv("UX_CHANNEL_ENV", "prod")
    with pytest.raises(ValueError, match="environment must be"):
        build()


def test_a_config_wins_over_the_variable(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_ENV", "production")
    config = ChannelConfig.development(SECRET)
    for reg in (
        Channel.boot(config=config).registry,
        create_channel(config=config)[0],
        ActionRegistry.from_config(config),
    ):
        assert reg.config.environment == "development"


def test_from_env_reads_it(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_SECRET", SECRET)
    for name in ("production", "development"):
        monkeypatch.setenv("UX_CHANNEL_ENV", name)
        assert ChannelConfig.from_env().environment == name


@pytest.mark.parametrize("args, variable, environment", [
    ([], "production", "production"), ([], None, "development"),
    (["--env", "development"], "production", "development"),
])
def test_the_doctor_command(monkeypatch, capsys, args, variable, environment):
    monkeypatch.delenv("UX_CHANNEL_ENV", raising=False)
    if variable:
        monkeypatch.setenv("UX_CHANNEL_ENV", variable)
    main(["doctor", "--secret", SECRET, "--allow-memory", *args])
    out = capsys.readouterr().out
    assert json.loads(out[out.index("{"):])["environment"] == environment