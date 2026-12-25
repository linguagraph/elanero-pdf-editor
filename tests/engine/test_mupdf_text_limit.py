"""The page-text size gate in the MuPDF backend (issue #1026, slice 1).

The limit is lowered with monkeypatch and the pages are built in the test, so no large file is
committed. The spy checks the refusal happens before the expansion into Python objects.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from pdfeditor.engine import base
from pdfeditor.engine.base import TextTooLarge
from pdfeditor.engine.mupdf.document import MuDocument, open_document

pytestmark = pytest.mark.desktop_only


def _page_with_text(path: Path, lines: int) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for i in range(lines):
        page.insert_text((36, 40 + 12 * (i % 60)), f"Line {i} of the synthetic page text.")
    doc.save(path)
    doc.close()
    return path


def _open(path: Path) -> MuDocument:
    doc = open_document(path, None)
    assert isinstance(doc, MuDocument)
    return doc


def test_over_limit_page_is_refused_in_both_modes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 100)
    doc = _open(_page_with_text(tmp_path / "long.pdf", lines=20))
    try:
        for with_chars in (True, False):
            with pytest.raises(TextTooLarge) as info:
                doc.page(0).text_page(with_chars=with_chars)
            assert info.value.page_index == 0
            assert info.value.limit == 100
            assert info.value.chars > 100
            assert "page 1" in str(info.value)
    finally:
        doc.close()


def test_refusal_happens_before_the_text_is_expanded(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 100)
    doc = _open(_page_with_text(tmp_path / "long.pdf", lines=20))
    calls: list[str] = []
    real_get_text = pymupdf.Page.get_text

    def spy(self, option="text", *args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(option)
        return real_get_text(self, option, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", spy)
    try:
        with pytest.raises(TextTooLarge):
            doc.page(0).text_page(with_chars=True)
    finally:
        doc.close()
    assert "rawdict" not in calls
    assert "dict" not in calls


def test_page_under_the_limit_gives_the_same_text(tmp_path: Path, monkeypatch) -> None:
    path = _page_with_text(tmp_path / "short.pdf", lines=3)
    doc = _open(path)
    try:
        default = doc.page(0).text_page()
        monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 10**9)
        assert doc.page(0).text_page() == default
        assert "Line 2 of the synthetic page text." in default.text
    finally:
        doc.close()


def test_scan_info_refuses_an_over_limit_page(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 100)
    doc = _open(_page_with_text(tmp_path / "long.pdf", lines=20))
    try:
        with pytest.raises(TextTooLarge):
            doc.page(0).scan_info()
    finally:
        doc.close()
