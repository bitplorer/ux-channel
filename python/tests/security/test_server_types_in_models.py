"""An action takes no model whose fields only the server may fill (#202)."""

import dataclasses
from typing import Any, ClassVar, Generic, NamedTuple, NotRequired, Optional, TypedDict, TypeVar, Unpack

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from ux_channel import Channel, ChannelConfig, Region
from ux_channel.devtools.pydantic_actions import pydantic_action
from ux_channel.host.context import ActionContext, Principal

CLIENT = {"id": "from the client"}
Caller = Optional[Principal]
T = TypeVar("T")


class Plain(BaseModel):
    user: Principal


class Excluded(BaseModel):
    user: Caller = Field(None, exclude=True)


class NoInit(BaseModel):  # pydantic heeds init=False in a dataclass only
    user: Caller = Field(None, init=False)


class Extras(BaseModel):
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, Principal]


class Box(BaseModel, Generic[T]):
    inside: T


class Tree(BaseModel):
    """Contains itself, and ``Late``, which is not defined yet."""

    trees: "list[Tree]" = []
    late: "Optional[Late]" = None


class Late(BaseModel):
    user: Caller = None


class Row(NamedTuple):
    user: Principal


class Fields(TypedDict):
    n: NotRequired[int]
    user: NotRequired[Principal]


@dataclasses.dataclass
class Order:
    user: Caller = None


@dataclasses.dataclass
class Once:
    user: dataclasses.InitVar[Caller] = None


class Context(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    context: Optional[ActionContext] = None


HOLDERS = [Row, Fields, Order, Once]


@dataclasses.dataclass
class SetHere:
    n: int = 0
    user: Caller = dataclasses.field(default=None, init=False)


class Safe(BaseModel):
    """Every field here is one the client cannot fill, or no server type."""

    owner: ClassVar[Principal] = Principal(id="shop")
    _user: Caller = PrivateAttr(None)
    more: "list[Safe]" = []
    order: SetHere = SetHere()


@pytest.fixture
def app():
    app = FastAPI()
    config = ChannelConfig.development(
        secret="server-types-secret-32-bytes!!!!", allow_memory_stores=True, require_cap=False
    )
    ch = Channel.boot(app, config=config)
    ch.client = TestClient(app)
    return ch


def post(ch, fields):
    body = {"action": "act", "form": fields}
    return ch.client.post("/ux-channel/action", json=body, headers={"x-ux-channel": "1"})


def on(ch, fn):
    ch.on("act")(fn)


def registry(ch, fn):
    ch.registry.action("act")(fn)


def region(ch, fn):
    class Place(Region):
        def render(self, ctx):
            return "<i></i>"

        act = Region.action(name="act")(lambda self, order: fn(order))

    # The method has the annotation of the function under test.
    Place.act.__annotations__["order"] = fn.__annotations__["order"]
    ch.use(Place)


def refused(ch, register):
    with pytest.raises(TypeError, match="only the server fills.*parameter of its own"):
        register()
    assert "act" not in ch.registry.names()


@pytest.mark.parametrize(
    "model",
    [Plain, Excluded, NoInit, Extras, Box[Principal], Box[list[Plain]], Tree, Context, *(Box[h] for h in HOLDERS)],
    ids=lambda m: m.__name__,
)
def test_a_model_with_a_server_type_is_refused(app, model):
    async def act(data):
        raise AssertionError("runs")

    refused(app, lambda: pydantic_action(app.registry, "act", model)(act))


@pytest.mark.parametrize("way", [on, registry, region], ids=lambda f: f.__name__)
@pytest.mark.parametrize("cls", [Plain, *HOLDERS, list[Order]], ids=lambda c: getattr(c, "__name__", str(c)))
def test_a_parameter_of_such_a_class_is_refused(app, cls, way):
    def act(order: cls):
        raise AssertionError("runs")

    refused(app, lambda: way(app, act))


@pytest.mark.parametrize("way", [on, registry], ids=lambda f: f.__name__)
def test_unpacked_fields_are_refused_too(app, way):
    def act(**fields: Unpack[Fields]):
        raise AssertionError("runs")

    refused(app, lambda: way(app, act))


def test_a_field_the_client_cannot_fill_is_fine(app):
    seen = []

    @pydantic_action(app.registry, "act", Safe)
    async def act(data: Safe, principal=None):
        seen.append((data._user, data.order.user, data.more[0].order.user))

    forged = {"_user": CLIENT, "user": CLIENT, "order": {"user": CLIENT}}
    assert post(app, {**forged, "more": [forged]}).status_code == 200
    assert seen == [(None, None, None)]


def test_a_class_that_cannot_be_read_is_refused(app):
    """Also with a ValueError, which elsewhere means that a function has no signature."""

    for text in ("NotImported", "int('x')"):
        cls = dataclasses.make_dataclass("Unclear", [("user", text)])

        def act(order: cls):
            raise AssertionError("runs")

        with pytest.raises(TypeError, match="'order' cannot be resolved"):
            on(app, act)


def test_a_model_of_plain_data_still_works(app):
    class Item(BaseModel):
        name: str
        tags: dict[str, Any] = {}

    seen = []

    @pydantic_action(app.registry, "act", Item)
    async def act(data):
        seen.append(data)

    assert post(app, {"name": "pen", "tags": {"user": CLIENT}}).status_code == 200
    assert seen == [Item(name="pen", tags={"user": CLIENT})]
