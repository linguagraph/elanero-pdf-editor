"""The outline's style flags come from one linear walk, and equal PyMuPDF's own (#1025 slice 3, D8).

PyMuPDF's _extend_toc_items finds each outline item again from the list head, so its cost grows
with the square of the outline size. The backend reads the same keys (/F, /Count, /C, the zoom of
the destination, and the xref) in one walk. These tests compare the result with get_toc, which
calls that helper, and spy on the helper so a call to it fails the test.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from pdfeditor.engine.mupdf import document
from pdfeditor.engine.mupdf.document import open_document
from pdfeditor.model.outline import flatten

FIXTURES = [
    "outline",
    "outline_flags",
    "outline_irregular",
    "outline_unsorted",
    "outline_instruction",
]


def _ui_flags(info: dict[str, Any]) -> tuple[bool, bool, bool, Any, float]:
    """The flags outline() takes from one entry, as outline() reads them."""
    return (
        bool(info.get("bold")),
        bool(info.get("italic")),
        not info.get("collapse", True),
        info.get("color"),
        float(info.get("zoom") or 0.0),
    )


@pytest.mark.parametrize("name", FIXTURES)
def test_entry_dicts_equal_pymupdf_get_toc(name: str, fixture_pdf: Callable[[str], Path]) -> None:
    document_ = open_document(fixture_pdf(name), None)
    try:
        expected = document_._fz.get_toc(simple=False)
        got = document_._outline_entries()
        assert [tuple(e) for e in got] == [tuple(e) for e in expected]
        assert expected, "the fixture must have an outline to compare"
    finally:
        document_.close()


@pytest.mark.parametrize("name", FIXTURES)
def test_outline_flags_equal_pymupdf_get_toc(name: str, fixture_pdf: Callable[[str], Path]) -> None:
    document_ = open_document(fixture_pdf(name), None)
    try:
        expected = [_ui_flags(info) for _, _, _, info in document_._fz.get_toc(simple=False)]
        got = [_ui_flags(info) for _, _, _, info in document_._outline_entries()]
        assert got == expected
    finally:
        document_.close()


def test_outline_flags_fixture_has_every_style(fixture_pdf: Callable[[str], Path]) -> None:
    # The fixture is only useful if it covers each case the walk must read.
    document_ = open_document(fixture_pdf("outline_flags"), None)
    try:
        items = [item for _, item in flatten(document_.outline())]
    finally:
        document_.close()
    assert any(item.bold and not item.italic for item in items)
    assert any(item.italic and not item.bold for item in items)
    assert any(item.bold and item.italic for item in items)
    assert any(not item.bold and not item.italic for item in items)
    assert any(item.color is not None for item in items)
    assert any(item.is_open for item in items)
    assert any(not item.is_open for item in items)
    assert any(item.uri for item in items)
    assert any(item.dest is not None and item.dest.zoom for item in items)


def test_outline_result_equals_the_pymupdf_based_result(
    fixture_pdf: Callable[[str], Path],
) -> None:
    # outline() gives the same tree whichever way the flags were read: the per-item values of
    # the tree come from get_toc's dicts through the same rules outline() applies.
    document_ = open_document(fixture_pdf("outline_flags"), None)
    try:
        tree = document_.outline()
        expected = document_._fz.get_toc(simple=False)
    finally:
        document_.close()
    flat = [item for _, item in flatten(tree)]
    assert len(flat) == len(expected)
    for item, (_, title, _, info) in zip(flat, expected, strict=True):
        assert item.title == title
        color = None if item.color is None else tuple(item.color.rgb())
        assert (item.bold, item.italic, item.is_open, color) == (
            bool(info.get("bold")),
            bool(info.get("italic")),
            not info.get("collapse", True),
            tuple(info["color"]) if info.get("color") else None,
        )


def test_flags_are_read_without_pymupdf_extend_helper(
    fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("_extend_toc_items must not be called")

    monkeypatch.setattr(pymupdf.Document, "_extend_toc_items", refuse)
    document_ = open_document(fixture_pdf("outline_flags"), None)
    try:
        assert document_.outline()
        assert document_._outline_entries()
    finally:
        document_.close()


def test_flags_are_kept_past_the_old_depth_limit(fixture_pdf: Callable[[str], Path]) -> None:
    # The deep fixture used to skip its flags past 1000 levels; now they are read at any depth.
    document_ = open_document(fixture_pdf("adversarial_deep_outline"), None)
    try:
        entries = document_._outline_entries()
    finally:
        document_.close()
    assert len(entries) == 1000
    assert all("xref" in info and "zoom" in info for _, _, _, info in entries)


def test_damaged_count_leaves_flags_to_the_caller(fixture_pdf: Callable[[str], Path]) -> None:
    document_ = open_document(fixture_pdf("outline_flags"), None)
    try:
        count = len(document_._outline_entries())
        pdf = pymupdf._as_pdf_document(document_._fz)
        assert document._outline_styles(pdf, count) is not None
        assert document._outline_styles(pdf, count + 1) is None
        assert document._outline_styles(pdf, count - 1) is None
    finally:
        document_.close()
