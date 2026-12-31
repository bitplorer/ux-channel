"""A registry has one config, whichever way it starts, and nothing reads another (#276)."""

from __future__ import annotations

import ast
import copy
import inspect
import re
from contextlib import asynccontextmanager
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
from ux_channel.transport.concurrency import get_concurrency_settings, reset_concurrency_settings
from ux_channel.transport.push import PushBus
from ux_channel.wire import get_policy, reset_wire

SECRET = "dev-secret-key-32chars-minimum!!!!"
FIELDS = [f.name for f in fields(ChannelConfig)]
OTHER = "hunter2-swordfish"

GIVE = {
    "FastAPI": lambda reg, cfg=None: mount_channel(FastAPI(), reg, config=cfg),
    "Starlette": lambda reg, cfg=None: starlette_host.mount_channel(Starlette(), reg, config=cfg),
    "Channel": lambda reg, cfg=None: Channel.from_registry(reg, config=cfg),
}
every_way = pytest.mark.parametrize("give", GIVE.values(), ids=GIVE)


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    yield
    monkeypatch.undo()  # both read the environment
    reset_concurrency_settings()
    reset_wire()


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
        rate_limit_burst=9, push_ticket_max_age=90 * 86400, max_in_flight=6,
        audit=False,  # that one needs a Channel
    )
    built, taken = ActionRegistry.from_config(cfg), ActionRegistry(SECRET)
    give(taken, cfg)

    def rules(reg):
        return {
            "config": reg.config,
            "caps": (type(reg._caps), _cap_life(reg)),
            "hooks": [getattr(h, "__qualname__", h) for h in [*reg.hooks.before, *reg.hooks.after]],
            "limit": reg.action_limiter.burst,
            "slots": reg._bulkhead.max_in_flight,
            "revokes": reg.revocations.min_ttl_s,
            **{n: getattr(reg, n) for n in FIELDS if hasattr(reg, n)},
        }

    assert rules(taken) == rules(built)
    assert (taken.max_ops, _cap_life(taken), taken.require_principal) == (7, 77, True)


ARGUMENTS = {
    "secret": SECRET + "x", "require_cap": False, "max_cap_age": 5, "max_html_bytes": 5, "max_ops": 5,
    "max_result_bytes": 5, "action_timeout_s": 5.0,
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
    _with(ChannelConfig.production(SECRET, allow_memory_stores=True), "push_open", True),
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
    ch = Channel(config=ChannelConfig.development(SECRET))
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


def test_every_setting_is_read_where_each_way_to_start_applies_it():
    """What only these read is ignored by a mount, or by all (#276)."""
    boot = {"create_channel", "boot", "diagnose", "build_sections"}
    assert not {name for name, where in _readers().items() if where <= boot}


@every_way
def test_every_way_applies_the_limits_and_the_engine(give):
    give(reg := ActionRegistry(SECRET), ChannelConfig.development(
        SECRET, max_in_flight=3, parallel_enabled=False, max_parallel_workers=4, parallel_min_items=5,
        batch_parallel=True, batch_parallel_limit=6, wire_engine="stdlib",
    ))
    assert reg._bulkhead.max_in_flight == 3
    now = get_concurrency_settings()
    assert (now.parallel_enabled, now.max_workers, now.min_items_for_parallel) == (False, 4, 5)
    assert (now.batch_parallel, now.batch_parallel_limit) == (True, 6)
    assert get_policy().engine == "stdlib"
    give(other := ActionRegistry(SECRET), ChannelConfig.development(SECRET))
    assert other._bulkhead is None  # the limit of one registry is not that of the next
    assert get_concurrency_settings() == now and get_policy().engine == "stdlib"


@every_way
def test_the_environment_decides_what_no_config_says(give, monkeypatch):
    for name, value in {"PARALLEL": "0", "BATCH_PARALLEL": "1", "MAX_IN_FLIGHT": "2", "WIRE_ENGINE": "stdlib"}.items():
        monkeypatch.setenv(f"UX_CHANNEL_{name}", value)
    reset_concurrency_settings()
    reset_wire()
    for cfg in None, ChannelConfig.development(SECRET):
        give(reg := ActionRegistry(SECRET), cfg)
        assert reg._bulkhead.max_in_flight == 2
        now = get_concurrency_settings()
        assert (now.parallel_enabled, now.batch_parallel, get_policy().engine) == (False, True, "stdlib")


@every_way
def test_every_way_exports_to_opentelemetry(give, monkeypatch):
    from ux_channel.devtools import otel

    calls = []
    monkeypatch.setattr(otel, "setup_otel", lambda **kw: calls.append("setup"))
    monkeypatch.setattr(otel, "attach_otel", lambda tracer: calls.append("attach") or True)
    give(reg := ActionRegistry(SECRET), ChannelConfig.development(SECRET, observe="otel"))
    give(reg)
    assert calls == ["setup", "attach"]


@pytest.mark.parametrize("given", [
    {"config": ChannelConfig.development(SECRET, max_in_flight=9)},
    {"secret": SECRET},
    {"secret": SECRET, "environment": "production", "allow_memory_stores": True},
])
def test_the_max_in_flight_argument_wins(given):
    reg, _ = create_channel(max_in_flight=4, **given)
    assert reg._bulkhead.max_in_flight == 4
    assert reg.config is None or reg.config.max_in_flight == 4


def test_a_channel_records_the_audit_trail_once():
    reg = ActionRegistry.from_config(ChannelConfig.development(SECRET, audit=True, require_cap=False))
    reg.register("act", lambda: None)
    first, second = Channel.from_registry(reg), Channel.from_registry(reg)
    reg.dispatch(Intent(action="act"))
    assert [e["action"] for e in first.audit.export()["intents"]] == ["act"]
    assert second.audit is first.audit and second.intent_log is first.intent_log


@pytest.mark.parametrize("cfg", [
    ChannelConfig.production("Vt7#qLw2!xRz9mKe4sYb6nHd8uJc3pGf", allow_memory_stores=True),
    ChannelConfig.development(SECRET, audit=True),
], ids=["production", "development"])
def test_no_channel_starts_without_the_audit_trail_it_was_asked_for(cfg, monkeypatch):
    from ux_channel.devtools import audit

    def broken(*args, **kwargs):
        raise OSError("no audit log")

    monkeypatch.setattr(audit, "attach_audit", broken)
    with pytest.raises(OSError, match="no audit log"):
        Channel(config=cfg)


REGION = """
from ux_channel import Region


class Desk(Region):
    singleton = True

    def render(self):
        return "<p>desk</p>"
"""


@pytest.fixture
def region_package(tmp_path, monkeypatch):
    (tmp_path / "one_config_regions").mkdir()
    (tmp_path / "one_config_regions" / "__init__.py").write_text("")
    (tmp_path / "one_config_regions" / "desk.py").write_text(REGION)
    monkeypatch.syspath_prepend(tmp_path)
    return ChannelConfig.development(SECRET, regions="one_config_regions")


def test_a_channel_loads_the_regions_of_its_registry_once(region_package):
    reg = ActionRegistry.from_config(region_package)
    first, second = Channel.from_registry(reg), Channel.from_registry(reg)
    assert first.regions_dir.uids() == ["desk"]
    assert second.regions_dir is first.regions_dir


@pytest.mark.parametrize("way", ["FastAPI", "Starlette"])
def test_an_audit_that_no_channel_keeps_is_logged_at_the_start(way, caplog):
    app, mount = {
        "FastAPI": (FastAPI(), mount_channel), "Starlette": (Starlette(), starlette_host.mount_channel),
    }[way]
    mount(app, reg := ActionRegistry(SECRET), config=ChannelConfig.development(SECRET, audit=True))
    with TestClient(app):
        assert "audit: nothing is recorded" in caplog.text
    caplog.clear()
    Channel.from_registry(reg)
    with TestClient(app):
        assert "audit" not in caplog.text


@pytest.mark.parametrize("way", ["FastAPI", "Starlette"])
def test_an_app_whose_regions_no_channel_loads_does_not_start(way, region_package):
    app, mount = {
        "FastAPI": (FastAPI(), mount_channel), "Starlette": (Starlette(), starlette_host.mount_channel),
    }[way]
    mount(app, reg := ActionRegistry(SECRET), config=region_package)
    with pytest.raises(ValueError, match="^regions: "), TestClient(app):
        pass
    Channel.from_registry(reg)
    with TestClient(app):
        pass


@pytest.fixture(params=["FastAPI", "Starlette"])
def nested(request):
    """Mounts a registry on an app inside another one; the client starts only the outer app."""
    make, mount = {
        "FastAPI": (FastAPI, mount_channel), "Starlette": (Starlette, starlette_host.mount_channel),
    }[request.param]

    def build(cfg, **outer):
        inner, reg = make(), ActionRegistry(SECRET)
        reg.register("Ping", lambda: None)
        mount(inner, reg, config=cfg)
        app = make(**outer)
        app.mount("/in", inner)
        return inner, reg, app

    return build


def _ping(http):
    return http.post("/in/ux-channel/action", json={"action": "Ping"}, headers={"X-Channel": "1"})


def test_the_first_action_checks_an_app_that_nobody_started(nested, caplog):
    _, _, app = nested(ChannelConfig.development(SECRET, audit=True, require_cap=False))
    with TestClient(app) as http:
        assert "audit: nothing is recorded" not in caplog.text
        assert [_ping(http).json()["ok"] for _ in range(2)] == [True, True]
    assert caplog.text.count("audit: nothing is recorded") == 1


def test_an_app_that_nobody_started_runs_no_action_when_the_check_refuses_it(nested, region_package):
    _, reg, app = nested(_with(region_package, "require_cap", False))
    ran = []
    reg.replace("Ping", lambda: ran.append(1))
    with TestClient(app) as http:
        for _ in range(2):
            with pytest.raises(ValueError, match="^regions: "):
                _ping(http)
        Channel.from_registry(reg)
        assert ran == [] and _ping(http).json()["ok"]


def test_an_outer_app_can_run_the_lifespan_of_the_inner_one(nested):
    @asynccontextmanager
    async def lifespan(outer):
        async with inner.router.lifespan_context(inner):
            yield

    inner, reg, app = nested(ChannelConfig.development(SECRET), lifespan=lifespan)
    closed = []
    reg.push_bus = PushBus()
    reg.push_bus.close = lambda: closed.append(True)
    with TestClient(app):
        assert reg.start_checked and not closed
    assert closed == [True]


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
