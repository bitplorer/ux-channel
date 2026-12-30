"""A setting somebody writes counts, or is refused; it is never overwritten (#291)."""

from __future__ import annotations

import os
import warnings
from dataclasses import fields

import pytest

from ux_channel import Channel
from ux_channel.devtools.trace import ChannelTracer, get_tracer, set_tracer
from ux_channel.host.config import ChannelConfig
from ux_channel.protocol.types import Result

SECRET = "test-only-0123456789-abcdefghijklm"
FACTORIES = {"production": ChannelConfig.production, "development": ChannelConfig.development}

# What a factory takes by itself, or what is refused on its own.
_OTHER = {
    "secret": None,
    "environment": None,
    "path": "/live",
    "agent_token": None,  # needs agent_principal
    "agent_principal": object(),
    "previous_secrets": None,  # needs cek=off
    "wire_engine": "stdlib",
    "sfu_provider": "livekit",
    "cek": "off",
    "observe": "otel",
    "morph_html_policy": "strict",
    "trace_sample_rate": 0.5,
    "min_client_version": "1",
}
_REFUSED = {
    ("production", "push_open"),
    ("production", "mount_agent_mcp"),
    ("development", "trace_enabled"),  # off, next to observe="otel"
}


def _other_value(name, now):
    """A value that is not the one the factory gives."""
    if name in _OTHER:
        return _OTHER[name]
    if isinstance(now, bool):
        return not now
    if isinstance(now, (int, float)):
        return now + 100_000
    return ("x",) if isinstance(now, tuple) else "x"


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    for name in list(os.environ):
        if name.startswith("UX_CHANNEL_") or name == "REDIS_URL":
            monkeypatch.delenv(name)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        yield


@pytest.mark.parametrize("environment", FACTORIES)
@pytest.mark.parametrize("name", [f.name for f in fields(ChannelConfig)])
def test_a_written_setting_is_the_one_that_counts(environment, name):
    make = FACTORIES[environment]
    value = _other_value(name, getattr(make(SECRET), name))
    if value is None or (environment, name) in _REFUSED:
        pytest.skip("has a rule of its own")
    # With the settings that others are derived from.
    given = {"allowed_origins": ("https://a.example",), "observe": "otel", name: value}
    assert getattr(make(SECRET, **given), name) == value


@pytest.mark.parametrize("observe", ["off", "dev", "otel"])
@pytest.mark.parametrize("written", [True, False])
@pytest.mark.parametrize("flag", ["trace_enabled", "trace_http"])
def test_a_written_trace_flag_wins_over_observe(observe, written, flag):
    if observe == "otel" and flag == "trace_enabled" and not written:
        pytest.skip("refused")
    config = ChannelConfig.development(SECRET, observe=observe, **{flag: written})
    other = {"trace_enabled", "trace_http"} - {flag}
    assert getattr(config, flag) is written
    assert getattr(config, other.pop()) is (observe != "off")


def test_dev_tracing_in_production_says_what_to_set():
    with pytest.raises(ValueError, match="observe.*trace_enabled"):
        ChannelConfig.production(SECRET, observe="dev")


def test_the_export_in_production_has_something_to_export():
    config = ChannelConfig.production(SECRET, observe="otel")
    assert (config.trace_enabled, config.trace_capture_payloads, config.trace_http) == (True, False, False)
    assert ChannelConfig.production(SECRET, observe="otel", trace_capture_payloads=True).trace_capture_payloads


@pytest.fixture
def exported(monkeypatch):
    """A production Channel that exports, and every frame its exporter gets."""
    # The exporter itself is global to the process.
    monkeypatch.setattr("ux_channel.host.factory._export_to_otel", lambda: None)
    before = get_tracer()
    set_tracer(ChannelTracer())
    try:
        config = ChannelConfig.production(SECRET, observe="otel", allow_memory_stores=True, trace_http=True, trace_token="t")
        ch, frames = Channel.boot(config=config), []
        get_tracer().subscribe(frames.append)
        yield ch, frames
    finally:
        set_tracer(before)


@pytest.mark.parametrize(
    "op",
    [
        {"op": "toast", "message": "marker"},
        {"op": "navigate", "href": "/notes?q=marker"},
        {"op": "push_url", "href": "/notes?q=marker"},
        {"op": "morph", "target": "#marker", "html": "<p>marker</p>"},
        {"op": "swap", "target": "#marker", "html": "<p>marker</p>"},
        {"op": "bridge.call", "id": "marker", "package": "marker", "method": "marker"},
    ],
    ids=lambda op: op["op"],
)
def test_the_export_in_production_has_no_text_of_an_answer(exported, op):
    ch, frames = exported
    get_tracer().record_result_ops(Result.success(op), request_id="r1", action="note.save")
    (frame,) = frames
    assert (frame.summary, frame.action, frame.request_id) == (f"op[0] {op['op']}", "note.save", "r1")
    assert "marker" not in str(frame.to_dict())


def test_the_export_in_production_has_no_text_of_a_call(exported):
    ch, frames = exported

    @ch.on("note.save")
    def save(note: str):
        return Result.success({"op": "toast", "message": note})

    cap = ch.mint("note.save", {"note": "marker"})
    call = {"args": {"note": "marker"}, "cap": cap, "target": "#marker", "idempotency_key": "marker"}
    assert ch.registry.dispatch({"action": "note.save", "request_id": "r1", **call}).ok
    assert {(f.action, f.request_id) for f in frames} == {("note.save", "r1")}
    ch.registry.dispatch({"action": "note.save", **call, "args": {"note": "marker 2"}})
    assert "marker" not in str([f.to_dict() for f in frames])


def _post(ch, path, body):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    Channel.boot(app, config=ch.config)
    return TestClient(app).post(
        f"/ux-channel/{path}", json=body, headers={"X-Channel": "1", "Authorization": "Bearer t"}
    )


@pytest.mark.parametrize("action", ["the marker", "marker" * 100])
@pytest.mark.parametrize("request_id", ["a marker", {"a": "marker"}])
def test_the_export_in_production_has_no_text_in_place_of_a_name(exported, action, request_id):
    ch, frames = exported
    assert _post(ch, "action", {"action": action, "request_id": request_id}).status_code == 400
    assert [f.summary for f in frames] == ["POST action ?", "result ok=False ops=0"]
    assert {f.action for f in frames} == {"?"}
    assert "marker" not in str([f.request_id for f in frames])


def test_the_export_in_production_has_no_text_of_a_browser_frame(exported):
    ch, frames = exported
    sent = {"kind": "a marker", "summary": "marker", "detail": {"a": "marker"}, "trace_id": "a marker"}
    assert _post(ch, "trace/client", {"frames": [sent]}).json() == {"ok": True, "ingested": 1}
    assert [f.summary for f in frames] == ["client event"]
    assert "marker" not in str(frames[0].to_dict())


@pytest.mark.parametrize("environment", FACTORIES)
def test_an_export_without_tracing_is_refused(environment):
    with pytest.raises(ValueError, match="observe.*trace_enabled"):
        FACTORIES[environment](SECRET, observe="otel", trace_enabled=False)


@pytest.mark.parametrize(
    ("written", "same"),
    [
        ({"cek": " Require "}, {"cek": "require"}),
        ({"cek": None}, {"cek": "require"}),
        ({"morph_html_policy": None}, {"morph_html_policy": "strict"}),
        ({"observe": " OTEL "}, {"observe": "otel"}),
        ({"observe": None}, {"observe": "off"}),
    ],
)
def test_two_ways_to_write_a_value_are_one_setting(written, same):
    assert ChannelConfig(SECRET, **written) == ChannelConfig(SECRET, **same)


def _environment(monkeypatch, **values):
    for name, value in values.items():
        monkeypatch.setenv(f"UX_CHANNEL_{name}", value)
    return ChannelConfig.from_env()


@pytest.mark.parametrize("environment", FACTORIES)
def test_an_environment_that_sets_nothing_gives_the_defaults(monkeypatch, environment):
    config = _environment(monkeypatch, SECRET=SECRET, ENV=environment)
    assert config == FACTORIES[environment](SECRET)


def test_redirects_stay_on_the_allowed_origins(monkeypatch):
    config = _environment(monkeypatch, SECRET=SECRET, ALLOWED_ORIGINS="https://a.example, https://b.example")
    assert config.navigate_allowed_hosts == ("a.example", "b.example")


VARIABLES = {
    "REQUIRE_CAP": ("0", "require_cap", False),
    "MAX_CAP_AGE": ("61", "max_cap_age", 61),
    "MAX_HTML_BYTES": ("5000", "max_html_bytes", 5000),
    "MAX_OPS": ("7", "max_ops", 7),
    "MAX_RESULT_BYTES": ("5000", "max_result_bytes", 5000),
    "MAX_REQUEST_BYTES": ("5000", "max_request_bytes", 5000),
    "MAX_UPLOADS": ("3", "max_uploads", 3),
    "MAX_UPLOADS_PER_VISITOR": ("1", "max_uploads_per_visitor", 1),
    "UPLOAD_MIN_BYTES_PER_S": ("9000", "upload_min_bytes_per_s", 9000),
    "ACTION_TIMEOUT_S": ("0", "action_timeout_s", 0.0),
    "PATH": ("/live", "path", "/live"),
    "ALLOWED_ORIGINS": ("https://a.example", "allowed_origins", ("https://a.example",)),
    "RATE_LIMIT_PER_MINUTE": ("90000", "rate_limit_per_minute", 90000),
    "RATE_LIMIT_BURST": ("70", "rate_limit_burst", 70),
    "ADDRESS_LIMIT_PER_MINUTE": ("90000", "address_limit_per_minute", 90000),
    "ADDRESS_LIMIT_BURST": ("700", "address_limit_burst", 700),
    "TRACE": ("0", "trace_enabled", False),
    "TRACE_HTTP": ("0", "trace_http", False),
    "TRACE_PAYLOADS": ("0", "trace_capture_payloads", False),
    "TRACE_TOKEN": ("t", "trace_token", "t"),
    "TRACE_SAMPLE": ("0", "trace_sample_rate", 0.0),
    "AGENT_ROOMS": ("desk, pos", "agent_rooms", ("desk", "pos")),
    "MCP_VERTICALS": ("a", "mcp_verticals", ("a",)),
    "MCP_SESSION_TTL_S": ("60", "mcp_session_ttl_s", 60),
    "SESSION_TTL_S": ("60", "session_ttl_s", 60),
    "MCP_RESOURCE_REGIONS": ("a", "mcp_resource_regions", ("a",)),
    "AGENT_CONFIRM": ("c", "agent_confirmation_secret", "c"),
    "REQUIRE_CHANNEL_HEADER": ("0", "require_channel_header", False),
    "MIN_CLIENT_VERSION": ("1", "min_client_version", "1"),
    "PUSH_TOKEN": ("t", "push_token", "t"),
    "PUSH_REQUIRE_AUTH": ("1", "push_require_auth", True),
    "PUSH_PUBLIC_PREFIXES": ("news.", "push_public_prefixes", ("news.",)),
    "PUSH_ALLOW_PUBLIC": ("0", "push_allow_public", False),
    "PUSH_TICKET_MAX_AGE": ("60", "push_ticket_max_age", 60),
    "PUSH_TOPIC_MAX_LEN": ("60", "push_topic_max_len", 60),
    "WS_ENABLED": ("0", "ws_enabled", False),
    "WS_ALLOW_ACTIONS": ("0", "ws_allow_actions", False),
    "WS_REQUIRE_ORIGIN": ("1", "ws_require_origin", True),
    "WS_MAX_SUBSCRIPTIONS": ("5", "ws_max_subscriptions", 5),
    "WS_MAX_MESSAGE_BYTES": ("5000", "ws_max_message_bytes", 5000),
    "WS_CONNECT_PER_MINUTE": ("5", "ws_connect_per_minute", 5),
    "WS_MESSAGES_PER_MINUTE": ("5", "ws_messages_per_minute", 5),
    "NAVIGATE_ALLOWED_HOSTS": ("A.example", "navigate_allowed_hosts", ("a.example",)),
    "TENANT_TOPIC_PREFIX": ("t.", "tenant_topic_prefix", "t."),
    "ALLOW_MEMORY_STORES": ("0", "allow_memory_stores", False),
    "REDIS_URL": ("redis://cache/0", "redis_url", "redis://cache/0"),
    "REDIS_PREFIX": ("shop", "redis_prefix", "shop"),
    "OBSERVE": ("otel", "observe", "otel"),
    "CEK": ("off", "cek", "off"),
    "MORPH_HTML_POLICY": ("strict", "morph_html_policy", "strict"),
    "HEALTH_LIST_ACTIONS": ("0", "health_list_actions", False),
}


@pytest.mark.parametrize("secret", [SECRET, ""], ids=["secret", "no secret"])
@pytest.mark.parametrize("name", VARIABLES)
def test_every_variable_counts_in_development(monkeypatch, name, secret):
    raw, field, value = VARIABLES[name]
    config = _environment(monkeypatch, SECRET=secret, ENV="development", **{name: raw})
    assert getattr(config, field) == value


@pytest.mark.parametrize(
    ("raw", "value"), [("1", True), ("Yes", True), ("on", True), ("0", False), ("False", False), ("off", False)]
)
def test_a_switch_reads_the_usual_words(monkeypatch, raw, value):
    config = _environment(monkeypatch, SECRET=SECRET, TRACE=raw, REQUIRE_CAP=raw)
    assert (config.trace_enabled, config.require_cap) == (value, value)


@pytest.mark.parametrize("name", ["TRACE", "REQUIRE_CAP", "MAX_CAP_AGE", "TRACE_SAMPLE"])
def test_a_value_nobody_can_read_names_its_variable(monkeypatch, name):
    with pytest.raises(ValueError, match=f"UX_CHANNEL_{name}: "):
        _environment(monkeypatch, SECRET=SECRET, **{name: "maybe"})


@pytest.mark.parametrize("value", ["1", "0"])
@pytest.mark.parametrize("env", ["development", "production"])
def test_the_removed_variable_is_refused(monkeypatch, env, value):
    with pytest.raises(ValueError, match="UX_CHANNEL_EXPOSE_ERRORS was removed"):
        _environment(monkeypatch, SECRET=SECRET, ENV=env, EXPOSE_ERRORS=value)


def test_agent_scopes_need_the_agent(monkeypatch):
    with pytest.raises(ValueError, match="UX_CHANNEL_AGENT_SCOPES: needs UX_CHANNEL_AGENT_ID"):
        _environment(monkeypatch, SECRET=SECRET, AGENT_SCOPES="pos")
    config = _environment(monkeypatch, AGENT_ID="bot")
    assert (config.agent_principal.id, config.agent_principal.scopes) == ("bot", ("pos",))


def test_an_empty_variable_is_not_set(monkeypatch):
    config = _environment(monkeypatch, SECRET=SECRET, MAX_CAP_AGE="", TRACE="", ALLOWED_ORIGINS="", OBSERVE="")
    assert config == ChannelConfig.production(SECRET)
