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
import types
import typing
from collections.abc import Mapping
from dataclasses import MISSING, dataclass
from enum import Enum
from typing import Any, Literal, Union, get_args, get_origin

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
