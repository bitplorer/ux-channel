"""An action takes no model whose fields only the server may fill (#202)."""

import dataclasses
from typing import Any, ClassVar, Generic, NamedTuple, NotRequired, Optional, TypedDict, TypeVar, Unpack

import pytest
import typing_extensions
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


class Backport(typing_extensions.TypedDict):  # to typing.is_typeddict this is none
    user: NotRequired[Principal]


class More(typing_extensions.TypedDict, extra_items=Principal):
    n: NotRequired[int]


class Heir(More):  # takes the same extra keys, but only More says so
    pass


@dataclasses.dataclass
class Order:
    user: Caller = None


@dataclasses.dataclass
class Once:
    user: dataclasses.InitVar[Caller] = None


class Context(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    context: Optional[ActionContext] = None


HOLDERS = {
    **{cls: f"{cls.__name__}.user" for cls in (Row, Fields, Backport, Order, Once)},
    More: "More.__extra_items__",
    Heir: "More.__extra_items__",
}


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


def refused(ch, register, field):
    says = rf"the field {field} has \w+ in it, which only the server fills; take that as a parameter of its own"
    with pytest.raises(TypeError, match=says):
        register()
    assert "act" not in ch.registry.names()


@pytest.mark.parametrize(
    "model, field",
    [
        (Plain, "Plain.user"),
        (Excluded, "Excluded.user"),
        (NoInit, "NoInit.user"),
        (Extras, "Extras.__pydantic_extra__"),
        (Box[Principal], r"Box\[Principal\].inside"),
        (Box[list[Plain]], "Plain.user"),
        (Tree, "Late.user"),
        (Context, "Context.context"),
        *((Box[h], field) for h, field in HOLDERS.items()),
    ],
    ids=lambda v: getattr(v, "__name__", ""),
)
def test_a_model_with_a_server_type_is_refused(app, model, field):
    async def act(data):
        raise AssertionError("runs")

    refused(app, lambda: pydantic_action(app.registry, "act", model)(act), field)


@pytest.mark.parametrize("way", [on, registry, region], ids=lambda f: f.__name__)
@pytest.mark.parametrize(
    "cls, field",
    [(Plain, "Plain.user"), *HOLDERS.items(), (list[Order], "Order.user")],
    ids=lambda v: getattr(v, "__name__", ""),
)
def test_a_parameter_of_such_a_class_is_refused(app, cls, field, way):
    def act(order: cls):
        raise AssertionError("runs")

    refused(app, lambda: way(app, act), field)


@pytest.mark.parametrize("way", [on, registry], ids=lambda f: f.__name__)
@pytest.mark.parametrize("cls", [Fields, Backport, More, Heir], ids=lambda c: c.__name__)
def test_unpacked_fields_are_refused_too(app, cls, way):
    def act(**fields: Unpack[cls]):
        raise AssertionError("runs")

    refused(app, lambda: way(app, act), HOLDERS[cls])


def test_a_field_the_client_cannot_fill_is_fine(app):
    seen = []

    @pydantic_action(app.registry, "act", Safe)
    async def act(data: Safe, principal=None):
        seen.append((data._user, data.order.user, data.more[0].order.user))

    forged = {"_user": CLIENT, "user": CLIENT, "order": {"user": CLIENT}}
    assert post(app, {**forged, "more": [forged]}).status_code == 200
    assert seen == [(None, None, None)]


class Unready(BaseModel):
    item: "Optional[NotImported]" = None  # noqa: F821


UNREADABLE = {
    "model": Unready,
    "dataclass": dataclasses.make_dataclass("Unready", [("item", "NotImported")]),
    "TypedDict": TypedDict("Unready", {"item": "NotImported"}),
    # Not a NameError, and elsewhere a ValueError means that a function has no signature.
    "ValueError": dataclasses.make_dataclass("Unready", [("item", "int('x')")]),
}


@pytest.mark.parametrize("cls", UNREADABLE.values(), ids=UNREADABLE)
def test_a_class_that_cannot_be_read_is_refused(app, cls):
    def act(order: cls):
        raise AssertionError("runs")

    says = "of 'order' is refused: the type .* of the field Unready.item cannot be resolved; define or import it"
    with pytest.raises(TypeError, match=says):
        on(app, act)
    assert "act" not in app.registry.names()


class Parent(BaseModel):
    child: "Optional[Child]" = None


class Child(BaseModel):
    parent: "Optional[Parent]" = None
    n: int = 0


def test_two_models_can_name_each_other(app):
    seen = []

    @pydantic_action(app.registry, "act", Parent)
    async def act(data):
        seen.append(data.child.parent.child.n)

    assert post(app, {"child": {"parent": {"child": {"n": 3}}}}).status_code == 200
    assert seen == [3]


def test_a_model_of_plain_data_still_works(app):
    class Size(typing_extensions.TypedDict):
        mm: int

    class Item(BaseModel):
        name: str
        size: Size = {"mm": 1}
        tags: dict[str, Any] = {}

    seen = []

    @pydantic_action(app.registry, "act", Item)
    async def act(data):
        seen.append(data)

    assert post(app, {"name": "pen", "size": {"mm": 9}, "tags": {"user": CLIENT}}).status_code == 200
    assert seen == [Item(name="pen", size={"mm": 9}, tags={"user": CLIENT})]
