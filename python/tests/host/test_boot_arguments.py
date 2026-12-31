"""Every argument of Channel works or raises; none is dropped."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.applications import Starlette

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi import fastapi as fastapi_host
from ux_channel.asgi import starlette as starlette_host
from ux_channel.host.registry import ActionRegistry
from ux_channel.host.stores import FileStateStore, MemoryStateStore
from ux_channel.redis_extra import RedisStateStore

SECRET = "test-secret-key-32chars-minimum!!"
apps = pytest.mark.parametrize("app_type", [FastAPI, Starlette])


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("REDIS_URL", "UX_CHANNEL_SECRET", "UX_CHANNEL_STATE_FILE", "UXCOMPOSE_STATE_STORE"):
        monkeypatch.delenv(name, raising=False)


def _cfg(**kw) -> ChannelConfig:
    kw = {"address_limit_per_minute": 1, "address_limit_burst": 1, **kw}
    return ChannelConfig.development(secret=SECRET, enforce_same_origin=False, **kw)


def _second_client_status(app) -> int:
    """Use up the IP limit of one forwarded client, then post as another."""
    client = TestClient(app)
    statuses = [
        client.post("/ux-channel/action", json={}, headers={"x-forwarded-for": ip}).status_code
        for ip in ("203.0.113.1", "203.0.113.1", "203.0.113.2")
    ]
    assert statuses[0] != 429 and statuses[1] == 429
    return statuses[2]


@apps
def test_trusted_proxy_reaches_the_mount(app_type):
    app = app_type()
    with pytest.warns(UserWarning, match="X-Forwarded-For"):
        Channel(app, config=_cfg(), trusted_proxy=True)
    assert _second_client_status(app) != 429


@apps
def test_forwarded_client_is_ignored_by_default(app_type):
    app = app_type()
    Channel(app, config=_cfg())
    assert _second_client_status(app) == 429


@pytest.mark.parametrize("mcp", [True, False])
def test_the_config_and_static_path_reach_the_mount(mcp):
    app = FastAPI()
    Channel(app, config=_cfg(mount_agent_mcp=mcp), static_path="/files")
    client = TestClient(app)
    assert client.get("/ux-channel/mcp/tools").status_code == (401 if mcp else 404)  # 401: needs a token
    assert client.get("/files/ux-channel.js").status_code == 200


@pytest.mark.parametrize("option", ["trusted_proxy", "static_path"])
def test_mount_option_without_an_app_raises(option):
    with pytest.raises(TypeError, match=f"{option}: needs an app"):
        Channel(config=_cfg(), **{option: True})


def test_option_the_host_does_not_take_raises():
    with pytest.raises(TypeError, match="static_path"):
        Channel(Starlette(), config=_cfg(), static_path="/files")


@pytest.mark.parametrize("option", ["path", "environment", "require_cap", "redis_url", "max_ops", "host", "no_such_option"])
def test_what_belongs_on_the_config_raises(option):
    with pytest.raises(TypeError, match=option):
        Channel(secret=SECRET, **{option: 7})


@pytest.mark.parametrize("wrong", [ActionRegistry(SECRET), SECRET, object()], ids=["registry", "secret", "object"])
def test_something_else_than_an_app_raises(wrong):
    with pytest.raises(TypeError, match=r"FastAPI or Starlette app, not \w+\..*from_registry") as err:
        Channel(wrong)
    assert SECRET not in str(err.value)


def test_secret_next_to_a_config_raises():
    with pytest.raises(ValueError, match="secret=: config= has one") as err:
        Channel(config=_cfg(), secret=SECRET)
    assert SECRET not in str(err.value)


@pytest.mark.parametrize("more", [{}, {"config": _cfg()}])
def test_an_empty_secret_raises(more):
    with pytest.raises(ValueError, match="secret is empty"):
        Channel(secret="", **more)


def test_the_stores_and_the_resolver_are_used():
    def resolver(_request):
        return None

    nonces, keys, state = object(), object(), {}
    ch = Channel(config=_cfg(cek="off"), nonce_store=nonces, idempotency_store=keys, state=state, auth_resolver=resolver)
    reg = ch.registry
    assert (reg.nonce_store, reg.idempotency_store, reg.auth_resolver) == (nonces, keys, resolver)
    assert ch.state is state


@pytest.mark.parametrize("environment", ["development", "production"])
def test_without_a_config_the_variables_count(monkeypatch, environment):
    given = {"ENV": environment, "PATH": "/x", "MAX_OPS": "7", "REQUIRE_CAP": "0", "ALLOW_MEMORY_STORES": "1"}
    for name, value in given.items():
        monkeypatch.setenv(f"UX_CHANNEL_{name}", value)
    ch = Channel(secret=SECRET)
    cfg = ch.config
    assert (cfg.environment, cfg.path, cfg.max_ops, cfg.require_cap) == (environment, "/x", 7, False)
    assert (cfg.secret, ch.path) == (SECRET, "/x")
    monkeypatch.setenv("UX_CHANNEL_SECRET", "another-secret-key-32chars-minimum!!")
    assert Channel().config.secret == "another-secret-key-32chars-minimum!!"
    assert Channel(config=_cfg()).config.path == "/ux-channel"  # a config wins over them


def test_production_without_a_secret_raises(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_ENV", "production")
    with pytest.raises(ValueError, match="UX_CHANNEL_SECRET"):
        Channel()


@pytest.mark.parametrize("where", ["variable", "config", "config wins"])
def test_the_state_file(monkeypatch, tmp_path, where):
    file, other = tmp_path / "state.sqlite", tmp_path / "other.sqlite"
    if where != "config":
        monkeypatch.setenv("UX_CHANNEL_STATE_FILE", str(file if where == "variable" else other))
    ch = Channel(config=_cfg(state_file=None if where == "variable" else str(file)))
    try:
        assert isinstance(ch.state, FileStateStore)
        assert file.exists() and not other.exists()
    finally:
        ch.state.close()


REDIS = "redis://127.0.0.1:6390/3"  # never connected


def _both_variables(monkeypatch, tmp_path):
    monkeypatch.setenv("REDIS_URL", REDIS)
    monkeypatch.setenv("UX_CHANNEL_STATE_FILE", str(tmp_path / "variable.sqlite"))


def test_the_store_named_in_the_code_wins_over_the_environment(monkeypatch, tmp_path):
    _both_variables(monkeypatch, tmp_path)
    ch = Channel(config=_cfg(state_file=str(tmp_path / "state.sqlite")))
    try:
        assert isinstance(ch.state, FileStateStore) and (tmp_path / "state.sqlite").exists()
        assert ch.registry.redis_url == REDIS  # used Caps and all the rest: the code names nothing else for them
    finally:
        ch.state.close()
    ch = Channel(config=_cfg(redis_url="redis://127.0.0.1:6391/0"))
    assert isinstance(ch.state, RedisStateStore) and ch.registry.redis_url.endswith(":6391/0")
    ch = Channel(config=_cfg(redis_url="", state_file=""))
    assert isinstance(ch.state, MemoryStateStore) and ch.registry.redis_url is None
    assert not (tmp_path / "variable.sqlite").exists()


@pytest.mark.parametrize("start", ["config", "variables"])
def test_state_wins_over_both_variables(monkeypatch, tmp_path, start):
    _both_variables(monkeypatch, tmp_path)
    monkeypatch.setenv("UX_CHANNEL_ENV", "development")
    mine = MemoryStateStore()
    ch = Channel(config=_cfg() if start == "config" else None, state=mine)
    assert ch.state is mine and ch.registry.redis_url == REDIS


def test_state_and_a_state_file_in_the_code_raise(tmp_path):
    with pytest.raises(ValueError, match="state= and state_file.*both"):
        Channel(config=_cfg(state_file=str(tmp_path / "state.sqlite")), state=MemoryStateStore())
    Channel(config=_cfg(redis_url=REDIS), state=MemoryStateStore())


@pytest.mark.parametrize("start", ["config", "variables", "variables next to a config"])
def test_two_stores_named_in_one_place_raise(monkeypatch, tmp_path, start):
    if start == "config":
        with pytest.raises(ValueError, match="redis_url.*state_file.*both"):
            _cfg(redis_url=REDIS, state_file=str(tmp_path / "state.sqlite"))
        return
    _both_variables(monkeypatch, tmp_path)
    monkeypatch.setenv("UX_CHANNEL_ENV", "development")
    with pytest.raises(ValueError, match="REDIS_URL.*UX_CHANNEL_STATE_FILE.*both"):
        Channel(config=_cfg() if start.endswith("config") else None)


def test_from_registry_takes_no_state_file(tmp_path):
    config = _cfg(state_file=str(tmp_path / "state.sqlite"))
    for state in (None, MemoryStateStore()):
        with pytest.raises(ValueError, match="from_registry does not open it"):
            Channel.from_registry(ActionRegistry.from_config(config), state=state)


def test_the_old_name_of_the_state_file_raises(monkeypatch):
    monkeypatch.setenv("UXCOMPOSE_STATE_STORE", "state.sqlite")
    with pytest.raises(ValueError, match="UX_CHANNEL_STATE_FILE"):
        Channel(config=_cfg())


BAD_ENVIRONMENTS = ["Production", "prod", "staging", ""]


@pytest.mark.parametrize("name", BAD_ENVIRONMENTS)
def test_no_config_has_an_unknown_environment(name):
    with pytest.raises(ValueError, match="environment must be"):
        ChannelConfig(secret=SECRET, environment=name)
    with pytest.raises(ValueError, match="environment must be"):
        dataclasses.replace(_cfg(), environment=name)


def test_starlette_refuses_a_config_with_mcp_routes():
    with pytest.raises(TypeError, match="mount_agent_mcp"):
        Channel(Starlette(), config=_cfg(mount_agent_mcp=True))


@pytest.mark.parametrize("name", ["prod", "staging", "dev"])
def test_an_unknown_environment_variable_raises(monkeypatch, name):
    monkeypatch.setenv("UX_CHANNEL_SECRET", SECRET)
    monkeypatch.setenv("UX_CHANNEL_ENV", name)
    with pytest.raises(ValueError, match="environment must be"):
        ChannelConfig.from_env()


@pytest.mark.parametrize("name", ["", "production", "PRODUCTION"])
def test_the_environment_variable_defaults_to_strict_production(monkeypatch, name):
    monkeypatch.setenv("UX_CHANNEL_SECRET", SECRET)
    monkeypatch.setenv("UX_CHANNEL_ENV", name)
    cfg = ChannelConfig.from_env()
    assert (cfg.environment, cfg.push_require_auth, cfg.ws_require_origin) == (
        "production", True, True
    )


@pytest.mark.parametrize("mount, app_type", [
    (fastapi_host.mount_channel, FastAPI), (starlette_host.mount_channel, Starlette),
])
def test_mount_channel_path_and_config_must_agree(mount, app_type):
    cfg = _cfg(path="/x")
    reg = Channel(config=cfg).registry
    with pytest.raises(ValueError, match="path"):
        mount(app_type(), reg, path="/other", config=cfg)
    for given in ({}, {"path": "/x/"}):
        app = app_type()
        mount(app, reg, config=cfg, **given)
        assert TestClient(app).get("/x/health").status_code == 200


@apps
def test_a_start_that_fails_adds_no_routes(app_type):
    app = app_type()
    before, lifespan = list(app.routes), app.router.lifespan_context
    with pytest.raises(ModuleNotFoundError):
        Channel(app, config=_cfg(regions="no_such_package"))
    assert (app.routes, app.router.lifespan_context) == (before, lifespan)
    ch = Channel(app, config=_cfg())
    assert app.state.ux_channel_registry is ch.registry


def test_a_mount_with_a_wrong_path_adds_no_routes():
    app = FastAPI()
    before, lifespan = list(app.routes), app.router.lifespan_context
    with pytest.raises(AssertionError):
        Channel(app, config=_cfg(), static_path="files")
    assert (app.routes, app.router.lifespan_context) == (before, lifespan)


@apps
def test_two_channels_of_one_app_need_two_paths(app_type):
    app = app_type()
    Channel(app, config=_cfg())
    before = list(app.routes)
    with pytest.raises(ValueError, match="another Channel answers at /ux-channel"):
        Channel(app, config=_cfg())
    assert app.routes == before
    Channel(app, config=_cfg(path="/second"))
    assert TestClient(app).get("/second/health").status_code == 200
