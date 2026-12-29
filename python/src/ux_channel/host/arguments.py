"""What an action parameter takes from the client: ``fit`` converts a value, ``json_schema`` describes it.

Forms and links send text, so ``"5"`` fits ``int``. Both read an annotation that
``action_signature`` has resolved. A type they do not know keeps the value as sent.
"""

from __future__ import annotations

import inspect
import math
import re
from enum import Enum
from typing import Annotated, Any, Literal, Mapping, Union, get_args, get_origin

_BOOLS = {"1": True, "true": True, "yes": True, "on": True, "0": False, "false": False, "no": False, "off": False, "": False}


def _plain(ann: Any) -> Any:
    """The type behind ``Annotated``, ``NewType`` and ``type X = ...``."""
    while not isinstance(ann, type):
        if get_origin(ann) is Annotated:
            ann = get_args(ann)[0]
        elif hasattr(ann, "__value__"):
            ann = ann.__value__
        elif hasattr(ann, "__supertype__"):
            ann = ann.__supertype__
        else:
            break
    return ann


def _choices(ann: Any) -> list[tuple[Any, Any]]:
    """Enum or Literal: what the client may send, with what the action gets."""
    if isinstance(ann, type) and issubclass(ann, Enum):
        return [(member.value, member) for member in ann]
    return [(value, value) for value in get_args(ann)] if get_origin(ann) is Literal else []


def _fit_union(value: Any, members: list[Any]) -> Any:
    if type(value) in members:
        return value
    if type(None) in members:
        takes_empty = any(
            ann in (str, Any, inspect.Parameter.empty) or "" in [sent for sent, _ in _choices(ann)] for ann in members
        )
        if value is None or value == "" and not takes_empty:
            return None  # a form sends an empty field as ""
    *others, last = [ann for ann in members if ann is not type(None)]
    for ann in others:
        try:
            return fit(value, ann)
        except ValueError:
            pass
    return fit(value, last)


def fit(value: Any, ann: Any) -> Any:
    """``value`` as ``ann``; ``ValueError`` with a text for the client when it does not fit."""
    ann = _plain(ann)
    if get_origin(ann) is Union:
        return _fit_union(value, [_plain(member) for member in get_args(ann)])
    if choices := _choices(ann):
        for sent, given in choices:
            if given is value or type(sent) is type(value) and sent == value:
                return given
            if isinstance(value, str) and str(sent) == value:
                return given
        raise ValueError(f"must be one of: {', '.join(str(sent) for sent, _ in choices)}")
    if ann is bool:
        if isinstance(value, list) and value:
            value = value[-1]  # a hidden field, then the checkbox when it is checked
        known = _BOOLS.get(str(value).lower()) if isinstance(value, (bool, int, str)) else None
        if known is None:
            raise ValueError("must be true or false")
        return known
    if ann is int:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        # 4000 digits: int() refuses more than 4300.
        if isinstance(value, str) and re.fullmatch(r"\s*[+-]?[0-9]{1,4000}\s*", value):
            return int(value)
        raise ValueError("must be a whole number")
    if ann is float:
        if isinstance(value, (int, float, str)) and not isinstance(value, bool):
            try:
                number = float(value)
            except (ValueError, OverflowError):
                number = math.nan
            if math.isfinite(number):
                return number
        raise ValueError("must be a number")
    if ann is str:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        if not isinstance(value, str):
            raise ValueError("must be text")
    container = get_origin(ann) or ann
    if container is list:
        if isinstance(value, str):
            value = [value]  # a form sends a field that occurs once as text
        if not isinstance(value, (list, tuple)):
            raise ValueError("must be a list")
        return [fit(item, *get_args(ann)) for item in value] if get_args(ann) else value
    if container is dict and not isinstance(value, Mapping):
        raise ValueError("must be an object")
    return value


def json_schema(ann: Any) -> dict[str, Any]:
    """The JSON Schema type of a parameter, for agents; ``string`` when it is not known."""
    ann = _plain(ann)
    if get_origin(ann) is Union:
        return json_schema(next(member for member in get_args(ann) if member is not type(None)))
    if choices := _choices(ann):
        # ``fit`` takes the text of a value that JSON does not have.
        return {"enum": [
            v if v is None or isinstance(v, (str, int)) or isinstance(v, float) and math.isfinite(v) else str(v)
            for v, _ in choices
        ]}
    if get_origin(ann) is list:
        return {"type": "array", "items": json_schema(get_args(ann)[0])}
    names = {int: "integer", float: "number", bool: "boolean", dict: "object", list: "array"}
    return {"type": names.get(get_origin(ann) or ann, "string")}
