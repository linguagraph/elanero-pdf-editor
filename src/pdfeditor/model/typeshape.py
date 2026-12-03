"""The shape of the types that the web RPC codegen and the MCP tool schemas describe.

Both sides need the same answers for a dataclass: its fields in order, the shape of each field's
type, whether a field has a default, and which enums and nested dataclasses it reaches. The walk
lives here, next to the model it describes, because the frozen desktop exe has no ``scripts/``
folder: the MCP side reads it at run time. Only the field *comments* (the descriptions) are read
from source, by the development script, so nothing in this module depends on the source tree.

This module is pure: no Qt, no engine, no I/O.
"""

from __future__ import annotations

import dataclasses
import math
import types
import typing
from collections.abc import Callable, Mapping
from dataclasses import MISSING, dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Literal, NoReturn, Union, get_args, get_origin

ScalarKind = Literal["none", "bool", "int", "float", "str", "bytes", "any", "json_object"]

_NONE_TYPE = type(None)

# Matched by identity, not equality: a marker type is a class, and a generic alias such as
# ``tuple[int, ...]`` must never match one by accident.
_SCALARS: tuple[tuple[object, ScalarKind], ...] = (
    (_NONE_TYPE, "none"),
    (bool, "bool"),
    (int, "int"),
    (float, "float"),
    (str, "str"),
    (bytes, "bytes"),
    (object, "any"),
)


@dataclass(frozen=True, slots=True)
class Scalar:
    kind: ScalarKind


@dataclass(frozen=True, slots=True)
class Nullable:
    """``X | None``: the value is ``item`` or null."""

    item: Shape


@dataclass(frozen=True, slots=True)
class ListOf:
    """``tuple[X, ...]``: a sequence of ``item``."""

    item: Shape


@dataclass(frozen=True, slots=True)
class RecordOf:
    """``dict[str, X]``: a string-keyed map of ``item``.

    With ``key`` set (D37), ``dict[E, X]`` for a str-valued enum ``E``: a map with one optional
    entry per member of ``E``. The web codegen still refuses it, and the MCP schema lists each
    member as a property, so a model sees the valid keys.
    """

    item: Shape
    key: type[Enum] | None = None


@dataclass(frozen=True, slots=True)
class EnumRef:
    cls: type[Any]


@dataclass(frozen=True, slots=True)
class DataclassRef:
    cls: type[Any]


Shape = Scalar | Nullable | ListOf | RecordOf | EnumRef | DataclassRef


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    shape: Shape
    # False when the field has a default or a default factory. A missing value then takes that
    # default, so a schema must not list the field as required.
    required: bool


class TypeWalk:
    """Classifies type hints and collects the dataclasses and enums they reach, by name.

    ``markers`` maps a marker type (a class that stands for a special JSON value, such as the RPC
    ``JsonObject``) to the scalar kind it is. Each caller passes its own markers, because the
    marker types live in layers this module must not import.
    """

    def __init__(self, markers: Mapping[object, ScalarKind] | None = None) -> None:
        self.classes: dict[str, type[Any]] = {}
        self.enums: dict[str, type[Any]] = {}
        self._scalars: list[tuple[object, ScalarKind]] = [*_SCALARS, *(markers or {}).items()]
        self._queue: list[type[Any]] = []

    def classify(self, tp: object) -> Shape:
        """The shape of a type hint. Dataclasses and enums it names are registered, not walked:
        call :meth:`drain` to visit their fields."""
        for marker, kind in self._scalars:
            if tp is marker:
                return Scalar(kind)
        origin = get_origin(tp)
        args = get_args(tp)
        if origin is Union or origin is types.UnionType:
            rest = [arg for arg in args if arg is not _NONE_TYPE]
            if len(args) != 2 or len(rest) != 1:
                raise TypeError(f"only X | None is supported, not {tp!r}")
            return Nullable(self.classify(rest[0]))
        if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
            return ListOf(self.classify(args[0]))
        if origin is dict and args[0] is str:
            return RecordOf(self.classify(args[1]))
        if origin is dict and isinstance(args[0], type) and issubclass(args[0], Enum):
            # _register checks that the enum's values are strings, as it does for any enum.
            self._register(args[0], is_enum=True)
            return RecordOf(self.classify(args[1]), key=args[0])
        if isinstance(tp, type) and issubclass(tp, Enum):
            self._register(tp, is_enum=True)
            return EnumRef(tp)
        if isinstance(tp, type) and dataclasses.is_dataclass(tp):
            self._register(tp, is_enum=False)
            return DataclassRef(tp)
        raise TypeError(f"no TypeScript form for {tp!r} (W1.2 section 6)")

    def fields(self, cls: type[Any]) -> tuple[Field, ...]:
        """The fields of a dataclass, in declaration order, with their shapes."""
        hints = typing.get_type_hints(cls)
        return tuple(
            Field(
                name=f.name,
                shape=self.classify(hints[f.name]),
                required=f.default is MISSING and f.default_factory is MISSING,
            )
            for f in dataclasses.fields(cls)
        )

    def drain(self) -> None:
        """Visits the fields of every registered dataclass, which can register more types."""
        while self._queue:
            tp = self._queue.pop()
            if not issubclass(tp, Enum):
                self.fields(tp)

    def _register(self, tp: type[Any], *, is_enum: bool) -> None:
        name = tp.__name__
        own, other = (self.enums, self.classes) if is_enum else (self.classes, self.enums)
        if name in other or (name in own and own[name] is not tp):
            raise TypeError(f"two different types are named {name}")
        if name not in own:
            # An enum's values are the wire strings, so they must be strings (W1.2 section 6).
            if is_enum and not all(isinstance(member.value, str) for member in tp):
                raise TypeError(f"{name} must have str values (W1.2 section 6)")
            own[name] = tp
            self._queue.append(tp)


# The largest integer a JSON number carries exactly (W1.2 section 3).
MAX_SAFE_INT = 2**53 - 1


class DecodeError(Exception):
    """A JSON value the type does not accept. ``path`` names where it is and ``reason`` the rule.

    Neither ever holds the value itself: a value can be a password, and an error can reach a log
    or a client.
    """

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


OnBytes = Callable[[object, str], bytes]


def decode(
    tp: object,
    data: object,
    *,
    path: str,
    on_bytes: OnBytes,
    json_object: object | None = None,
) -> Any:
    """The value of type ``tp`` for JSON ``data``, strictly: unknown keys, missing fields and wrong
    types raise :class:`DecodeError`. ``path`` names ``data`` in the error.

    ``on_bytes(value, path)`` turns the JSON value of a ``bytes`` field into its bytes: the web
    reads a buffer table, the MCP server reads a file through its policy. ``json_object`` is the
    marker type that stands for an arbitrary JSON object (the web's ``JsonObject``), which this
    module cannot import.
    """
    return _Decoder(on_bytes, json_object).value(tp, data, path)


class _Decoder:
    def __init__(self, on_bytes: OnBytes, json_object: object | None) -> None:
        self._on_bytes = on_bytes
        self._json_object = json_object

    def value(self, tp: object, data: object, path: str) -> Any:
        origin = get_origin(tp)
        if origin is Union or origin is types.UnionType:
            args = get_args(tp)
            others = [arg for arg in args if arg is not _NONE_TYPE]
            if len(args) != 2 or len(others) != 1:
                raise TypeError(f"only X | None is supported, not {tp!r}")
            if data is None:
                return None
            return self.value(others[0], data, path)
        if tp is bool:
            if not isinstance(data, bool):
                _fail(path, "expected true or false")
            return data
        if tp is int:
            if type(data) is not int:
                _fail(path, "expected an integer")
            if abs(data) > MAX_SAFE_INT:
                _fail(path, "integer is out of range")
            return data
        if tp is float:
            if isinstance(data, bool) or not isinstance(data, int | float):
                _fail(path, "expected a number")
            if not math.isfinite(data):
                _fail(path, "number must be finite")
            return float(data)
        if tp is str:
            if not isinstance(data, str):
                _fail(path, "expected a string")
            return data
        if tp is bytes:
            return self._on_bytes(data, path)
        if self._json_object is not None and tp is self._json_object:
            if not isinstance(data, dict):
                _fail(path, "expected an object")
            return data
        if tp is datetime:
            if not isinstance(data, str):
                _fail(path, "expected an ISO 8601 string")
            try:
                value = datetime.fromisoformat(data)
            except ValueError:
                _fail(path, "expected an ISO 8601 string")
            if value.tzinfo is None:
                _fail(path, "expected an offset in the date")
            return value
        if isinstance(tp, type) and issubclass(tp, Enum):
            try:
                return tp(data)
            except ValueError:
                _fail(path, "not one of the allowed values")
        if isinstance(tp, type) and dataclasses.is_dataclass(tp):
            return self._dataclass(tp, data, path)
        if origin is tuple:
            return self._tuple(get_args(tp), data, path)
        if origin is frozenset:
            (item_tp,) = get_args(tp)
            items = _list(data, path)
            return frozenset(
                self.value(item_tp, item, f"{path}[{i}]") for i, item in enumerate(items)
            )
        if origin is dict:
            return self._dict(get_args(tp), data, path)
        raise TypeError(f"no JSON mapping for {tp!r}")

    def _dataclass(self, tp: type, data: object, path: str) -> Any:
        if not isinstance(data, dict):
            _fail(path, "expected an object")
        fields = dataclasses.fields(tp)
        names = {f.name for f in fields}
        for key in data:
            if key not in names:
                _fail(f"{path}.{key}", "unknown field")
        hints = typing.get_type_hints(tp)
        kwargs: dict[str, object] = {}
        for f in fields:
            field_path = f"{path}.{f.name}"
            if f.name not in data:
                if f.default is MISSING and f.default_factory is MISSING:
                    _fail(field_path, "missing field")
                continue
            kwargs[f.name] = self.value(hints[f.name], data[f.name], field_path)
        return tp(**kwargs)

    def _tuple(self, args: tuple[object, ...], data: object, path: str) -> tuple[Any, ...]:
        items = _list(data, path)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(self.value(args[0], item, f"{path}[{i}]") for i, item in enumerate(items))
        if len(items) != len(args):
            _fail(path, f"expected {len(args)} items")
        return tuple(
            self.value(tp, item, f"{path}[{i}]")
            for i, (tp, item) in enumerate(zip(args, items, strict=True))
        )

    def _dict(self, args: tuple[object, ...], data: object, path: str) -> dict[Any, Any]:
        key_tp, value_tp = args
        if key_tp is not str and not (isinstance(key_tp, type) and issubclass(key_tp, Enum)):
            raise TypeError(f"dict keys must be str or a str enum, not {key_tp!r}")
        if not isinstance(data, dict):
            _fail(path, "expected an object")
        result: dict[Any, Any] = {}
        for key, item in data.items():
            try:
                typed_key = key if key_tp is str else key_tp(key)
            except ValueError:
                _fail(f"{path}.{key}", "unknown key")
            result[typed_key] = self.value(value_tp, item, f"{path}.{key}")
        return result


def _list(data: object, path: str) -> list[object]:
    if not isinstance(data, list):
        _fail(path, "expected an array")
    return list(data)


def _fail(path: str, reason: str) -> NoReturn:
    raise DecodeError(path, reason)
