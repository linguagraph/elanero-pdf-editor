"""Blank documents: the service (create_blank) and the round trip of the design (issue #1122).

A created document is edited with the content actions, saved to a new file, reopened and read
back. The saved file must open in pikepdf and render in pypdfium2: the checks run through
``tests.hostcheck.record`` so Pyodide can replay them on host CPython.
"""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from PIL import Image

from pdfeditor.actions import content
from pdfeditor.actions.content import AddImage, AddShape, AddText
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.base import Engine
from pdfeditor.engine.registry import get_engine
from pdfeditor.model.color import BLACK
from pdfeditor.model.geometry import Rect
from pdfeditor.model.objects import ShapeKind, ShapeSpec, TextStyle
from pdfeditor.model.page_size import LETTER, PageSize
from pdfeditor.services.blank import MAX_NEW_PAGES, NotSupported, create_blank
from tests.hostcheck import record

TEXT = "Hello blank page"


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (20, 20), (0, 200, 0)).save(buf, format="PNG")
    return buf.getvalue()


def test_creates_pages_of_the_given_size() -> None:
    engine = get_engine()
    with ENGINE_LOCK:
        doc = create_blank(engine, LETTER, pages=3)
        try:
            assert doc.page_count == 3
            for index in range(3):
                assert doc.page(index).rect.width == pytest.approx(612)
                assert doc.page(index).rect.height == pytest.approx(792)
        finally:
            doc.close()


def test_one_page_is_the_default_and_a_custom_size_is_kept() -> None:
    engine = get_engine()
    size = PageSize.from_units(100, 200, "mm")
    with ENGINE_LOCK:
        doc = create_blank(engine, size)
        try:
            assert doc.page_count == 1
            assert doc.page(0).rect.width == pytest.approx(size.width)
            assert doc.page(0).rect.height == pytest.approx(size.height)
        finally:
            doc.close()


@pytest.mark.parametrize("pages", [0, MAX_NEW_PAGES + 1])
def test_page_count_outside_the_bounds_is_refused(pages: int) -> None:
    with pytest.raises(ValueError, match="1 to 100 pages"):
        create_blank(get_engine(), LETTER, pages=pages)


def test_a_bad_size_is_refused_before_a_document_is_made() -> None:
    with pytest.raises(ValueError, match="between 3 and 14,400 points"):
        create_blank(get_engine(), PageSize(2, 792))


def test_engine_without_page_ops_is_refused() -> None:
    fake = cast(Engine, SimpleNamespace(capabilities=SimpleNamespace(page_ops=False)))
    with pytest.raises(NotSupported, match="can't add pages"):
        create_blank(fake, LETTER)


def test_round_trip_edit_save_reopen_and_read_back(tmp_path: Path) -> None:
    engine = get_engine()
    with ENGINE_LOCK:
        doc = create_blank(engine, LETTER, pages=2)
    session = DocumentSession(doc, engine)
    try:
        content.add_text(session, AddText(0, Rect(72, 72, 400, 100), TEXT, TextStyle()))
        content.add_image(session, AddImage(0, Rect(100, 200, 200, 300), _png()))
        content.add_shape(
            session,
            AddShape(
                0,
                ShapeSpec(ShapeKind.RECTANGLE, Rect(100, 400, 300, 500), stroke=None, fill=BLACK),
            ),
        )
        saved = session.save(tmp_path / "new-blank.pdf")
    finally:
        with session.lock:
            session.document.close()

    reopened = DocumentSession.open(saved)
    try:
        with reopened.lock:
            assert reopened.document.page_count == 2
            assert reopened.document.page(0).rect.width == pytest.approx(612)
            assert reopened.document.page(0).rect.height == pytest.approx(792)
    finally:
        with reopened.lock:
            reopened.document.close()

    data = saved.read_bytes()
    record("page_count_pikepdf", data, pages=2)
    record("page_size_pikepdf", data, width=612, height=792)
    record("text_contains_pdfium", data, page=0, text=TEXT)
    record("pixel_pdfium", data, page=0, x=200, y=450, dark=True)  # the filled rectangle
    record("pixel_pdfium", data, page=0, x=10, y=10, dark=False)  # the blank margin
