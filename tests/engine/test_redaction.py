"""Contract tests for redaction and sanitization, plus the leak-checking verification service."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path

import pytest

from pdfeditor.core.session import DocumentSession
from pdfeditor.engine import base
from pdfeditor.engine.base import Engine, SaveOptions
from pdfeditor.model.annotations import AnnotationType
from pdfeditor.model.color import Color
from pdfeditor.model.geometry import Quad, Rect
from pdfeditor.model.objects import ObjectType
from pdfeditor.model.redaction import ImageRedaction, RedactOptions, SanitizeOptions
from pdfeditor.services.redaction import (
    MarkStyle,
    find_sensitive,
    luhn_ok,
    mark_areas,
    mark_for_area,
    mark_for_hit,
    redaction_marks,
    verify,
)
from pdfeditor.services.text import TextIndexCache
from tests.hostcheck import record


class _Cache:
    """Minimal TextIndexCache stand-in bound to a bare Document (no session needed)."""

    def __init__(self, doc) -> None:
        from pdfeditor.services.text import PageTextIndex

        self._doc = doc
        self._index = PageTextIndex
        self.session = type("S", (), {"page_count": doc.page_count})()

    def get(self, page: int):
        return self._index(self._doc.page(page).text_page(with_chars=True))


@pytest.fixture
def redactor(engine: Engine) -> Engine:
    if not engine.capabilities.redact:
        pytest.skip("engine can't redact")
    return engine


def _open(engine: Engine, fixture_pdf, tmp_path: Path, name: str = "sensitive"):
    path = tmp_path / f"{name}.pdf"
    shutil.copy2(fixture_pdf(name), path)
    return engine.open(path), path


def _text(doc) -> str:
    return doc.page(0).text_page(with_chars=False).text


def test_presets_find_personal_data(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path)
    cache = _Cache(doc)
    found = {
        h.text
        for h in find_sensitive(
            cache,
            [
                "Email addresses",
                "Credit card numbers",
                "IBAN",
                "US Social Security numbers",
                "Phone numbers",
            ],
        )
    }
    assert "jane.example@example.com" in found
    assert "4111 1111 1111 1111" in found
    assert any(t.startswith("DE89 3704") for t in found)
    assert "123-45-6789" in found
    assert any("555" in t for t in found)
    assert luhn_ok("4111 1111 1111 1111") and not luhn_ok("4111 1111 1111 1112")
    doc.close()


def test_mark_apply_verify(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, path = _open(redactor, fixture_pdf, tmp_path)
    page = doc.page(0)
    hits = find_sensitive(_Cache(doc), ["Email addresses", "US Social Security numbers"])
    style = MarkStyle(fill=Color(0, 0, 0), overlay_text="REDACTED")
    marks = [page.add_annotation(mark_for_hit(h, style)) for h in hits]
    assert all(m.type is AnnotationType.REDACT and m.overlay_text == "REDACTED" for m in marks)
    areas = {0: [r for m in marks for r in mark_areas(m)]}
    assert "jane.example@example.com" in _text(doc)  # marks alone remove nothing
    applied = doc.page(0).apply_redactions(None, RedactOptions())
    assert applied == len(marks)
    text = _text(doc)
    assert "jane.example" not in text and "123-45-6789" not in text
    assert "Public paragraph that must survive." in text and "Card: 4111" in text
    report = verify(doc, areas, overlay_texts=["REDACTED"])
    assert report.ok, report.leaks
    assert not verify(doc, areas).ok  # without knowing the label, it looks like a leak
    assert report.images_checked == 1  # the background image under the text was blanked
    assert not [a for a in doc.page(0).annotations() if a.type is AnnotationType.REDACT]
    doc.save(options=SaveOptions(garbage=4))
    doc.close()
    assert b"jane.example" not in path.read_bytes()
    record("page0_contents_lack_pikepdf", path, needle="jane.example")


def test_multi_line_text_mark(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    """A mark over text on two lines keeps one quad per line (adding one used to fail)."""
    from pdfeditor.model.geometry import Quad

    doc, path = _open(redactor, fixture_pdf, tmp_path)
    index = _Cache(doc).get(0)
    first_line_end = index.line_range(0)[1]
    rects = index.rects(0, first_line_end + 7)  # "Customer: Jane Example" and "Email: "
    assert len(rects) >= 2
    box = rects[0]
    for r in rects[1:]:
        box = box.union(r)
    mark = mark_for_area(0, box)
    mark.quads = tuple(Quad.from_rect(r) for r in rects)
    added = doc.page(0).add_annotation(mark)
    assert added.type is AnnotationType.REDACT
    assert doc.page(0).apply_redactions(None, RedactOptions()) == 1
    text = _text(doc)
    assert "Customer" not in text and "Jane Example" not in text  # leak check
    assert "Phone: +1 (555) 010-7788" in text  # the next line is untouched
    doc.save(options=SaveOptions(garbage=4))
    doc.close()
    record("page_count_pikepdf", path, pages=1)


def test_selective_apply_keeps_other_marks(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path)
    page = doc.page(0)
    hits = find_sensitive(_Cache(doc), ["Email addresses", "US Social Security numbers"])
    email, ssn = (page.add_annotation(mark_for_hit(h)) for h in hits)
    assert doc.page(0).apply_redactions([email.id], RedactOptions()) == 1
    text = _text(doc)
    assert "jane.example" not in text and "123-45-6789" in text
    remaining = [a for a in doc.page(0).annotations() if a.type is AnnotationType.REDACT]
    assert [a.name for a in remaining] == [ssn.name]  # the other mark is still pending
    doc.close()


def test_verification_catches_leaks(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path)
    page = doc.page(0)
    (image,) = (o for o in page.content_objects() if o.type is ObjectType.IMAGE)
    area = Rect(image.bbox.x0 + 10, image.bbox.y0 + 5, image.bbox.x0 + 200, image.bbox.y0 + 30)
    mark = page.add_annotation(mark_for_area(0, area))
    # apply with images left alone and text kept: both kinds of leak must be reported
    doc.page(0).apply_redactions([mark.id], RedactOptions(images=ImageRedaction.NONE, text=False))
    report = verify(doc, {0: [area]})
    assert not report.ok
    assert any("text" in leak for leak in report.leaks) and any(
        "image" in leak for leak in report.leaks
    )
    doc.close()


def test_sanitize_removes_hidden_data(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, path = _open(redactor, fixture_pdf, tmp_path)
    report = doc.sanitize(SanitizeOptions())
    joined = " | ".join(report)
    for expected in (
        "comment",
        "properties",
        "XMP",
        "JavaScript",
        "attached",
        "link",
        "hidden text",
    ):
        assert expected in joined, (expected, report)
    info = doc.info()
    assert not info.has_javascript and not info.has_xmp
    assert doc.embedded_files() == [] and doc.page(0).links() == []
    assert doc.metadata().author == "" and doc.page(0).annotations() == []
    assert "invisible OCR layer" not in _text(doc)
    assert "Public paragraph that must survive." in _text(doc)
    doc.save(options=SaveOptions(garbage=4))
    doc.close()
    raw = path.read_bytes()
    assert b"secret attachment" not in raw and b"app.alert" not in raw
    again = redactor.open(path)
    assert "Jane Example" in _text(again)  # visible content isn't touched by sanitizing
    again.close()


def test_text_edit_preserves_pending_marks(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path, "mixed_content")
    page = doc.page(0)
    before = [a for a in page.annotations() if a.type is AnnotationType.REDACT]
    heading = next(o for o in page.content_objects() if o.type is ObjectType.TEXT)
    page.replace_text(heading.key, "Edited heading")
    after = [a for a in doc.page(0).annotations() if a.type is AnnotationType.REDACT]
    assert len(after) == len(before) == 1
    assert after[0].rect.intersects(before[0].rect)
    doc.close()


# -- hidden layers and off-page text ------------------------------------------------------------
def _reference(path: Path) -> str:
    """The fixture as base64: a check renders it to compare the saved pages with the original."""
    return base64.b64encode(path.read_bytes()).decode("ascii")


def test_sanitize_removes_hidden_layers(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, path = _open(redactor, fixture_pdf, tmp_path, "hidden_layers")
    original = fixture_pdf("hidden_layers")
    record("doc_text_contains_pdfium", original, text="secret")  # pdfium extracts hidden text
    report = doc.sanitize(SanitizeOptions(comments=False))
    layer_line = next(r for r in report if "hidden layer" in r)
    assert '"Secret layer"' in layer_line and "6 content section(s)" in layer_line
    assert [layer.name for layer in doc.layers()] == ["Shown layer"]
    doc.save(options=SaveOptions(garbage=4))
    doc.close()
    record("doc_text_lacks_pdfium", path, text="secret", fold_case=True)
    for visible in ("Always visible", "On the shown layer", "Visible form text", "Visible footer"):
        record("doc_text_contains_pdfium", path, text=visible)
    record("streams_lack_pikepdf", path, needle="secret")
    assert b"Secret layer" not in path.read_bytes()
    record("same_pages_as_pdfium", path, reference=_reference(original))
    record("ocg_count_pikepdf", path, count=1)
    again = redactor.open(path)
    assert "Always visible" in _text(again)
    again.close()


def test_sanitize_removes_off_page_text(redactor: Engine, fixture_pdf, tmp_path: Path) -> None:
    doc, path = _open(redactor, fixture_pdf, tmp_path, "off_page_text")
    original = fixture_pdf("off_page_text")
    record("doc_text_contains_pdfium", original, text="Far left secret")
    report = doc.sanitize(SanitizeOptions())
    assert any("off-page text" in r for r in report), report
    doc.save(options=SaveOptions(garbage=4))
    doc.close()
    record("doc_text_lacks_pdfium", path, text="secret", fold_case=True)
    record("doc_text_count_pdfium", path, text="Visible text stays", count=2)
    record("doc_text_count_pdfium", path, text="Stradd", count=2)  # glyphs partly inside the crop
    record("doc_text_lacks_pdfium", path, text="Straddle")
    record("streams_lack_pikepdf", path, needle="secret")
    record("same_pages_as_pdfium", path, reference=_reference(original))
    record("page_count_pikepdf", path, pages=2)


def test_sanitize_options_keep_layers_and_off_page_text(
    redactor: Engine, fixture_pdf, tmp_path: Path
) -> None:
    keep = SanitizeOptions(hidden_layers=False, off_page_text=False)
    for name, needle in (("hidden_layers", "Hidden layer secret"), ("off_page_text", "Far left")):
        doc, path = _open(redactor, fixture_pdf, tmp_path, name)
        report = doc.sanitize(keep)
        assert not any("hidden layer" in r or "off-page" in r for r in report)
        doc.save(options=SaveOptions(garbage=4))
        doc.close()
        record("doc_text_contains_pdfium", path, text=needle)


def test_sanitize_without_layers_or_off_page_text_reports_nothing(
    redactor: Engine, fixture_pdf, tmp_path: Path
) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path, "sensitive")
    report = doc.sanitize(SanitizeOptions())
    assert not any("hidden layer" in r or "off-page" in r for r in report)
    doc.close()


def test_verify_checks_each_line_of_a_multi_line_mark(
    redactor: Engine, fixture_pdf, tmp_path: Path
) -> None:
    """Text between the lines of a mark isn't under it (issue #165): only the line areas count."""
    doc, _ = _open(redactor, fixture_pdf, tmp_path)
    lines = _Cache(doc).get(0)
    starts = [0, 23, 55]  # "Customer", "Email", "Phone" lines of the sensitive fixture
    line_rects = [lines.rects(*lines.line_range(s))[0] for s in starts]
    # Mark the first and third lines only; "Email: ..." sits between them.
    mark = mark_for_area(0, line_rects[0].union(line_rects[2]))
    mark.quads = (Quad.from_rect(line_rects[0]), Quad.from_rect(line_rects[2]))
    doc.page(0).add_annotation(mark)
    (read_back,) = redaction_marks(doc)  # read back from the engine, as the app does
    assert len(read_back.quads) == 2
    areas = {0: mark_areas(read_back)}
    assert doc.page(0).apply_redactions(None, RedactOptions()) == 1
    text = _text(doc)
    assert "Customer" not in text and "Phone" not in text
    assert "jane.example@example.com" in text  # the line between the marked lines survives
    assert verify(doc, areas).ok  # so it isn't a leak
    # The same lines as one box would cover that surviving email line: the fallback reports it.
    assert not verify(doc, {0: [read_back.rect]}).ok
    doc.close()

    # Text under a line of a mark that isn't applied yet is still a leak.
    (tmp_path / "unapplied").mkdir()
    doc, _ = _open(redactor, fixture_pdf, tmp_path / "unapplied")
    under = mark_for_area(0, line_rects[0])
    under.quads = (Quad.from_rect(line_rects[0]),)
    doc.page(0).add_annotation(under)
    (read_back,) = redaction_marks(doc)
    report = verify(doc, {0: mark_areas(read_back)})
    assert not report.ok and "Customer" in report.leaks[0]
    doc.close()


def test_find_sensitive_reports_withheld_page_once(
    redactor: Engine, fixture_pdf, tmp_path: Path, monkeypatch
) -> None:
    _, path = _open(redactor, fixture_pdf, tmp_path)
    session = DocumentSession.open(path)
    try:
        monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 10)  # every page is now over the limit
        skipped: list[int] = []
        hits = find_sensitive(
            TextIndexCache(session), ["Email addresses", "Dates"], skipped=skipped
        )
        assert hits == []
        assert skipped == list(range(session.page_count))  # two patterns, each page listed once
    finally:
        session.close()


def test_verify_reports_withheld_page_as_unverified(
    redactor: Engine, fixture_pdf, tmp_path: Path, monkeypatch
) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path)
    area = Rect(10, 10, 200, 40)
    monkeypatch.setattr(base, "MAX_PAGE_TEXT_CHARS", 10)
    report = verify(doc, {0: [area]})
    assert report.leaks == []  # the text was never read, so nothing is claimed about it
    assert any("text couldn't be checked" in u for u in report.unverified)
    assert report.text_unchecked == [1]
    assert not report.ok  # a withheld page must never pass the check
    doc.close()


def test_verify_ok_when_every_page_is_under_the_limit(
    redactor: Engine, fixture_pdf, tmp_path: Path
) -> None:
    doc, _ = _open(redactor, fixture_pdf, tmp_path)
    report = verify(doc, {0: [Rect(10, 10, 200, 40)]})
    assert report.text_unchecked == []
    assert report.ok
    doc.close()
