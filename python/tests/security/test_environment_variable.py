"""UX_CHANNEL_ENV counts in every way to build a Channel; what the code says wins."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI

from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.cli import main
from ux_channel.host.registry import ActionRegistry

SECRET = "Zr8-kQ2vX_1mB7tLw5cN9pYd3hJf6gSA"
WAYS = {
    "with an app": lambda: Channel(FastAPI(), secret=SECRET).config,
    "without an app": lambda: Channel(secret=SECRET).config,
}
every_way = pytest.mark.parametrize("build", WAYS.values(), ids=WAYS)


@pytest.fixture(autouse=True)
def _memory(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_ALLOW_MEMORY_STORES", "1")


@every_way
def test_the_variable_starts_production(monkeypatch, build):
    monkeypatch.setenv("UX_CHANNEL_ENV", "Production")
    config = build()
    assert config.environment == "production"
    assert config.require_channel_header


@every_way
def test_the_log_says_so_when_nobody_chose_development(monkeypatch, caplog, build):
    monkeypatch.delenv("UX_CHANNEL_ENV", raising=False)
    build()
    assert caplog.records[0].getMessage() == "environment is development: set UX_CHANNEL_ENV=production on a public server"
    assert caplog.text.count("UX_CHANNEL_ENV") == 1
    caplog.clear()
    monkeypatch.setenv("UX_CHANNEL_ENV", "development")
    build()
    assert "UX_CHANNEL_ENV" not in caplog.text


@every_way
def test_a_misspelt_variable_raises(monkeypatch, build):
    monkeypatch.setenv("UX_CHANNEL_ENV", "prod")
    with pytest.raises(ValueError, match="environment must be"):
        build()


def test_a_config_wins_over_the_variable(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_ENV", "production")
    config = ChannelConfig.development(SECRET)
    for reg in (
        Channel(config=config).registry,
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