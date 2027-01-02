"""Page-size model: presets in points, orientation, unit conversion and the page-size limit."""

from __future__ import annotations

import math

import pytest

from pdfeditor.model.page_size import (
    A3,
    A4,
    A5,
    LEGAL,
    LETTER,
    MAX_SIDE,
    MIN_SIDE,
    PRESETS,
    PageSize,
)


def test_presets_are_portrait_points() -> None:
    assert (A4.width, A4.height) == (595.28, 841.89)
    assert (LETTER.width, LETTER.height) == (612, 792)
    assert (LEGAL.width, LEGAL.height) == (612, 1008)
    assert (A3.width, A3.height) == (841.89, 1190.55)
    assert (A5.width, A5.height) == (419.53, 595.28)
    assert [p.name for p in PRESETS] == ["A4", "Letter", "Legal", "A3", "A5"]
    assert all(not p.is_landscape for p in PRESETS)


def test_landscape_swaps_the_sides_and_keeps_the_name() -> None:
    wide = LETTER.landscape()
    assert (wide.width, wide.height) == (792, 612)
    assert wide.name == "Letter"
    assert wide.is_landscape
    assert wide.landscape() == LETTER.landscape().landscape()
    assert wide.landscape() == LETTER


def test_from_units_converts_mm_inches_and_points() -> None:
    a4_mm = PageSize.from_units(210, 297, "mm")
    assert a4_mm.width == pytest.approx(595.28, abs=0.01)
    assert a4_mm.height == pytest.approx(841.89, abs=0.01)
    assert a4_mm.name == "Custom"
    letter_in = PageSize.from_units(8.5, 11, "in")
    assert (letter_in.width, letter_in.height) == pytest.approx((612, 792))
    points = PageSize.from_units(300, 400, "pt")
    assert (points.width, points.height) == (300, 400)


def test_from_units_refuses_an_unknown_unit() -> None:
    with pytest.raises(ValueError, match="unknown unit"):
        PageSize.from_units(1, 1, "cm")  # type: ignore[arg-type]


@pytest.mark.parametrize("side", [MIN_SIDE, MAX_SIDE])
def test_limits_are_inclusive(side: float) -> None:
    PageSize(side, side).check()


@pytest.mark.parametrize("width, height", [(2.9, 612), (612, 14_401), (math.nan, 792)])
def test_check_refuses_sides_outside_the_limit(width: float, height: float) -> None:
    with pytest.raises(ValueError, match="between 3 and 14,400 points"):
        PageSize(width, height).check()
