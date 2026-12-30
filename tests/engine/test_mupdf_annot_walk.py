"""The annotation read: one pass over the list, and ranged reads (design 1025 2.4, D7).

The contract tests (``engine`` fixture) pin what a ranged read returns; the spies pin how it reads,
so a return to ``Page.annots()`` (one lookup from the head per annotation, quadratic) fails here
without any timing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pymupdf
import pytest

from pdfeditor.engine.base import Engine
from pdfeditor.engine.mupdf.page import MuPage
from pdfeditor.model.annotations import AnnotationType


@pytest.fixture
def walk_pdf(fixture_pdf: Callable[[str], Path]) -> Path:
    # Page 1: a form field, a note with a popup, a square, a link, a highlight, a second field,
    # an ink mark. Page 2: no annotations. Page 3: a square, a redaction mark, a square.
    return fixture_pdf("annotations_walk")


@pytest.mark.parametrize(
    "start, limit",
    [(0, None), (0, 0), (0, 1), (0, 3), (2, 2), (3, None), (4, 100), (100, 5), (1, 0)],
)
def test_ranged_read_is_a_slice_of_the_full_read(
    engine: Engine, walk_pdf: Path, start: int, limit: int | None
) -> None:
    """Start at 0, limit past the end, a start past the end, and an empty limit all agree with
    slicing the full list, on a page with several annotation types (widgets and links included
    in the file, not in the list)."""
    opened = engine.open(walk_pdf)
    try:
        for index in range(opened.page_count):
            page = opened.page(index)
            full = page.annotations()
            expected = full[start:] if limit is None else full[start : start + limit]
            assert page.annotations(start=start, limit=limit) == expected
    finally:
        opened.close()


def test_one_page_lists_the_kinds_the_fixture_holds(engine: Engine, walk_pdf: Path) -> None:
    """Links, popups and widgets are left out of the list, as ``annots()`` leaves them out."""
    opened = engine.open(walk_pdf)
    try:
        types = [a.type for a in opened.page(0).annotations()]
    finally:
        opened.close()
    assert types == [
        AnnotationType.TEXT,
        AnnotationType.SQUARE,
        AnnotationType.HIGHLIGHT,
        AnnotationType.INK,
    ]


@pytest.mark.parametrize(
    "kinds",
    [
        {AnnotationType.REDACT},
        {AnnotationType.SQUARE},
        {AnnotationType.SQUARE, AnnotationType.TEXT},
    ],
)
def test_type_filter_keeps_the_order_and_counts_into_the_kept_list(
    engine: Engine, walk_pdf: Path, kinds: set[AnnotationType]
) -> None:
    opened = engine.open(walk_pdf)
    try:
        for index in range(opened.page_count):
            page = opened.page(index)
            kept = [a for a in page.annotations() if a.type in kinds]
            for start, limit in [(0, None), (1, 1), (0, 1), (5, 2)]:
                got = page.annotations(start=start, limit=limit, types=frozenset(kinds))
                stop = None if limit is None else start + limit
                assert got == kept[start:stop]
    finally:
        opened.close()


def test_empty_page_reads_empty(engine: Engine, walk_pdf: Path) -> None:
    opened = engine.open(walk_pdf)
    try:
        page = opened.page(1)
        assert page.annotations() == []
        assert page.annotations(start=0, limit=5) == []
        assert page.annotations(start=3, limit=None, types=frozenset({AnnotationType.SQUARE})) == []
    finally:
        opened.close()


def test_negative_start_or_limit_is_refused(engine: Engine, walk_pdf: Path) -> None:
    opened = engine.open(walk_pdf)
    try:
        page = opened.page(0)
        with pytest.raises(ValueError):
            page.annotations(start=-1)
        with pytest.raises(ValueError):
            page.annotations(limit=-1)
    finally:
        opened.close()


def test_one_pass_order_is_annots_order(walk_pdf: Path) -> None:
    """The ids (xrefs) of the one-pass read are the ids ``Page.annots()`` gives, in the same
    order, on a page that has widgets and links between its annotations (PyMuPDF, as a check)."""
    from pdfeditor.engine.registry import get_engine

    opened = get_engine("mupdf").open(walk_pdf)
    try:
        doc = pymupdf.open(walk_pdf)
        try:
            for index in range(doc.page_count):
                expected = [a.xref for a in doc.load_page(index).annots()]
                assert [a.id for a in opened.page(index).annotations()] == expected
        finally:
            doc.close()
    finally:
        opened.close()


def test_full_read_and_ranged_read_never_call_load_annot(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, walk_pdf: Path
) -> None:
    """``Page.annots()`` calls ``load_annot`` once per annotation, and each call looks the
    annotation up from the list head. The one-pass read must not call it at all."""
    calls: list[int] = []
    original = pymupdf.Page.load_annot

    def counting(self: pymupdf.Page, ident: Any) -> Any:
        calls.append(1)
        return original(self, ident)

    monkeypatch.setattr(pymupdf.Page, "load_annot", counting)
    opened = engine.open(walk_pdf)
    try:
        page = opened.page(0)
        page.annotations()
        page.annotations(start=1, limit=2)
        page.annotations(types=frozenset({AnnotationType.SQUARE}))
    finally:
        opened.close()
    assert calls == []


def test_ranged_read_converts_only_its_slice(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, walk_pdf: Path
) -> None:
    """A window converts at most ``limit`` annotations, so a page is read in ranges without any
    annotation being converted twice in one call. Counted on the MuPDF page's converter."""
    converted: list[int] = []
    original = MuPage._annot_model

    def counting(self: MuPage, annot: Any) -> Any:
        converted.append(annot.xref)
        return original(self, annot)

    monkeypatch.setattr(MuPage, "_annot_model", counting)
    opened = engine.open(walk_pdf)
    try:
        page = opened.page(0)
        assert len(page.annotations(start=1, limit=2)) == 2
        assert len(converted) == 2
        converted.clear()
        assert (
            len(page.annotations(start=0, limit=3, types=frozenset({AnnotationType.SQUARE}))) == 1
        )
        assert len(converted) == 1
    finally:
        opened.close()


def test_read_then_save_replaces_the_file(engine: Engine, walk_pdf: Path, tmp_path: Path) -> None:
    """The one-pass walk must not keep the document open: a save then replaces the file on
    Windows, where an open file cannot be replaced (a full read and a ranged read both)."""
    path = tmp_path / "walked.pdf"
    path.write_bytes(walk_pdf.read_bytes())
    opened = engine.open(path)
    try:
        for index in range(opened.page_count):
            opened.page(index).annotations()
            opened.page(index).annotations(start=0, limit=1)
        opened.save()
    finally:
        opened.close()


def test_failing_walk_falls_back_to_annots(
    monkeypatch: pytest.MonkeyPatch,
    engine: Engine,
    walk_pdf: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If the one-pass walk raises on its first low-level step, the read falls back to
    ``Page.annots()`` and returns the same list the walk would, for each window. The fallback
    is logged at DEBUG."""
    opened = engine.open(walk_pdf)
    try:
        page = opened.page(0)
        windows = [
            {},
            {"start": 1, "limit": 2},
            {"types": frozenset({AnnotationType.SQUARE})},
        ]
        expected = [page.annotations(**kw) for kw in windows]

        original = pymupdf.mupdf.pdf_next_annot
        calls: list[int] = []

        def flaky(annot: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("walk step failed")
            return original(annot)

        monkeypatch.setattr(pymupdf.mupdf, "pdf_next_annot", flaky)
        caplog.set_level(logging.DEBUG, logger="pdfeditor.engine.mupdf.page")
        for kw, want in zip(windows, expected, strict=True):
            calls.clear()
            assert page.annotations(**kw) == want
            assert calls, "the walk was not attempted"
        assert any(
            r.levelno == logging.DEBUG and "annots()" in r.getMessage() for r in caplog.records
        )
    finally:
        opened.close()


def test_type_filter_error_propagates_and_does_not_fall_back(
    engine: Engine, walk_pdf: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An error raised by the caller's ``types`` filter is not a walk failure: it reaches the
    caller, and no fallback is logged."""

    class ExplodingTypes:
        def __contains__(self, item: object) -> bool:
            raise RuntimeError("filter failed")

    opened = engine.open(walk_pdf)
    try:
        page = opened.page(0)
        caplog.set_level(logging.DEBUG, logger="pdfeditor.engine.mupdf.page")
        with pytest.raises(RuntimeError, match="filter failed"):
            page.annotations(types=cast(frozenset[AnnotationType], ExplodingTypes()))
    finally:
        opened.close()
    assert not any("annots()" in r.getMessage() for r in caplog.records)
