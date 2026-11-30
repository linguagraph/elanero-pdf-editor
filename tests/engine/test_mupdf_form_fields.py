"""MuPDF-specific checks for the form-field listing: widget types, and why it reads widgets
directly (``Page.annotations()`` excludes them)."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from pdfeditor.engine.base import Engine
from pdfeditor.model.forms import FormFieldType


def _widget(kind: int, name: str, rect: pymupdf.Rect) -> pymupdf.Widget:
    widget = pymupdf.Widget()
    widget.field_type = kind
    widget.field_name = name
    widget.rect = rect
    return widget


def test_widgets_are_not_annotations(engine: Engine, tmp_path: Path) -> None:
    """The reason form_fields() exists: a text field is absent from Page.annotations()."""
    path = tmp_path / "only_widget.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.add_widget(_widget(pymupdf.PDF_WIDGET_TYPE_TEXT, "Only", pymupdf.Rect(72, 100, 300, 120)))
    doc.save(path)
    doc.close()

    opened = engine.open(path)
    try:
        assert opened.page(0).annotations() == []
        assert [f.name for f in opened.form_fields()] == ["Only"]
    finally:
        opened.close()


def test_widget_types_map_to_model_types(engine: Engine, tmp_path: Path) -> None:
    path = tmp_path / "types.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    combo = _widget(pymupdf.PDF_WIDGET_TYPE_COMBOBOX, "Country", pymupdf.Rect(72, 100, 300, 120))
    combo.choice_values = ["Bulgaria", "Denmark"]
    combo.field_value = "Denmark"
    page.add_widget(combo)
    page.add_widget(
        _widget(pymupdf.PDF_WIDGET_TYPE_LISTBOX, "Pick", pymupdf.Rect(72, 130, 300, 170))
    )
    page.add_widget(
        _widget(pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, "Size", pymupdf.Rect(72, 180, 90, 198))
    )
    page.add_widget(
        _widget(pymupdf.PDF_WIDGET_TYPE_SIGNATURE, "Sig1", pymupdf.Rect(72, 210, 300, 260))
    )
    doc.save(path)
    doc.close()

    opened = engine.open(path)
    try:
        types = {f.name: f.type for f in opened.form_fields()}
        values = {f.name: f.value for f in opened.form_fields()}
    finally:
        opened.close()
    assert types == {
        "Country": FormFieldType.COMBO,
        "Pick": FormFieldType.LIST,
        "Size": FormFieldType.RADIO,
        "Sig1": FormFieldType.SIGNATURE,
    }
    assert values["Country"] == "Denmark"


@pytest.mark.parametrize("flags, read_only", [(0, False), (1, True), (2, False)])
def test_read_only_bit_is_bit_one(
    engine: Engine, tmp_path: Path, flags: int, read_only: bool
) -> None:
    path = tmp_path / f"flags_{flags}.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    widget = _widget(pymupdf.PDF_WIDGET_TYPE_TEXT, "F", pymupdf.Rect(72, 100, 300, 120))
    widget.field_flags = flags
    page.add_widget(widget)
    doc.save(path)
    doc.close()

    opened = engine.open(path)
    try:
        (field,) = opened.form_fields()
    finally:
        opened.close()
    assert field.read_only is read_only
