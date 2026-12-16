from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from pdfeditor.engine.base import OutlineSetTooDeep
from pdfeditor.engine.mupdf.document import MuDocument
from pdfeditor.engine.registry import get_engine
from pdfeditor.model.color import Color
from pdfeditor.model.geometry import Rect
from pdfeditor.services.assembly import (
    MergeSource,
    SplitMode,
    SplitPlan,
    extract,
    merge,
    part_names,
    plan_split,
    subset_size,
    write_split,
)
from pdfeditor.services.stamping import (
    HeaderFooter,
    Slot,
    Watermark,
    apply_background,
    apply_header_footer,
    apply_watermark,
    content_bounds,
    expand,
    trimmed_rect,
)
from tests.hostcheck import record

ENGINE = get_engine()


@pytest.fixture
def png(tmp_path: Path) -> Path:
    path = tmp_path / "pic.png"
    Image.new("RGB", (96, 96), (0, 128, 255)).save(path)
    return path


class _Closing:
    """Records close, and delegates everything else to the engine object it wraps."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.closed = False

    def close(self) -> None:
        self.closed = True
        self._inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _SpyEngine:
    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.opened: list[_Closing] = []
        self.created: list[_Closing] = []

    def open(self, path: Path, password: object) -> _Closing:
        doc = _Closing(self._inner.open(path, password))
        self.opened.append(doc)
        return doc

    def new_document(self) -> _Closing:
        out = _Closing(self._inner.new_document())
        self.created.append(out)
        return out

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def test_merge_check_hook_runs_once_per_source_in_order_and_failure_closes_everything(
    fixture_pdf, png: Path
) -> None:
    """The hook gets each source's document (a PDF) or None (an image), in order, before merge
    copies its pages. When it raises, merge propagates the error and closes the source document
    and the output, so nothing is left open or returned."""
    sources = [MergeSource(fixture_pdf("outline")), MergeSource(png)]
    seen: list[tuple[str, bool]] = []

    def record(source: MergeSource, document: object, picture: object) -> None:
        seen.append((source.path.name, document is None))

    doc = merge(ENGINE, sources, check=record)
    assert seen == [("outline.pdf", False), ("pic.png", True)]
    assert doc.page_count > 1  # the outline PDF has several pages, then the picture
    doc.close()

    spy = _SpyEngine(ENGINE)

    def refuse(source: MergeSource, document: object, picture: object) -> None:
        raise RuntimeError("refused by the hook")

    with pytest.raises(RuntimeError, match="refused by the hook"):
        merge(spy, sources, check=refuse)
    assert len(spy.opened) == 1 and spy.opened[0].closed
    assert len(spy.created) == 1 and spy.created[0].closed


def test_merge_pdfs_images_and_bookmarks(fixture_pdf, png: Path) -> None:
    doc = merge(
        ENGINE,
        [
            MergeSource(fixture_pdf("outline"), pages=[4, 5]),  # chapter 3 only
            MergeSource(png),
            MergeSource(fixture_pdf("encrypted"), password="user"),
        ],
    )
    assert doc.page_count == 4
    roots = doc.outline()
    assert [r.title for r in roots] == ["outline", "pic", "encrypted"]
    assert [c.title for c in roots[0].children] == ["Chapter 3"]
    assert roots[0].children[0].dest.page_index == 0
    assert [c.title for c in roots[0].children[0].children] == ["Section 3.1", "Section 3.2"]
    assert roots[1].dest.page_index == 2 and roots[2].dest.page_index == 3
    data = doc.to_bytes()
    doc.close()
    record("page_count_pikepdf", data, pages=4)


def test_merge_refuses_a_source_at_the_outline_limit_before_copying_pages(
    fixture_pdf, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A 1,000-level source gets the stem item above it, so its merged outline would be 1,001 levels.
    # The refusal comes before any page of that source is copied, so the output is never built.
    copied: list[int] = []
    real_insert = MuDocument.insert_pages

    def spy_insert(self: MuDocument, source: Any, pages: Any, at: int) -> None:
        copied.append(at)
        real_insert(self, source, pages, at)

    monkeypatch.setattr(MuDocument, "insert_pages", spy_insert)
    source = MergeSource(fixture_pdf("adversarial_deep_outline"))
    with pytest.raises(OutlineSetTooDeep):
        merge(ENGINE, [source], bookmarks=True)
    assert copied == []

    # The same source without bookmarks nests nothing, so it merges, and the pages are copied.
    doc = merge(ENGINE, [source], bookmarks=False)
    data = doc.to_bytes()
    pages = doc.page_count
    doc.close()
    assert copied == [0]
    record("page_count_pikepdf", data, pages=pages)


def test_split_plans(fixture_pdf) -> None:
    doc = ENGINE.open(fixture_pdf("outline"))
    assert plan_split(doc, SplitMode.EVERY_N_PAGES, pages_per_file=4).groups == [
        [0, 1, 2, 3],
        [4, 5],
    ]
    plan = plan_split(doc, SplitMode.TOP_BOOKMARKS)
    assert plan.groups == [[0, 1], [2, 3], [4, 5]] and plan.names == [
        "Chapter 1",
        "Chapter 2",
        "Chapter 3",
    ]
    assert plan_split(doc, SplitMode.RANGES, ranges=[[0], [2, 3]]).groups == [[0], [2, 3]]
    one = subset_size(ENGINE, doc, [0])
    by_size = plan_split(
        doc,
        SplitMode.MAX_SIZE,
        max_bytes=int(one * 2.2),
        size_of=lambda g: subset_size(ENGINE, doc, g),
    )
    assert all(len(g) >= 1 for g in by_size.groups) and sum(map(len, by_size.groups)) == 6
    assert len(by_size.groups) < 6
    with pytest.raises(ValueError):
        plan_split(doc, SplitMode.MAX_SIZE)
    doc.close()


def test_write_split_and_extract(fixture_pdf, tmp_path: Path) -> None:
    doc = ENGINE.open(fixture_pdf("outline"))
    written = write_split(
        ENGINE, doc, plan_split(doc, SplitMode.TOP_BOOKMARKS), tmp_path / "out", "book"
    )
    assert [p.name for p in written] == [
        "book_Chapter 1.pdf",
        "book_Chapter 2.pdf",
        "book_Chapter 3.pdf",
    ]
    record("page_count_pikepdf", written[2], pages=2)
    part = extract(ENGINE, doc, [5, 0])
    assert part.page_count == 2
    part.close()
    doc.close()


def test_expand_tokens() -> None:
    spec = HeaderFooter(bates_prefix="ABC", bates_start=7, bates_digits=4)
    text = expand("<<bates>> p<<page>>/<<pages>> <<label>> <<file>>", spec, 2, 9, "iii", "x.pdf", 1)
    assert text == "ABC0008 p3/9 iii x.pdf"
    assert expand("<<unknown>>", spec, 0, 1, "", "", 0) == "<<unknown>>"


def test_header_footer_positions(fixture_pdf, tmp_path: Path) -> None:
    path = tmp_path / "doc.pdf"
    shutil.copy2(fixture_pdf("rotated_pages"), path)
    doc = ENGINE.open(path)
    spec = HeaderFooter(
        texts={Slot.FOOTER_RIGHT: "Page <<page>> of <<pages>>", Slot.HEADER_LEFT: "CONFIDENTIAL"}
    )
    assert apply_header_footer(ENGINE, doc, spec, [0, 1], "doc.pdf") == 4
    for index in (0, 1):  # upright and rotated pages
        page = doc.page(index)
        lines = {ln.text: ln.bbox for b in page.text_page().blocks for ln in b.lines}
        footer = lines[f"Page {index + 1} of 5"]
        header = lines["CONFIDENTIAL"]
        assert footer.x1 == pytest.approx(page.rect.x1 - 36, abs=2)
        assert footer.y1 > page.rect.height - 40
        assert header.x0 == pytest.approx(36, abs=2) and header.y0 < 40
    doc.close()


def test_watermark_is_centered(fixture_pdf) -> None:
    doc = ENGINE.open(fixture_pdf("text_multipage").read_bytes())
    apply_watermark(ENGINE, doc, Watermark(text="DRAFT", angle=45), [0])
    page = doc.page(0)
    line = next(ln for b in page.text_page().blocks for ln in b.lines if ln.text == "DRAFT")
    center = page.rect.center
    assert line.bbox.center.x == pytest.approx(center.x, abs=15)
    assert line.bbox.center.y == pytest.approx(center.y, abs=15)
    doc.close()


def test_image_watermark_and_background(fixture_pdf, png: Path) -> None:
    doc = ENGINE.open(fixture_pdf("text_multipage").read_bytes())
    from pdfeditor.engine.base import ColorMode, RenderRequest

    apply_watermark(ENGINE, doc, Watermark(image=png.read_bytes(), opacity=0.5), [1])
    center = doc.page(1).rect.center
    probe = RenderRequest(
        color=ColorMode.RGB, clip=Rect(center.x, center.y + 50, center.x + 1, center.y + 51)
    )
    r, _g, b = doc.page(1).render(probe).samples[:3]
    assert b > r + 60  # blue image blended at 50% over white paper
    apply_background(doc, Color(0.8, 0.9, 1), [2])
    bounds = content_bounds(doc, 2)
    assert bounds is not None and bounds.width > doc.page(2).rect.width - 2  # whole page tinted
    doc.close()


def test_trimmed_rect(fixture_pdf) -> None:
    doc = ENGINE.open(fixture_pdf("vector_art"))
    rect = trimmed_rect(doc, 0, padding=5)
    assert rect is not None
    assert rect.x0 == pytest.approx(72 - 5, abs=4) and rect.y0 < 100
    assert rect.x1 < doc.page(0).rect.width - 50
    blank = ENGINE.new_document()
    blank.insert_blank_page(0, 200, 200)
    assert trimmed_rect(blank, 0) is None
    blank.close()
    doc.close()


def test_size_split_is_log_linear_and_correct() -> None:
    from pdfeditor.services.assembly import _groups_by_size

    calls: list[int] = []

    def size_of(group: list[int]) -> int:
        calls.append(len(group))
        return 1000 + 100 * len(group)  # fixed overhead + 100 bytes per page

    groups = _groups_by_size(1000, 1000 + 100 * 37, size_of)
    assert all(len(g) == 37 for g in groups[:-1]) and sum(map(len, groups)) == 1000
    assert [g[0] for g in groups] == list(range(0, 1000, 37))
    assert len(calls) < 400  # was ~1000 measurements with the linear scan
    # a page bigger than the limit still ends up in a group of its own
    assert _groups_by_size(3, 10, lambda g: 50 * len(g)) == [[0], [1], [2]]


def test_duplicated_page_stamped_alone_round_trip(fixture_pdf, tmp_path: Path) -> None:
    """Issue #49: a header/footer or watermark on one duplicate leaves the other untouched."""
    path = tmp_path / "dup.pdf"
    shutil.copy2(fixture_pdf("text_multipage"), path)
    doc = ENGINE.open(path)
    doc.select_pages([0, 0, 1])
    footer = HeaderFooter(texts={Slot.FOOTER_CENTER: "FOOT <<page>>"})
    apply_header_footer(ENGINE, doc, footer, [1])
    apply_watermark(ENGINE, doc, Watermark(text="DRAFT"), [0])
    doc.save()
    doc.close()

    doc = ENGINE.open(path)
    texts = [doc.page(i).text_page(with_chars=False).text for i in range(doc.page_count)]
    assert "FOOT 2" in texts[1] and "FOOT" not in texts[0] and "FOOT" not in texts[2]
    assert "DRAFT" in texts[0] and "DRAFT" not in texts[1]
    if ENGINE.capabilities.page_marks:
        kinds = [[m.kind for m in doc.page(i).page_marks()] for i in range(3)]
        assert len(kinds[0]) == len(kinds[1]) == 1 and kinds[0] != kinds[1] and not kinds[2]
    doc.close()

    record("page_count_pikepdf", path, pages=3)
    record("page_text_pdfium", path, page=0, absent=["FOOT"], present=["DRAFT"])
    record("page_text_pdfium", path, page=1, absent=["DRAFT"], present=["FOOT 2"])
    record("page_render_width_pdfium", path, page=1, scale=0.5)


def test_part_names_are_unique_and_keep_plan_order() -> None:
    plan = SplitPlan(
        groups=[[0], [1], [2], [3], [4], [5]],
        names=["Intro", "Chapter 1", "Intro", "A/B", "A_B", "intro"],
    )
    assert part_names(plan, "book") == [
        "book_Intro.pdf",
        "book_Chapter 1.pdf",
        "book_Intro (2).pdf",
        "book_A_B.pdf",
        "book_A_B (2).pdf",
        "book_intro (3).pdf",  # case-insensitive: the file systems of Windows and macOS are
    ]


def test_an_untitled_part_is_named_by_its_number() -> None:
    plan = SplitPlan(groups=[[0], [1], [2]], names=["", "", "Two"])
    assert part_names(plan, "book") == ["book_1.pdf", "book_2.pdf", "book_Two.pdf"]


def test_write_split_writes_every_part_when_titles_repeat(fixture_pdf, tmp_path: Path) -> None:
    doc = ENGINE.open(fixture_pdf("outline"))
    plan = SplitPlan(groups=[[0, 1], [2, 3]], names=["Same", "Same"])
    written = write_split(ENGINE, doc, plan, tmp_path / "out", "book")
    assert [p.name for p in written] == ["book_Same.pdf", "book_Same (2).pdf"]
    for path in written:
        assert path.exists()
