"""The backend's outline walk gives what PyMuPDF's get_toc gives, without its recursion (M6.2).

get_toc recurses once per outline level, so a hostile deep outline makes it raise RecursionError.
The backend walks the same items with an explicit stack; on ordinary outlines the two must agree.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from pdfeditor.engine.mupdf.document import open_document


@pytest.mark.parametrize(
    "name",
    ["outline_irregular", "outline_unsorted", "outline_instruction", "adversarial_long_outline"],
)
def test_outline_entries_match_pymupdf_get_toc(
    name: str, fixture_pdf: Callable[[str], Path]
) -> None:
    document = open_document(fixture_pdf(name), None)
    try:
        expected = [tuple(entry) for entry in document._fz.get_toc(simple=False)]
        got = [(lvl, title, page, info) for lvl, title, page, info in document._outline_entries()]
        assert got == [(e[0], e[1], e[2], e[3]) for e in expected]
        assert expected, "the fixture must have an outline to compare"
    finally:
        document.close()


def test_a_deep_outline_is_walked_without_recursion(fixture_pdf: Callable[[str], Path]) -> None:
    document = open_document(fixture_pdf("adversarial_deep_outline"), None)
    try:
        levels = [level for level, *_ in document._outline_entries()]
        assert levels == list(range(1, 1201))
    finally:
        document.close()


def test_pymupdf_itself_recurses_on_the_deep_outline(fixture_pdf: Callable[[str], Path]) -> None:
    # Documents the reason for the walk: if PyMuPDF stops recursing, this test says so.
    raw = pymupdf.open(str(fixture_pdf("adversarial_deep_outline")))
    with pytest.raises(RecursionError):
        raw.get_toc(simple=False)
