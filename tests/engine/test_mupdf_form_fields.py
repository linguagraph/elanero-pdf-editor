"""MuPDF-specific checks for the form-field listing: widget types, and why it reads widgets
directly (``Page.annotations()`` excludes them)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pymupdf
import pytest

from pdfeditor.engine.base import Engine
from pdfeditor.engine.mupdf.forms import _field_type, _value_text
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


def test_widget_types_map_to_model_types(engine: Engine, fixture_pdf: Any) -> None:
    # A generated fixture (scripts/make_fixtures.py): add_widget fails under Pyodide for a radio
    # button ("bad xref"), so the widgets are built on desktop and only read here.
    opened = engine.open(fixture_pdf("form_field_types"))
    try:
        fields = opened.form_fields()
    finally:
        opened.close()
    types = {f.name: f.type for f in fields}
    values = {f.name: f.value for f in fields}
    assert types == {
        "Country": FormFieldType.COMBO,
        "Pick": FormFieldType.LIST,
        "Size": FormFieldType.RADIO,
        "Sig1": FormFieldType.SIGNATURE,
        "Go": FormFieldType.BUTTON,
    }
    assert values["Country"] == "Denmark"


@pytest.mark.parametrize(
    "code, expected",
    [
        (pymupdf.PDF_WIDGET_TYPE_TEXT, FormFieldType.TEXT),
        (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, FormFieldType.CHECKBOX),
        (pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, FormFieldType.RADIO),
        (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, FormFieldType.COMBO),
        (pymupdf.PDF_WIDGET_TYPE_LISTBOX, FormFieldType.LIST),
        (pymupdf.PDF_WIDGET_TYPE_BUTTON, FormFieldType.BUTTON),
        (pymupdf.PDF_WIDGET_TYPE_SIGNATURE, FormFieldType.SIGNATURE),
        (pymupdf.PDF_WIDGET_TYPE_UNKNOWN, FormFieldType.UNKNOWN),
        (99, FormFieldType.UNKNOWN),
    ],
)
def test_every_widget_code_has_a_type(code: int, expected: FormFieldType) -> None:
    """Pure mapping: an unlisted code is UNKNOWN, not an error (no file needed)."""
    assert _field_type(code) is expected


@pytest.mark.parametrize(
    "value, text",
    [
        (None, ""),
        ("", ""),
        ("Denmark", "Denmark"),
        (["Bulgaria", "Denmark"], "Bulgaria, Denmark"),
        (("Estonia",), "Estonia"),
        ([], ""),
        (["", None, "Latvia"], "Latvia"),
    ],
)
def test_multi_select_value_reads_as_text_not_a_list_repr(value: object, text: str) -> None:
    """A multi-select value is a sequence; it must show as ``a, b``, never ``['a', 'b']``."""
    assert _value_text(value) == text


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
