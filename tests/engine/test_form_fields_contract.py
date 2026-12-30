"""Contract: ``Document.form_fields()`` lists widgets read-only, in visible page space.

Written only against ``pdfeditor.engine.base`` and the model, so a new backend can reuse it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfeditor.engine.base import Document, Engine
from pdfeditor.model.forms import FormFieldInfo, FormFieldType


def _fields_by_name(fields: list[FormFieldInfo]) -> dict[str, FormFieldInfo]:
    return {f.name: f for f in fields}


@pytest.fixture
def form_doc(engine: Engine, fixture_pdf) -> Document:
    doc = engine.open(fixture_pdf("form_fields"))
    yield doc
    doc.close()


def test_lists_text_checkbox_and_read_only_fields(form_doc: Document) -> None:
    fields = _fields_by_name(form_doc.form_fields())
    assert set(fields) == {"Name1", "Agree", "Id", "Rotated"}

    name = fields["Name1"]
    assert name.type is FormFieldType.TEXT
    assert name.value == "Ada"
    assert name.read_only is False
    assert name.page_index == 0

    agree = fields["Agree"]
    assert agree.type is FormFieldType.CHECKBOX
    assert agree.value == "Yes"
    assert agree.read_only is False

    locked = fields["Id"]
    assert locked.type is FormFieldType.TEXT
    assert locked.value == "A-1"
    assert locked.read_only is True


def test_document_list_is_the_page_lists_in_page_order(form_doc: Document) -> None:
    by_page = [f for i in range(form_doc.page_count) for f in form_doc.page(i).form_fields()]
    assert form_doc.form_fields() == by_page
    assert [f.name for f in form_doc.page(0).form_fields()] == ["Name1", "Agree", "Id"]
    assert [f.name for f in form_doc.page(1).form_fields()] == ["Rotated"]


def test_rects_are_visible_space_points(form_doc: Document) -> None:
    fields = _fields_by_name(form_doc.form_fields())
    r = fields["Name1"].rect
    assert (r.x0, r.y0, r.x1, r.y1) == pytest.approx((72, 500, 300, 520), abs=0.01)
    # Page 2 is rotated 90 degrees: its visible width is the 842-point side, so the rect is
    # mapped through /Rotate (the same convention as annotations).
    rotated = fields["Rotated"]
    assert rotated.page_index == 1
    r = rotated.rect
    assert (r.x0, r.y0, r.x1, r.y1) == pytest.approx((722, 100, 742, 260), abs=0.01)


def test_listing_is_read_only(form_doc: Document) -> None:
    form_doc.form_fields()
    form_doc.form_fields()
    assert not form_doc.is_dirty


def test_document_without_forms_gives_empty_list(engine: Engine, fixture_pdf) -> None:
    doc = engine.open(fixture_pdf("text_multipage"))
    try:
        assert doc.form_fields() == []
    finally:
        doc.close()


def test_listing_does_not_change_the_file(engine: Engine, fixture_pdf, tmp_path: Path) -> None:
    src = fixture_pdf("form_fields")
    path = tmp_path / src.name
    path.write_bytes(src.read_bytes())
    before = path.read_bytes()
    doc = engine.open(path)
    try:
        doc.form_fields()
    finally:
        doc.close()
    assert path.read_bytes() == before
