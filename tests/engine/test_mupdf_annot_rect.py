"""Annotation rects the engine reads back from the stored /Rect (MuPDF backend only).

PyMuPDF 2.3 changed ``annot.rect`` to /Rect minus /RD, so a square or circle written by another
program with a large /RD read back inset, and the engine shrank it on every edit. These tests
write /RD or a broken /Rect with raw PyMuPDF calls, which is why they live in a ``test_mupdf_*``
file. Contract tests for the same behaviour are in test_annotations_write.py.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pymupdf
import pytest

from pdfeditor.engine.base import Engine
from pdfeditor.model.annotations import AnnotationModel, AnnotationType
from pdfeditor.model.color import Color
from pdfeditor.model.geometry import Point, Quad, Rect
from tests.hostcheck import record

RED = Color(1, 0, 0)
BLUE = Color(0, 0, 1)
BOX = Rect(100, 100, 200, 160)


def _open(engine: Engine, fixture_pdf, tmp_path: Path, name: str = "text_multipage"):
    path = tmp_path / f"{name}.pdf"
    shutil.copy2(fixture_pdf(name), path)
    return engine.open(path), path


def _assert_rect(actual: Rect, expected: tuple[float, float, float, float]) -> None:
    got = (actual.x0, actual.y0, actual.x1, actual.y1)
    assert got == pytest.approx(expected, abs=0.01)


@pytest.mark.parametrize(
    "kind", [AnnotationType.SQUARE, AnnotationType.CIRCLE], ids=["square", "circle"]
)
def test_foreign_rd_box_reads_back_the_full_rect(
    engine: Engine, fixture_pdf, tmp_path: Path, kind: AnnotationType
) -> None:
    doc, path = _open(engine, fixture_pdf, tmp_path)
    page = doc.page(0)
    stored = page.add_annotation(AnnotationModel(kind, 0, BOX, color=RED, border_width=2))
    doc.fz.xref_set_key(stored.id, "RD", "[5 5 5 5]")  # as another writer may store it
    read = next(a for a in page.annotations() if a.name == stored.name)
    _assert_rect(read.rect, (100, 100, 200, 160))

    stored_rect_before = doc.fz.xref_get_key(stored.id, "Rect")
    updated = page.update_annotation(dataclasses.replace(read, color=BLUE))
    _assert_rect(updated.rect, (100, 100, 200, 160))
    # an update with an unchanged box writes the same /Rect bytes
    assert doc.fz.xref_get_key(stored.id, "Rect") == stored_rect_before

    doc.save()
    doc.close()
    # the page is 595 x 792 with its crop box at the origin: PDF y = 792 - visible y
    height = pymupdf.open(path)[0].mediabox.y1
    subtype = f"/{kind.value}"
    record("annot_keys_pikepdf", path, subtype=subtype, present=["/Rect"])
    record(
        "annot_rect_pikepdf",
        path,
        page=0,
        subtype=subtype,
        rect=[100, height - 160, 200, height - 100],
        tol=0.01,
    )
    again = engine.open(path)
    reopened = next(a for a in again.page(0).annotations() if a.name == stored.name)
    _assert_rect(reopened.rect, (100, 100, 200, 160))
    again.close()


@pytest.mark.parametrize("value", ["null", "[1 2 3]", "[100 682 200 abc]"])
def test_malformed_rect_reads_as_annot_rect(
    engine: Engine, fixture_pdf, tmp_path: Path, value: str
) -> None:
    doc, _ = _open(engine, fixture_pdf, tmp_path)
    page = doc.page(0)
    stored = page.add_annotation(AnnotationModel(AnnotationType.SQUARE, 0, BOX, color=RED))
    doc.fz.xref_set_key(stored.id, "Rect", value)
    raw = next(a for a in page.fz.annots() if a.xref == stored.id).rect
    read = next(a for a in page.annotations() if a.name == stored.name)
    _assert_rect(read.rect, (raw.x0, raw.y0, raw.x1, raw.y1))
    doc.close()


def test_vertex_types_read_the_rect_annot_rect_reads(
    engine: Engine, fixture_pdf, tmp_path: Path
) -> None:
    doc, _ = _open(engine, fixture_pdf, tmp_path)
    page = doc.page(0)
    added = [
        page.add_annotation(
            AnnotationModel(
                AnnotationType.LINE,
                0,
                Rect(0, 0, 0, 0),
                color=RED,
                vertices=(Point(100, 300), Point(200, 350)),
            )
        ),
        page.add_annotation(
            AnnotationModel(
                AnnotationType.POLYGON,
                0,
                Rect(0, 0, 0, 0),
                color=BLUE,
                vertices=(Point(100, 400), Point(200, 410), Point(150, 480)),
            )
        ),
        page.add_annotation(
            AnnotationModel(
                AnnotationType.POLYLINE,
                0,
                Rect(0, 0, 0, 0),
                color=BLUE,
                vertices=(Point(300, 400), Point(350, 460), Point(400, 420)),
            )
        ),
        page.add_annotation(
            AnnotationModel(
                AnnotationType.INK,
                0,
                Rect(0, 0, 0, 0),
                color=RED,
                ink=((Point(350, 300), Point(400, 330), Point(450, 320)),),
            )
        ),
        page.add_annotation(
            AnnotationModel(
                AnnotationType.HIGHLIGHT,
                0,
                Rect(0, 0, 0, 0),
                color=Color(1, 0.92, 0),
                quads=(Quad.from_rect(Rect(100, 630, 250, 645)),),
            )
        ),
    ]
    raw = {a.xref: a.rect for a in page.fz.annots()}
    for stored in added:
        expected = raw[stored.id]
        _assert_rect(stored.rect, (expected.x0, expected.y0, expected.x1, expected.y1))
    doc.close()
