"""Give the comments of a test copy of the ``annotations`` fixture the names the tests use.

PyMuPDF 2.3 gives an unnamed annotation a random /NM for each generated file (2.2 gave
``fitz-A0``, ``fitz-A1``, ...). The tests address the comments by position, so the copy's
comments are renamed ``fitz-A0`` to ``fitz-A5`` in /Annots order; this touches only the test
copy, never the fixture.
"""

from __future__ import annotations

from pathlib import Path

import pikepdf


def canonical_comment_names(path: Path) -> None:
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        annots = pdf.pages[0].obj.get("/Annots", [])
        named = [annot for annot in annots if "/NM" in annot]
        assert len(named) == 6, f"expected six named comments in {path}, found {len(named)}"
        for index, annot in enumerate(named):
            annot.NM = pikepdf.String(f"fitz-A{index}")
        pdf.save(path)
