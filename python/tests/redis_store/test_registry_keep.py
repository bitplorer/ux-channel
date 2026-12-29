"""``registry.keep``: what an add-on opened is closed with the app, and the doctor knows it."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.testclient import TestClient

from ux_channel import Channel, ChannelConfig
from ux_channel.asgi import starlette as starlette_host
from ux_channel.asgi.fastapi import mount_channel
from ux_channel.host.registry import ActionRegistry

SECRET = "dev-secret-key-32chars-minimum!!!!"


class Store:
    def __init__(self, closed, name, error=None):
        self.closed, self.name, self.error = closed, name, error

    def close(self):
        self.closed.append(self.name)
        if self.error:
            raise self.error


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("UXCOMPOSE_STATE_STORE", raising=False)


@pytest.mark.parametrize("make, mount", [(FastAPI, mount_channel), (Starlette, starlette_host.mount_channel)])
def test_each_stop_of_the_app_closes_it_after_the_channels_own(make, mount):
    app, registry, closed = make(), ActionRegistry(SECRET), []
    mount(app, registry)
    registry.push_bus = Store(closed, "push bus")
    store = Store(closed, "rooms")
    assert registry.keep("rooms", store, shared=True) is store
    for start in (1, 2):
        with TestClient(app):
            assert len(closed) == 2 * (start - 1)
        assert closed == ["push bus", "rooms"] * start


def test_the_last_app_of_the_registry_closes_it():
    registry, closed = ActionRegistry(SECRET), []
    apps = FastAPI(), FastAPI()
    for app in apps:
        mount_channel(app, registry)
    registry.keep("rooms", Store(closed, "rooms"), shared=True)
    with TestClient(apps[0]):
        with TestClient(apps[1]):
            pass
        assert closed == []
    assert closed == ["rooms"]


def test_one_that_fails_to_close_does_not_keep_the_others_open(caplog):
    app, registry, closed = FastAPI(), ActionRegistry(SECRET), []
    mount_channel(app, registry)
    registry.keep("no close", object(), shared=True)
    registry.rtc_store = Store(closed, "own", OSError("gone"))
    registry.keep("first", Store(closed, "first", OSError("gone")), shared=True)
    registry.keep("second", Store(closed, "second"), shared=True)
    with TestClient(app):
        pass
    assert closed == ["own", "first", "second"]
    assert caplog.text.count("Store failed to close") == 2


def test_a_close_that_waits_does_not_hold_the_loop():
    app, registry, loops = FastAPI(), ActionRegistry(SECRET), []

    class Rooms:
        def close(self):
            with pytest.raises(RuntimeError):  # no loop runs in this thread
                asyncio.get_running_loop()
            loops.append("free")

    mount_channel(app, registry)
    registry.keep("rooms", Rooms(), shared=True)
    with TestClient(app):
        pass
    assert loops == ["free"]


def test_an_async_close_and_a_name_twice_are_errors():
    registry = ActionRegistry(SECRET)

    class Rooms:
        async def close(self): ...

    with pytest.raises(TypeError, match="cannot be async"):
        registry.keep("rooms", Rooms(), shared=True)
    registry.keep("rooms", object(), shared=True)
    with pytest.raises(ValueError, match="kept already"):
        registry.keep("rooms", object(), shared=True)


@pytest.mark.parametrize("shared", [True, False])
def test_the_doctor_names_what_each_worker_has_for_itself(monkeypatch, shared):
    monkeypatch.setattr("ux_channel.host.channel._ping_redis", lambda url: None)
    config = ChannelConfig.production(SECRET, redis_url="redis://127.0.0.1:6390/3")
    ch = Channel.boot(FastAPI(), config=config)
    ch.registry.keep("chat rooms", object(), shared=shared)
    (row,) = [r for r in ch.doctor()["checks"] if r["name"] == "one_process"]
    assert (row["ok"], "chat rooms" in row["detail"]) == (shared, not shared)
    assert "REDIS_URL" not in row["detail"]  # it is set, and would not share them


def test_the_doctor_tells_what_redis_shares_from_what_an_add_on_keeps():
    ch = Channel.boot(FastAPI(), config=ChannelConfig.production(SECRET, allow_memory_stores=True))
    ch.registry.keep("chat rooms", object(), shared=False)
    (row,) = [r for r in ch.doctor()["checks"] if r["name"] == "one_process"]
    assert "set REDIS_URL; a shared state= covers" in row["detail"]
    assert row["detail"].endswith("For chat rooms, see the add-on that keeps it")
