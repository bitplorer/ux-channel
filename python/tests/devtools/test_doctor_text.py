"""What the doctor says fits what it found, and every file it names exists (#293)."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

import ux_channel
from ux_channel import Channel, ChannelConfig
from ux_channel.devtools.doctor import CHECKLIST, production_go_nogo

REPO = Path(__file__).resolve().parents[3]
STATIC = Path(ux_channel.__file__).parent / "static"
GOOD = replace(
    ChannelConfig.production("test-only-0123456789-abcdefghijklm", redis_url="redis://cache/0"),
    morph_html_policy="strict",
    mount_agent_mcp=True,
    agent_token="t" * 32,
    trace_capture_payloads=False,
)
NO_REDIS = replace(GOOD, redis_url=None)
BAD = replace(
    NO_REDIS,
    secret="s" * 7,
    require_cap=False,
    require_channel_header=False,
    allow_memory_stores=True,
    morph_html_policy="off",
    agent_token=None,
    push_open=True,
    trace_enabled=True,
    trace_capture_payloads=True,
)


def _texts(config):
    return {c["name"]: (c["ok"], c["detail"]) for c in production_go_nogo(config)["checks"]}


@pytest.fixture(autouse=True)
def no_redis_variable(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)


def test_a_row_that_passes_never_has_the_text_of_the_failure(monkeypatch):
    passed, bad, no_redis = _texts(GOOD), _texts(BAD), _texts(NO_REDIS)
    monkeypatch.setattr("ux_channel.cek.config.cek_available", lambda: False)
    failed = bad | {"redis_or_opt_in": no_redis["redis_or_opt_in"], "cek_extra": _texts(BAD)["cek_extra"]}
    assert list(passed) == list(failed) == list(CHECKLIST)
    assert [name for name, (ok, _) in passed.items() if not ok] == []
    assert [name for name, (ok, _) in failed.items() if ok] == []
    assert [name for name in CHECKLIST if passed[name][1] == failed[name][1]] == []


def test_a_development_secret_that_is_long_enough_is_not_called_too_short():
    config = ChannelConfig.development("test-only-0123456789-abcdefghijklm")
    ok, text = _texts(config)["secret_length"]
    assert ok and "too short" not in text
    ok, text = _texts(replace(config, secret="s" * 7))["secret_length"]
    assert not ok and "too short" in text


def _strings(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


@pytest.mark.parametrize("make", [ChannelConfig.development, ChannelConfig.production])
def test_every_file_the_doctor_names_exists(make):
    report = Channel.boot(config=make("test-only-0123456789-abcdefghijklm", allow_memory_stores=True)).doctor()
    text = "\n".join(_strings(report))
    paths = re.findall(r"[\w@./-]+(?:\.md\b|/\*)", text)
    assert len(paths) >= 3
    assert [p for p in paths if not list(REPO.glob(p))] == []
    # Ours start with ux-. An app's bridge packages, such as chart.js, are in the report too.
    scripts = re.findall(r"\bux-[\w-]+\.js\b", text)
    assert scripts and [s for s in scripts if not (STATIC / s).is_file()] == []
