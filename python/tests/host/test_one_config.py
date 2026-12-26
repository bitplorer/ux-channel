"""A registry has one config, whichever way it starts, and nothing reads another (#276)."""

from __future__ import annotations

import ast
import copy
import inspect
import re
from dataclasses import fields
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.testclient import TestClient

import ux_channel
from ux_channel import Channel, ChannelConfig, Intent
from ux_channel.asgi import fastapi as fastapi_host
from ux_channel.asgi import starlette as starlette_host
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.host.factory import create_channel
from ux_channel.host.registry import _WITHOUT_CONFIG, ActionRegistry

SECRET = "dev-secret-key-32chars-minimum!!!!"
FIELDS = [f.name for f in fields(ChannelConfig)]
OTHER = "hunter2-swordfish"

GIVE = {
    "FastAPI": lambda reg, cfg=None: mount_channel(FastAPI(), reg, config=cfg),
    "Starlette": lambda reg, cfg=None: starlette_host.mount_channel(Starlette(), reg, config=cfg),
    "Channel": lambda reg, cfg=None: Channel(reg, config=cfg),
}
every_way = pytest.mark.parametrize("give", GIVE.values(), ids=GIVE)


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)


def _with(cfg, name, value):
    """A copy that differs in one setting; ``replace`` would refuse a value of the wrong kind."""
    other = copy.copy(cfg)
    object.__setattr__(other, name, value)
    return other


def _cap_life(reg):
    return getattr(reg._caps, "max_age", None) or reg._caps._max_age


def _state(reg):
    """All a refused config could have changed."""
    return {
        **vars(reg),
        "hooks": (list(reg.hooks.before), list(reg.hooks.after)),
        "revocations": (reg.revocations, reg.revocations.store, reg.revocations.min_ttl_s),
        "nonces of the Caps": reg._caps.nonce_store,
    }


@every_way
@pytest.mark.parametrize("name", FIELDS)
def test_a_config_that_differs_in_any_setting_is_refused_by_name(give, name, monkeypatch):
    monkeypatch.setattr(ChannelConfig, "validate", lambda self: self)  # OTHER is no valid value
    reg = ActionRegistry.from_config(cfg := ChannelConfig.development(SECRET))
    before = _state(reg)
    with pytest.raises(ValueError, match=rf"^{name}: ") as err:
        give(reg, _with(cfg, name, OTHER))
    assert OTHER not in str(err.value) and SECRET not in str(err.value)
    assert _state(reg) == before


@every_way
def test_the_same_settings_again_or_none_are_fine(give):
    reg = ActionRegistry.from_config(cfg := ChannelConfig.development(SECRET))
    give(reg, ChannelConfig.development(SECRET))
    give(reg, _with(cfg, "allowed_origins", []))
    give(reg)
    assert reg.config is cfg


@every_way
@pytest.mark.parametrize("cek", ["require", "off"])
def test_a_registry_without_a_config_takes_all_of_the_first(give, cek):
    cfg = ChannelConfig.production(
        SECRET, cek=cek, allow_memory_stores=True, max_cap_age=77, max_html_bytes=5_001,
        max_ops=7, max_result_bytes=5_002, action_timeout_s=3.0, require_principal=True,
        rate_limit_burst=9, push_ticket_max_age=90 * 86400,
    )
    built, taken = ActionRegistry.from_config(cfg), ActionRegistry(SECRET)
    give(taken, cfg)

    def rules(reg):
        return {
            "config": reg.config,
            "caps": (type(reg._caps), _cap_life(reg)),
            "hooks": [getattr(h, "__qualname__", h) for h in [*reg.hooks.before, *reg.hooks.after]],
            "limit": reg.action_limiter.burst,
            "revokes": reg.revocations.min_ttl_s,
            **{n: getattr(reg, n) for n in FIELDS if hasattr(reg, n)},
        }

    assert rules(taken) == rules(built)
    assert (taken.max_ops, _cap_life(taken), taken.require_principal) == (7, 77, True)


ARGUMENTS = {
    "secret": SECRET + "x", "require_cap": False, "max_cap_age": 5, "max_html_bytes": 5, "max_ops": 5,
    "max_result_bytes": 5, "expose_internal_errors": False, "action_timeout_s": 5.0,
    "require_principal": True, "previous_secrets": (SECRET + "old",),
}


def test_the_arguments_are_the_settings_the_constructor_has():
    assert ARGUMENTS.keys() == inspect.signature(ActionRegistry).parameters.keys() & set(FIELDS)


@every_way
@pytest.mark.parametrize("name", ARGUMENTS)
def test_an_argument_that_contradicts_the_config_is_refused(give, name):
    given = {"secret": SECRET, name: ARGUMENTS[name]}
    cfg = ChannelConfig.development(SECRET, cek="off")  # which takes previous_secrets
    reg = ActionRegistry(**given)
    before = _state(reg)
    with pytest.raises(ValueError, match=rf"^{name}: config= says otherwise") as err:
        give(reg, cfg)
    assert SECRET not in str(err.value)
    assert _state(reg) == before and reg.config is None
    with pytest.raises(ValueError, match=f"^{name}: "):
        ActionRegistry(**given, config=cfg)
    give(reg, _with(cfg, name, ARGUMENTS[name]))  # nothing half-taken is in the way


def test_create_channel_without_a_config_keeps_the_life_of_a_cap(monkeypatch):
    monkeypatch.setenv("UX_CHANNEL_CEK", "require")
    assert _cap_life(create_channel(SECRET, max_cap_age=77)[0]) == 77


def test_a_setting_changed_on_the_registry_is_not_overwritten_in_silence():
    reg = ActionRegistry(SECRET)
    reg.require_principal = True
    with pytest.raises(ValueError, match="^require_principal: "):
        mount_channel(FastAPI(), reg, config=ChannelConfig.development(SECRET))


@every_way
@pytest.mark.parametrize("refused", [
    ChannelConfig.production(SECRET),  # no shared stores
    _with(ChannelConfig.development(SECRET), "previous_secrets", (SECRET + "old",)),  # cek=require
    _with(ChannelConfig.production(SECRET, allow_memory_stores=True), "expose_internal_errors", True),
    *(
        _with(ChannelConfig.development(SECRET, address_limit_per_minute=1), name, value)
        for name, value in {
            "rate_limit_burst": 0, "address_limit_burst": 0, "webrtc_rate_burst": -1,
            "trace_retain": "x", "push_ticket_max_age": "x",
        }.items()
    ),
], ids=["stores", "Cap host", "validate", "limit", "address", "rooms", "trace", "ticket age"])
def test_a_config_that_cannot_run_leaves_the_registry_as_it_was(give, refused):
    reg = ActionRegistry(SECRET)
    before = _state(reg)
    with pytest.raises((ValueError, TypeError)):
        give(reg, refused)
    assert _state(reg) == before
    give(reg, cfg := ChannelConfig.development(SECRET))
    assert reg.config is cfg


def test_the_policy_engine_is_asked_before_the_hooks_of_the_app():
    reg = ActionRegistry(SECRET)
    reg.before(mine := lambda *a, **kw: None)
    mount_channel(FastAPI(), reg, config=ChannelConfig.development(SECRET))
    assert [h.__name__ for h in reg.hooks.before] == ["_policy_before", mine.__name__]


@every_way
@pytest.mark.parametrize("use", [
    lambda reg: reg.dispatch(Intent(action="x", args={})),
    lambda reg: reg.mint("x"),
    *GIVE.values(),
], ids=["call", "Cap", *GIVE])
def test_a_registry_that_ran_without_a_config_does_not_change_its_rules(give, use):
    reg = ActionRegistry(SECRET)
    use(reg)
    before = _state(reg)
    with pytest.raises(ValueError, match="Give the config to ActionRegistry, or to its first Channel"):
        give(reg, ChannelConfig.development(SECRET))
    assert _state(reg) == before
    give(reg)


def test_a_mount_without_a_config_has_the_rules_of_the_registry():
    app = FastAPI()
    mount_channel(app, ActionRegistry.from_config(ChannelConfig.development(
        SECRET, path="/live", webrtc_enabled=False, address_limit_per_minute=1, address_limit_burst=1,
    )))
    client = TestClient(app)
    assert client.get("/live/rtc/ice").status_code == 404
    calls = [client.post("/live/action", json={"action": "x"}).status_code for _ in range(2)]
    assert calls == [404, 429]

    app = Starlette()
    starlette_host.mount_channel(app, ActionRegistry.from_config(
        ChannelConfig.development(SECRET, allowed_origins=("https://good.example",))
    ))
    answer = TestClient(app).post(
        "/ux-channel/action", json={"action": "x"}, headers={"origin": "https://good.example"}
    )
    assert answer.status_code == 404  # let in, no such action


def test_the_path_of_the_registrys_config_counts():
    reg = ActionRegistry.from_config(ChannelConfig.development(SECRET, path="/live"))
    for give in (mount_channel, starlette_host.mount_channel):
        app = FastAPI() if give is mount_channel else Starlette()
        with pytest.raises(ValueError, match="^path: "):
            give(app, reg, path="/other")


@pytest.mark.parametrize("part", [ActionRegistry, Channel])
def test_the_config_cannot_be_set_past_the_check(part):
    ch = Channel.boot(config=ChannelConfig.development(SECRET))
    with pytest.raises(AttributeError):
        setattr(ch if part is Channel else ch.registry, "config", None)


def _readers():
    """Setting -> the functions that read it: ``config.name`` or ``getattr(config, "name")``."""
    root = Path(ux_channel.__file__).parent
    found = {name: {"_take_config"} if name in _WITHOUT_CONFIG else set() for name in FIELDS}

    def setting(node):
        if isinstance(node, ast.Attribute):
            of, name = node.value, node.attr
        elif isinstance(node, ast.Call) and ast.unparse(node.func) == "getattr":
            of, name = node.args[0], getattr(node.args[1], "value", None)
        else:
            return None
        return name if re.search(r"(config|cfg)\b[^.]*$", ast.unparse(of)) else None

    def walk(node, where):
        for child in ast.iter_child_nodes(node):
            if (name := setting(child)) in found:
                found[name].add(where)
            walk(child, child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else where)

    for file in root.rglob("*.py"):
        if file != Path(inspect.getfile(ChannelConfig)):
            walk(ast.parse(file.read_text("utf-8")), file.stem)
    return found


def test_the_settings_a_plain_mount_ignores_only_get_fewer():
    """Take a name out when a mount applies it (#276); never add one."""
    boot = {"create_channel", "boot", "boot_load_regions", "diagnose", "build_sections"}
    assert {name for name, where in _readers().items() if where <= boot} == {
        # read by create_channel and Channel.boot only
        "audit", "batch_parallel", "batch_parallel_limit", "max_in_flight", "max_parallel_workers",
        "observe", "parallel_enabled", "parallel_min_items", "regions", "regions_auto",
        "regions_strict", "wire_engine",
        # shown at most, never applied
        "action_name_policy", "effects", "flow", "inspect_scope", "proof_secret", "proofs",
        "static_max_age",
    }


@pytest.mark.parametrize("mount", [fastapi_host.mount_channel, starlette_host.channel_routes])
def test_a_mount_reads_only_the_config_of_its_registry(mount):
    """``config`` is the argument until ``connect_stores`` settles it, then the registry's."""
    (func,) = ast.parse(inspect.getsource(mount)).body
    settled = next(
        i for i, step in enumerate(func.body)
        if ast.unparse(step) == "config = connect_stores(registry, config)"
    )
    names = [
        n for step in func.body[:settled] for n in ast.walk(step)
        if isinstance(n, ast.BoolOp) or isinstance(n, ast.Name) and n.id == "config"
    ]
    allowed = [n for n in names if ast.unparse(n) == "registry.config or config"]
    assert len(names) == 2 * len(allowed)  # each of them, and the one name in it
