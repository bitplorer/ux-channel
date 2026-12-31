"""Every argument of Channel.boot / create_channel works or raises; none is dropped."""

from __future__ import annotations

import dataclasses

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.applications import Starlette

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi import fastapi as fastapi_host
from ux_channel.asgi import starlette as starlette_host
from ux_channel.host.factory import create_channel

SECRET = "test-secret-key-32chars-minimum!!"


def _cfg(**kw) -> ChannelConfig:
    kw = {"address_limit_per_minute": 1, "address_limit_burst": 1, **kw}
    return ChannelConfig.development(secret=SECRET, enforce_same_origin=False, **kw)


def _boot(app, **kw):
    return Channel.boot(app, **kw).registry


def _create(app, **kw):
    return create_channel(app=app, **kw)[0]


both = pytest.mark.parametrize("boot", [_boot, _create], ids=["boot", "create_channel"])


def _second_client_status(app) -> int:
    """Use up the IP limit of one forwarded client, then post as another."""
    client = TestClient(app)
    statuses = [
        client.post("/ux-channel/action", json={}, headers={"x-forwarded-for": ip}).status_code
        for ip in ("203.0.113.1", "203.0.113.1", "203.0.113.2")
    ]
    assert statuses[0] != 429 and statuses[1] == 429
    return statuses[2]


@both
@pytest.mark.parametrize("host, app_type", [("fastapi", FastAPI), ("starlette", Starlette)])
def test_trusted_proxy_reaches_the_mount(boot, host, app_type):
    app = app_type()
    boot(app, config=_cfg(), host=host, trusted_proxy=True)
    assert _second_client_status(app) != 429


def test_forwarded_client_is_ignored_by_default():
    app = FastAPI()
    _boot(app, config=_cfg())
    assert _second_client_status(app) == 429


@both
@pytest.mark.parametrize("host, app_type", [("fastapi", FastAPI), ("starlette", Starlette)])
def test_trusted_proxy_warns_at_boot(boot, host, app_type):
    with pytest.warns(UserWarning, match="X-Forwarded-For"):
        boot(app_type(), config=_cfg(), host=host, trusted_proxy=True)


@both
@pytest.mark.parametrize("given, configured, mounted", [
    (None, True, True), (False, True, False), (True, False, True), (None, False, False),
])
def test_mount_agent_mcp_wins_over_the_config_when_given(boot, given, configured, mounted):
    app = FastAPI()
    boot(app, config=_cfg(mount_agent_mcp=configured), mount_agent_mcp=given)
    assert (TestClient(app).get("/ux-channel/mcp/tools").status_code != 404) is mounted


@both
def test_other_mount_options_reach_the_mount(boot):
    app = FastAPI()
    boot(app, config=_cfg(), mount_agent_mcp=True, static_path="/files")
    client = TestClient(app)
    assert client.get("/ux-channel/mcp/tools").status_code == 401  # mounted, needs a token
    assert client.get("/files/ux-channel.js").status_code == 200


@both
@pytest.mark.parametrize("option", ["trusted_proxy", "static_path", "mount_agent_mcp"])
def test_mount_option_without_an_app_raises(boot, option):
    with pytest.raises(TypeError, match=option):
        boot(None, config=_cfg(), **{option: True})


@both
def test_option_the_host_does_not_take_raises(boot):
    with pytest.raises(TypeError, match="static_path"):
        boot(Starlette(), config=_cfg(), host="starlette", static_path="/files")


@both
@pytest.mark.parametrize("option", ["require_principal", "max_ops", "no_such_option"])
def test_config_field_next_to_a_config_raises(boot, option):
    with pytest.raises(TypeError, match=option):
        boot(None, config=_cfg(), **{option: 7})


@both
def test_production_without_config_uses_config_fields(boot):
    base = {"secret": SECRET, "environment": "production", "allow_memory_stores": True}
    reg = boot(None, **base, max_ops=7, require_principal=True)
    assert (reg.max_ops, reg.require_principal) == (7, True)
    with pytest.raises(TypeError, match="no_such_option"):
        boot(None, **base, no_such_option=1)


@both
@pytest.mark.parametrize(
    "option, value",
    [
        ("path", "/other"),
        ("environment", "production"),
        ("require_cap", False),
        ("secret", "another-secret-key-32chars-minimum!!"),
    ],
)
def test_argument_that_contradicts_config_raises(boot, option, value):
    with pytest.raises(ValueError, match=option) as err:
        boot(None, config=_cfg(), **{option: value})
    assert SECRET not in str(err.value) and str(value) not in str(err.value).split()


@both
def test_argument_that_repeats_config_is_fine(boot):
    reg = boot(None, config=_cfg(path="/x"), secret=SECRET, path="/x/", require_cap=True)
    assert reg.config.path == "/x"


@both
def test_auth_resolver_works_in_production_without_config(boot):
    def resolver(_request):
        return None

    reg = boot(
        None,
        secret=SECRET,
        environment="production",
        allow_memory_stores=True,
        auth_resolver=resolver,
    )
    assert reg.auth_resolver is resolver


@both
@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize("more", [{}, {"environment": "production", "allow_memory_stores": True}, {"config": _cfg()}])
def test_the_removed_expose_internal_errors_raises(boot, more, value):
    with pytest.raises(TypeError, match="expose_internal_errors"):
        boot(None, secret=SECRET, expose_internal_errors=value, **more)


def test_boot_without_secret_uses_path_and_require_cap():
    ch = Channel.boot(path="/x", require_cap=False)
    assert ch.path == "/x"
    assert ch.config.require_cap is False


def test_boot_without_a_config_takes_config_fields():
    ch = Channel.boot(secret=SECRET, action_timeout_s=5.0, max_ops=5)
    assert (ch.registry.action_timeout_s, ch.registry.max_ops) == (5.0, 5)
    with pytest.raises(TypeError, match="no_such_option: unknown option"):
        Channel.boot(secret=SECRET, no_such_option=1)


@both
@pytest.mark.parametrize("more", [{}, {"environment": "production"}, {"config": True}])
def test_an_empty_secret_raises(boot, more):
    more = {**more, "config": _cfg()} if "config" in more else more
    with pytest.raises(ValueError, match="secret is empty"):
        boot(None, secret="", **more)


BAD_ENVIRONMENTS = ["Production", "prod", "staging", ""]


@both
@pytest.mark.parametrize("name", BAD_ENVIRONMENTS)
def test_an_unknown_environment_raises(boot, name):
    with pytest.raises(ValueError, match="environment must be"):
        boot(None, secret=SECRET, environment=name)


@pytest.mark.parametrize("name", BAD_ENVIRONMENTS)
def test_no_config_has_an_unknown_environment(name):
    with pytest.raises(ValueError, match="environment must be"):
        ChannelConfig(secret=SECRET, environment=name)
    with pytest.raises(ValueError, match="environment must be"):
        dataclasses.replace(_cfg(), environment=name)


@both
def test_starlette_refuses_a_config_with_mcp_routes(boot):
    with pytest.raises(TypeError, match="mount_agent_mcp"):
        boot(Starlette(), config=_cfg(mount_agent_mcp=True), host="starlette")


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
    reg = create_channel(config=cfg)[0]
    with pytest.raises(ValueError, match="path"):
        mount(app_type(), reg, path="/other", config=cfg)
    for given in ({}, {"path": "/x/"}):
        app = app_type()
        mount(app, reg, config=cfg, **given)
        assert TestClient(app).get("/x/health").status_code == 200


hosts = pytest.mark.parametrize("host, app_type", [("fastapi", FastAPI), ("starlette", Starlette)])


@hosts
def test_a_start_that_fails_adds_no_routes(host, app_type):
    app = app_type()
    before, lifespan = list(app.routes), app.router.lifespan_context
    with pytest.raises(ModuleNotFoundError):
        Channel.boot(app, host=host, config=_cfg(regions="no_such_package"))
    assert (app.routes, app.router.lifespan_context) == (before, lifespan)
    ch = Channel.boot(app, host=host, config=_cfg())
    assert app.state.ux_channel_registry is ch.registry


def test_a_start_with_the_wrong_host_can_be_tried_again():
    app = Starlette()
    with pytest.raises(AttributeError):
        Channel.boot(app, config=_cfg())
    assert app.routes == []
    Channel.boot(app, host="starlette", config=_cfg())
    assert TestClient(app).get("/ux-channel/health").status_code == 200


@pytest.mark.parametrize("option", [{"static_path": "files"}, {"path": "calls"}], ids=["static_path", "path"])
def test_a_mount_with_a_wrong_path_adds_no_routes(option):
    app = FastAPI()
    before, lifespan = list(app.routes), app.router.lifespan_context
    with pytest.raises((AssertionError, ValueError)):
        Channel.boot(app, environment="development", **option)
    assert (app.routes, app.router.lifespan_context) == (before, lifespan)


@hosts
def test_two_channels_of_one_app_need_two_paths(host, app_type):
    app = app_type()
    Channel.boot(app, host=host, config=_cfg())
    before = list(app.routes)
    with pytest.raises(ValueError, match="another Channel answers at /ux-channel"):
        Channel.boot(app, host=host, config=_cfg())
    assert app.routes == before
    Channel.boot(app, host=host, config=_cfg(path="/second"))
    assert TestClient(app).get("/second/health").status_code == 200


def test_production_boot_without_secret_raises():
    with pytest.raises(ValueError, match="secret"):
        Channel.boot(environment="production")
