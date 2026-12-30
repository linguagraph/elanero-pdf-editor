"""embedded_files() reads each attachment once, and gives PyMuPDF's list (#1025 slice 3, D9).

embfile_info looks each name up in the whole /EmbeddedFiles array, so the old list cost grew with
the square of the attachment count. The backend walks the flat array once. The reference here is
the old construction: embfile_names with embfile_info for each name. The spy makes a call to
embfile_info or its low-level helper fail the test.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from pdfeditor.engine.mupdf.document import open_document
from pdfeditor.model.metadata import EmbeddedFile


def _reference(fz: pymupdf.Document) -> list[EmbeddedFile]:
    """The list the old embedded_files built, from PyMuPDF's own name and info reads."""
    out = []
    for name in fz.embfile_names():
        info = fz.embfile_info(name)
        out.append(
            EmbeddedFile(
                name=name,
                filename=info.get("ufilename") or info.get("filename") or name,
                size=int(info.get("size") or info.get("length") or 0),
                description=info.get("description") or "",
            )
        )
    return out


@pytest.mark.parametrize("name", ["attachments", "attachments_many", "outline", "images"])
def test_embedded_files_equal_the_pymupdf_reads(
    name: str, fixture_pdf: Callable[[str], Path]
) -> None:
    document = open_document(fixture_pdf(name), None)
    try:
        expected = _reference(document._fz)
        assert document.embedded_files() == expected
    finally:
        document.close()


def test_entries_keep_the_name_tree_order(fixture_pdf: Callable[[str], Path]) -> None:
    document = open_document(fixture_pdf("attachments_many"), None)
    try:
        files = document.embedded_files()
    finally:
        document.close()
    # PyMuPDF escapes a name byte by byte, so the UTF-8 of an umlaut reads back as two Latin-1
    # characters. The list keeps that, as it did before.
    assert [f.name for f in files] == ["zeta", "a\\b(c)", "Bericht \u00c3\u00b6", "alpha", "mid"]
    assert [f.size for f in files] == [3, 17, 1200, 1, 64]
    assert [f.filename for f in files] == [
        "zeta.txt",
        "a\\b(c).txt",
        "Bericht.bin",
        "alpha.txt",
        "mid.dat",
    ]
    assert [f.description for f in files] == [
        "Last by name",
        "Escapes",
        "Umlaut",
        "alpha",
        "Middle",
    ]


def test_a_document_without_attachments_gives_an_empty_list(
    fixture_pdf: Callable[[str], Path],
) -> None:
    document = open_document(fixture_pdf("outline"), None)
    try:
        assert document.embedded_files() == []
    finally:
        document.close()


def test_the_per_entry_pymupdf_lookup_is_not_called(
    fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    document = open_document(fixture_pdf("attachments_many"), None)
    try:
        expected = _reference(document._fz)

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("embfile_info must not be called")

        monkeypatch.setattr(pymupdf.Document, "embfile_info", refuse)
        monkeypatch.setattr(pymupdf.Document, "_embfile_info", refuse)
        assert document.embedded_files() == expected
    finally:
        document.close()
