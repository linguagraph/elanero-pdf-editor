"""The shared type walk (model/typeshape.py): every shape it classifies, the rejected types, and
the order in which ``drain`` visits the types it reaches."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum

import pytest

from pdfeditor.model.typeshape import (
    DataclassRef,
    EnumRef,
    ListOf,
    Nullable,
    RecordOf,
    Scalar,
    TypeWalk,
)


class Mode(Enum):
    FAST = "fast"
    SLOW = "slow"


class Count(Enum):
    ONE = 1


@dataclass(frozen=True)
class Inner:
    value: int


@dataclass
class Outer:
    name: str
    mode: Mode
    inner: Inner
    maybe: Inner | None
    items: tuple[Inner, ...]
    labels: dict[str, str]
    note: str = "x"
    tags: tuple[str, ...] = ()
    later: tuple[int, ...] = field(default_factory=tuple)  # a default factory: not required


def test_scalars_classify_by_identity() -> None:
    walk = TypeWalk()
    assert walk.classify(bool) == Scalar("bool")
    assert walk.classify(int) == Scalar("int")
    assert walk.classify(float) == Scalar("float")
    assert walk.classify(str) == Scalar("str")
    assert walk.classify(bytes) == Scalar("bytes")
    assert walk.classify(object) == Scalar("any")
    assert walk.classify(type(None)) == Scalar("none")


def test_a_marker_type_maps_to_its_kind() -> None:
    class JsonObject:
        """A marker, as the RPC's JsonObject is."""

    walk = TypeWalk(markers={JsonObject: "json_object"})
    assert walk.classify(JsonObject) == Scalar("json_object")
    with pytest.raises(TypeError):
        TypeWalk().classify(JsonObject)


def test_optional_and_list_and_record_shapes() -> None:
    walk = TypeWalk()
    assert walk.classify(int | None) == Nullable(Scalar("int"))
    assert walk.classify(tuple[str, ...]) == ListOf(Scalar("str"))
    assert walk.classify(dict[str, bool]) == RecordOf(Scalar("bool"))


def test_nested_shapes_compose() -> None:
    walk = TypeWalk()
    shape = walk.classify(tuple[Inner | None, ...])
    assert shape == ListOf(Nullable(DataclassRef(Inner)))


def test_enum_and_dataclass_are_registered_by_name() -> None:
    walk = TypeWalk()
    assert walk.classify(Mode) == EnumRef(Mode)
    assert walk.classify(Inner) == DataclassRef(Inner)
    assert walk.enums == {"Mode": Mode}
    assert walk.classes == {"Inner": Inner}


def test_fields_keep_order_nullability_and_required() -> None:
    walk = TypeWalk()
    fields = {f.name: f for f in walk.fields(Outer)}
    assert list(fields) == [f.name for f in dataclasses.fields(Outer)]
    assert fields["name"].shape == Scalar("str")
    assert fields["mode"].shape == EnumRef(Mode)
    assert fields["inner"].shape == DataclassRef(Inner)
    assert fields["maybe"].shape == Nullable(DataclassRef(Inner))
    assert fields["items"].shape == ListOf(DataclassRef(Inner))
    assert fields["labels"].shape == RecordOf(Scalar("str"))
    # A field with a default, or with a default factory, is not required.
    assert [name for name, f in fields.items() if f.required] == [
        "name",
        "mode",
        "inner",
        "maybe",
        "items",
        "labels",
    ]


def test_drain_visits_every_reachable_type() -> None:
    walk = TypeWalk()
    walk.classify(Outer)
    walk.drain()
    assert set(walk.classes) == {"Outer", "Inner"}
    assert set(walk.enums) == {"Mode"}


def test_drain_pops_the_last_registered_type_first() -> None:
    # The queue is a stack, as the generator always had it. The generated file is sorted by name,
    # so the order is not visible there, but a change to it should be deliberate.
    @dataclass
    class First:
        pass

    @dataclass
    class Second:
        pass

    walk = TypeWalk()
    walk.classify(First)
    walk.classify(Second)
    visited: list[str] = []
    original = walk.fields

    def record(cls: type) -> tuple[object, ...]:
        visited.append(cls.__name__)
        return original(cls)

    walk.fields = record  # type: ignore[method-assign]
    walk.drain()
    assert visited == ["Second", "First"]


def test_a_non_string_enum_value_is_rejected() -> None:
    with pytest.raises(TypeError, match="must have str values"):
        TypeWalk().classify(Count)


def test_two_different_types_with_one_name_are_rejected() -> None:
    @dataclass
    class Twin:
        x: int

    other = dataclasses.make_dataclass("Twin", [("y", int)])
    walk = TypeWalk()
    walk.classify(Twin)
    with pytest.raises(TypeError, match="two different types are named Twin"):
        walk.classify(other)


@pytest.mark.parametrize(
    "hint",
    [
        int | str | None,  # a union of more than X | None
        tuple[int, str],  # a fixed-length tuple
        dict[int, str],  # a map with a non-string key
        set[int],  # no shape
    ],
)
def test_unsupported_hints_are_rejected(hint: object) -> None:
    with pytest.raises(TypeError):
        TypeWalk().classify(hint)


def test_a_map_keyed_by_a_str_enum_is_a_keyed_record() -> None:
    # D37: the key is the enum, its members are registered like any enum's (the web codegen
    # refuses the shape, and the MCP schema lists the members).
    walk = TypeWalk()
    assert walk.classify(dict[Mode, str]) == RecordOf(Scalar("str"), key=Mode)
    assert walk.enums == {"Mode": Mode}


def test_a_string_keyed_record_has_no_key() -> None:
    assert RecordOf(Scalar("str")).key is None


def test_a_map_keyed_by_a_non_string_enum_is_rejected() -> None:
    with pytest.raises(TypeError, match="must have str values"):
        TypeWalk().classify(dict[Count, str])
