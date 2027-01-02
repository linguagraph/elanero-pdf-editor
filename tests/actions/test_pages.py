"""Page actions on real documents: results, undo, refusals, and the round-trip rule.

Each action is checked through ``DocumentSession`` with no Qt. Saved files must open in pikepdf
and render in pypdfium2 (independent implementations), not only in MuPDF.
"""

from __future__ import annotations

import dataclasses
import io
import struct
import sys
import threading
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image

from pdfeditor.actions import pages as page_actions
from pdfeditor.actions import run
from pdfeditor.actions.base import ActionResult, Refused, execute_all, snapshot
from pdfeditor.actions.pages import (
    CropMargins,
    CropRect,
    DeletePages,
    DuplicatePages,
    InsertBlankPage,
    InsertFile,
    InsertImage,
    MovePages,
    ReplacePages,
    RotatePages,
    SetPageLabels,
    TrimWhiteMargins,
)
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.base import PasswordRequired
from pdfeditor.engine.registry import get_engine
from pdfeditor.model import platform as model_platform
from pdfeditor.model.geometry import Rect
from pdfeditor.model.page_size import LETTER
from pdfeditor.model.pages import LabelStyle, PageLabelRule
from pdfeditor.services.blank import create_blank
from pdfeditor.webapi.platform import configure_web
from tests.actions.conftest import Opener
from tests.hostcheck import record


def texts(session: DocumentSession) -> list[str]:
    with session.lock:
        doc = session.document
        return [doc.page(i).text_page(with_chars=False).text for i in range(doc.page_count)]


def rotations(session: DocumentSession) -> list[int]:
    with session.lock:
        return [session.document.page(i).rotation for i in range(session.page_count)]


def rects(session: DocumentSession) -> list[Rect]:
    with session.lock:
        return [session.document.page(i).rect for i in range(session.page_count)]


def page_rules(session: DocumentSession) -> list[PageLabelRule]:
    with session.lock:
        return session.document.page_label_rules()


def assert_rect(actual: Rect, expected: Rect) -> None:
    """Same position and size. Only for pages that were not cropped (see assert_size)."""
    assert dataclasses.astuple(actual) == pytest.approx(dataclasses.astuple(expected), abs=0.05)


def assert_size(actual: Rect, expected: Rect) -> None:
    """After a crop the visible space starts at the new crop box, so only the size carries over."""
    assert (actual.width, actual.height) == pytest.approx(
        (expected.width, expected.height), abs=0.05
    )


def texts_of_bytes(data: bytes) -> list[str]:
    with ENGINE_LOCK:
        doc = get_engine().open(data)
        try:
            return [doc.page(i).text_page(with_chars=False).text for i in range(doc.page_count)]
        finally:
            doc.close()


def png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buf, "PNG")
    return buf.getvalue()


def assert_reads_everywhere(path: Path, pages: int) -> None:
    """The saved file opens in pikepdf and renders page 1 in pypdfium2."""
    record("page_count_pikepdf", path, pages=pages)
    record("page_count_pdfium", path, pages=pages)
    record("render_first_page_pdfium", path)


# -- each action: result, document after, undo ------------------------------------------------


def test_delete_removes_pages_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.delete(s, DeletePages((1, 3)))
    assert result == ActionResult("Delete 2 Pages", None)
    assert texts(s) == [t for i, t in enumerate(before) if i not in (1, 3)]
    assert s.undo() and texts(s) == before


def test_delete_every_page_is_refused_and_changes_nothing(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    with pytest.raises(Refused, match="at least one page"):
        page_actions.delete(s, DeletePages(tuple(range(len(before)))))
    assert texts(s) == before
    assert not s.undo_stack.can_undo


def test_move_places_pages_before_the_target_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.move(s, MovePages((0,), before=3))
    assert result == ActionResult("Move Page", (2,))
    assert texts(s) == [before[1], before[2], before[0], *before[3:]]
    assert s.undo() and texts(s) == before


def test_move_without_change_is_not_executed(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before_rotation = rotations(s)
    page_actions.rotate(s, RotatePages((0,), 90))  # an undoable step, so the stack is not empty
    rotated = rotations(s)
    result = page_actions.move(s, MovePages((1,), before=1))
    assert result.executed is False and result.value == (1,)
    assert rotations(s) == rotated
    assert s.undo() and rotations(s) == before_rotation  # the rotation was the last step


def test_move_scattered_pages_to_the_end_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.move(s, MovePages((0, 2), before=5))
    assert result == ActionResult("Move 2 Pages", (3, 4))
    assert texts(s) == [before[1], before[3], before[4], before[0], before[2]]
    assert s.undo() and texts(s) == before


def test_move_pages_to_the_front(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.move(s, MovePages((3, 4), before=0))
    assert result == ActionResult("Move 2 Pages", (0, 1))
    assert texts(s) == [before[3], before[4], before[0], before[1], before[2]]


def test_move_before_inside_the_moved_block(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.move(s, MovePages((1, 3), before=2))
    assert result == ActionResult("Move 2 Pages", (1, 2))
    assert result.executed
    assert texts(s) == [before[0], before[1], before[3], before[2], before[4]]


def test_duplicate_repeats_pages_in_place_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.duplicate(s, DuplicatePages((1,)))
    assert result == ActionResult("Duplicate Page", None)
    assert texts(s) == [before[0], before[1], before[1], *before[2:]]
    assert s.undo() and texts(s) == before


def test_rotate_names_the_direction_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rotations(s)
    assert page_actions.rotate(s, RotatePages((0, 2), 90)) == ActionResult(
        "Rotate 2 Pages Right", None
    )
    assert rotations(s)[:3] == [(before[0] + 90) % 360, before[1], (before[2] + 90) % 360]
    assert page_actions.rotate(s, RotatePages((1,), -90)) == ActionResult("Rotate Page Left", None)
    assert rotations(s)[1] == (before[1] - 90) % 360
    assert s.undo() and s.undo()
    assert rotations(s) == before


def test_insert_blank_page_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    result = page_actions.insert_blank(s, InsertBlankPage(at=2))
    assert result == ActionResult("Insert Blank Page", None)
    after = texts(s)
    assert len(after) == len(before) + 1 and after[2].strip() == ""
    assert after[:2] == before[:2] and after[3:] == before[2:]
    assert s.undo() and texts(s) == before


def test_insert_file_pdf_all_pages_then_a_subset(open_copy: Opener, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    data = fixture_pdf("outline").read_bytes()
    source = texts_of_bytes(data)
    result = page_actions.insert_file(s, InsertFile(data, "outline.pdf", at=1))
    assert result == ActionResult("Insert 6 Pages", 6)
    assert texts(s) == [before[0], *source, *before[1:]]
    assert s.undo() and texts(s) == before

    result = page_actions.insert_file(s, InsertFile(data, "outline.pdf", at=0, pages=(0, 2)))
    assert result == ActionResult("Insert 2 Pages", 2)
    assert texts(s) == [source[0], source[2], *before]
    assert s.undo() and texts(s) == before


def test_insert_file_image_adds_one_page(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    result = page_actions.insert_file(s, InsertFile(png_bytes(), "scan.PNG", at=0))
    assert result == ActionResult("Insert Image", 1)
    assert s.page_count == count + 1
    assert s.undo() and s.page_count == count


def test_insert_file_reads_an_image_with_pdf_text_in_its_metadata(open_copy: Opener) -> None:
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("note", "see %PDF-1.7 spec")
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buf, "PNG", pnginfo=info)
    s = open_copy("text_multipage")
    count = s.page_count
    result = page_actions.insert_file(s, InsertFile(buf.getvalue(), "scan.png", at=0))
    assert result == ActionResult("Insert Image", 1)
    assert s.page_count == count + 1


def test_a_pdf_named_as_an_image_is_refused_and_changes_nothing(
    open_copy: Opener, fixture_pdf
) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    data = fixture_pdf("outline").read_bytes()
    with pytest.raises(Refused) as caught:
        page_actions.insert_file(s, InsertFile(data, "scan.png", at=0))
    assert caught.value.reason == "image_unreadable"
    with pytest.raises(Refused) as caught:
        page_actions.insert_image(s, InsertImage(at=0, data=data))
    assert caught.value.reason == "image_unreadable"
    assert s.page_count == count


def test_insert_file_asks_for_a_password_only_when_needed(open_copy: Opener, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    data = fixture_pdf("encrypted").read_bytes()
    with pytest.raises(PasswordRequired):
        page_actions.insert_file(s, InsertFile(data, "encrypted.pdf", at=0))
    assert s.page_count == count

    result = page_actions.insert_file(s, InsertFile(data, "encrypted.pdf", at=0, password="user"))
    assert result.value == 1 and s.page_count == count + 1
    assert s.undo() and s.page_count == count

    asked: list[int] = []

    def ask(attempt: int) -> str:
        asked.append(attempt)
        return "user"

    page_actions.insert_file(s, InsertFile(data, "encrypted.pdf", at=0), password_callback=ask)
    assert asked and s.page_count == count + 1


def test_insert_image_takes_its_label_from_the_caller(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    result = page_actions.insert_image(
        s, InsertImage(at=1, data=png_bytes(), label="Insert Image from Clipboard")
    )
    assert result == ActionResult("Insert Image from Clipboard", None)
    assert s.page_count == count + 1
    assert s.undo() and s.page_count == count


def test_replace_swaps_pages_for_source_pages_and_undo_restores(
    open_copy: Opener, fixture_pdf
) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    data = fixture_pdf("outline").read_bytes()
    source = texts_of_bytes(data)
    result = page_actions.replace(s, ReplacePages((1, 2), data, (0, 1)))
    assert result == ActionResult("Replace 2 Pages", None)
    assert texts(s) == [before[0], source[0], source[1], *before[3:]]
    assert s.undo() and texts(s) == before


def test_replace_refuses_an_empty_or_out_of_range_selection(open_copy: Opener, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    data = fixture_pdf("outline").read_bytes()
    n = s.page_count
    cases = [
        (ReplacePages((), data, (0,)), "invalid_pages"),
        (ReplacePages((n,), data, (0,)), "invalid_pages"),
        (ReplacePages((-1,), data, (0,)), "invalid_pages"),
        (ReplacePages((0,), data, ()), "invalid_source_pages"),
        (ReplacePages((0,), data, (999,)), "invalid_source_pages"),
    ]
    for args, reason in cases:
        with pytest.raises(Refused) as caught:
            run(s, "pages.replace", args)
        assert caught.value.reason == reason
    assert texts(s) == before and not s.undo()


def test_round_trip_replace(open_copy: Opener, tmp_path: Path, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    data = fixture_pdf("outline").read_bytes()
    source = texts_of_bytes(data)
    result = run(s, "pages.replace", ReplacePages((1, 2), data, (0, 1)))
    assert result == ActionResult("Replace 2 Pages", None)
    out = s.save(tmp_path / "replaced.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert texts(reopened) == [before[0], source[0], source[1], *before[3:]]
    finally:
        reopened.close()
    assert_reads_everywhere(out, len(before))
    assert s.undo() and texts(s) == before and not s.undo()


def test_crop_margins_trims_each_edge_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    result = page_actions.crop_margins(s, CropMargins((0, 1), 10, 20, 30, 40))
    assert result == ActionResult("Crop 2 Pages", None)
    r = before[0]
    assert_size(rects(s)[0], Rect(0, 0, r.width - 40, r.height - 60))
    assert s.undo() and rects(s) == before


def test_crop_rect_clips_each_page_to_the_rectangle(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    target = Rect(50, 60, 300, 400)
    result = page_actions.crop_rect(s, CropRect((0,), target))
    assert result == ActionResult("Crop Page", None)
    assert_size(rects(s)[0], target.intersection(before[0]))
    assert s.undo() and rects(s) == before


def test_crop_margins_wider_than_the_page_is_refused_and_changes_nothing(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    # A4 is 595 pt wide: 400 + 400 leaves nothing (MuPDF would wrap it into a wrong strip).
    with pytest.raises(Refused) as exc:
        page_actions.crop_margins(s, CropMargins((0, 1), 400, 0, 400, 0))
    assert exc.value.reason == "crop_too_large"
    assert rects(s) == before
    assert not s.undo()  # no undo step was added


@pytest.mark.parametrize(
    "margins",
    [(-1.0, 0.0, 0.0, 0.0), (0.0, 0.0, float("nan"), 0.0), (0.0, float("inf"), 0.0, 0.0)],
)
def test_crop_margins_negative_or_non_finite_is_refused(
    open_copy: Opener, margins: tuple[float, float, float, float]
) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    with pytest.raises(Refused) as exc:
        page_actions.crop_margins(s, CropMargins((0,), *margins))
    assert exc.value.reason == "invalid_margins"
    assert rects(s) == before
    assert not s.undo()


def test_crop_margins_on_a_page_index_outside_the_document_is_refused(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    with pytest.raises(Refused) as exc:
        page_actions.crop_margins(s, CropMargins((s.page_count,), 1, 1, 1, 1))
    assert exc.value.reason == "invalid_pages"
    with pytest.raises(Refused) as negative:
        page_actions.crop_margins(s, CropMargins((-1,), 1, 1, 1, 1))
    assert negative.value.reason == "invalid_pages"
    assert rects(s) == before
    assert not s.undo()


def test_crop_margins_with_no_pages_or_zero_margins_is_not_executed(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    empty = page_actions.crop_margins(s, CropMargins((), 10, 10, 10, 10))
    assert empty.executed is False
    zero = page_actions.crop_margins(s, CropMargins((0, 1), 0, 0, 0, 0))
    assert zero.executed is False
    assert rects(s) == before
    assert not s.undo()  # nothing to undo


def test_crop_rect_outside_the_page_is_refused(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = rects(s)
    with pytest.raises(Refused) as exc:
        page_actions.crop_rect(s, CropRect((0,), Rect(2000, 2000, 3000, 3000)))
    assert exc.value.reason == "crop_too_large"
    with pytest.raises(Refused) as bad_page:
        page_actions.crop_rect(s, CropRect((9,), Rect(0, 0, 100, 100)))
    assert bad_page.value.reason == "invalid_pages"
    assert rects(s) == before
    assert not s.undo()


def test_crop_margins_on_a_rotated_page_uses_the_visible_edges(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    original = rects(s)
    page_actions.rotate(s, RotatePages((0,), 90))
    rotated = rects(s)
    visible = rotated[0]
    page_actions.crop_margins(s, CropMargins((0,), 10, 20, 30, 40))
    assert_size(rects(s)[0], Rect(0, 0, visible.width - 40, visible.height - 60))
    assert s.undo() and rects(s) == rotated  # the crop is one step, the rotation another
    assert s.undo() and rects(s) == original


def test_trim_white_margins_skips_blank_pages(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    n = s.page_count
    page_actions.insert_blank(s, InsertBlankPage(at=n))
    blank_rect = rects(s)[n]
    everything = page_actions.trim_white_margins(s, TrimWhiteMargins(tuple(range(n + 1))))
    assert everything.label == "Remove White Margins" and everything.executed
    assert 1 <= everything.value <= n
    assert_rect(rects(s)[n], blank_rect)

    nothing = page_actions.trim_white_margins(s, TrimWhiteMargins((n,)))
    assert nothing == ActionResult("Remove White Margins", 0, executed=False)


def test_set_labels_replaces_the_rules_and_undo_restores(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = page_rules(s)
    rules = (PageLabelRule(0, LabelStyle.ROMAN_LOWER),)
    result = page_actions.set_labels(s, SetPageLabels(rules))
    assert result == ActionResult("Edit Page Labels", None)
    assert page_rules(s) == list(rules)
    assert s.undo() and page_rules(s) == before


def test_set_labels_with_the_same_rules_is_not_executed(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    current = tuple(page_rules(s))
    result = page_actions.set_labels(s, SetPageLabels(current))
    assert result.executed is False and not s.undo_stack.can_undo


def test_set_labels_refuses_a_start_outside_the_document(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    n = s.page_count
    before = page_rules(s)
    for start in (-1, n):
        with pytest.raises(Refused) as caught:
            page_actions.set_labels(s, SetPageLabels((PageLabelRule(start),)))
        assert caught.value.reason == "invalid_pages"
    assert page_rules(s) == before and not s.undo_stack.can_undo


def test_set_labels_refuses_a_first_number_below_one(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    with pytest.raises(Refused) as caught:
        page_actions.set_labels(s, SetPageLabels((PageLabelRule(0, first=0),)))
    assert caught.value.reason == "invalid_label"
    assert not s.undo_stack.can_undo


def test_set_labels_refuses_two_rules_with_the_same_start(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    rules = (PageLabelRule(0), PageLabelRule(0, LabelStyle.ROMAN_LOWER))
    with pytest.raises(Refused) as caught:
        page_actions.set_labels(s, SetPageLabels(rules))
    assert caught.value.reason == "duplicate_label_start"
    assert not s.undo_stack.can_undo


def test_round_trip_edit_page_labels_on_the_labels_fixture(
    open_copy: Opener, tmp_path: Path
) -> None:
    s = open_copy("page_labels")
    assert len(page_rules(s)) == 4
    rules = (
        PageLabelRule(0, LabelStyle.ROMAN_LOWER),
        PageLabelRule(3, LabelStyle.ALPHA_UPPER, prefix="Sec-", first=2),
        PageLabelRule(6, LabelStyle.NONE, prefix="Appendix"),
    )
    result = page_actions.set_labels(s, SetPageLabels(rules))
    assert result.executed is True
    out = s.save(tmp_path / "relabelled.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert page_rules(reopened) == list(rules)
    finally:
        with reopened.lock:
            reopened.document.close()
    record("catalog_has_key_pikepdf", out, key="/PageLabels")
    assert_reads_everywhere(out, s.page_count)


# -- the shared helpers and the busy rule -----------------------------------------------------


@pytest.mark.skipif(sys.platform == "emscripten", reason="no threads in Pyodide (W0.4 C6)")
def test_password_callback_runs_outside_the_engine_lock(open_copy: Opener, fixture_pdf) -> None:
    """A modal password dialog must not stall background renders: the lock is free while it runs."""
    s = open_copy("text_multipage")
    data = fixture_pdf("encrypted").read_bytes()
    held_by_other_thread: list[bool] = []

    def ask(attempt: int) -> str | None:
        def probe() -> None:
            got = ENGINE_LOCK.acquire(blocking=False)
            if got:
                ENGINE_LOCK.release()
            held_by_other_thread.append(not got)

        worker = threading.Thread(target=probe)
        worker.start()
        worker.join()
        return "user"

    page_actions.insert_file(s, InsertFile(data, "encrypted.pdf", at=0), password_callback=ask)
    assert held_by_other_thread == [False]  # another thread could take the lock
    assert s.page_count > 0


def test_password_callback_wrong_then_right(open_copy: Opener, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    data = fixture_pdf("encrypted").read_bytes()
    attempts: list[int] = []
    answers = iter(["wrong", "user"])

    def ask(attempt: int) -> str | None:
        attempts.append(attempt)
        return next(answers)

    result = page_actions.insert_file(
        s, InsertFile(data, "encrypted.pdf", at=0), password_callback=ask
    )
    assert result.value == 1 and s.page_count == count + 1
    assert attempts == [1, 2]


def test_password_callback_giving_up_raises(open_copy: Opener, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    data = fixture_pdf("encrypted").read_bytes()
    with pytest.raises(PasswordRequired):
        page_actions.insert_file(
            s, InsertFile(data, "encrypted.pdf", at=0), password_callback=lambda attempt: None
        )
    assert s.page_count == count


# One minimal, valid argument set per action defined in ``pdfeditor.actions.pages``, for the Busy
# test in test_registry.py: the check runs before the document is touched, so the values only
# have to type-check.
BUSY_CASES: dict[str, object] = {
    "pages.delete": DeletePages((0,)),
    "pages.move": MovePages((0,), before=2),
    "pages.duplicate": DuplicatePages((0,)),
    "pages.rotate": RotatePages((0,), 90),
    "pages.insert_blank": InsertBlankPage(at=0),
    "pages.insert_file": InsertFile(png_bytes(), "scan.png", at=0),
    "pages.insert_image": InsertImage(at=0, data=png_bytes()),
    "pages.replace": ReplacePages((0,), b"", (0,)),
    "pages.crop_margins": CropMargins((0,), 1, 1, 1, 1),
    "pages.crop_rect": CropRect((0,), Rect(0, 0, 10, 10)),
    "pages.trim_white_margins": TrimWhiteMargins((0,)),
    "pages.set_labels": SetPageLabels(()),
}


def test_snapshot_returns_what_the_operation_returned(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    assert snapshot(s, "Probe", lambda doc: doc.page_count) == s.page_count
    assert s.undo()


def test_execute_all_with_nothing_runs_nothing(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    assert execute_all(s, [], "Nothing") is False
    assert not s.undo_stack.can_undo


# -- round trip: edit, save, reopen, assert, then the independent readers ---------------------


def test_round_trip_rotate(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    page_actions.rotate(s, RotatePages((0,), 90))
    out = s.save(tmp_path / "rotated.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert rotations(reopened)[0] == 90
    finally:
        with reopened.lock:
            reopened.document.close()
    record("rotation_pikepdf", out, page=0, degrees=90)
    assert_reads_everywhere(out, s.page_count)


def test_round_trip_delete(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    page_actions.delete(s, DeletePages((0, 2)))
    out = s.save(tmp_path / "deleted.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert texts(reopened) == [t for i, t in enumerate(before) if i not in (0, 2)]
    finally:
        with reopened.lock:
            reopened.document.close()
    assert_reads_everywhere(out, len(before) - 2)


def test_round_trip_move(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    page_actions.move(s, MovePages((0,), before=3))
    out = s.save(tmp_path / "moved.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert texts(reopened) == [before[1], before[2], before[0], *before[3:]]
    finally:
        with reopened.lock:
            reopened.document.close()
    assert_reads_everywhere(out, len(before))


def test_round_trip_move_scattered(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    page_actions.move(s, MovePages((0, 2), before=5))
    out = s.save(tmp_path / "moved_scattered.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert texts(reopened) == [before[1], before[3], before[4], before[0], before[2]]
    finally:
        with reopened.lock:
            reopened.document.close()
    assert_reads_everywhere(out, len(before))


def test_round_trip_insert_file(open_copy: Opener, tmp_path: Path, fixture_pdf) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    data = fixture_pdf("outline").read_bytes()
    page_actions.insert_file(s, InsertFile(data, "outline.pdf", at=1))
    out = s.save(tmp_path / "inserted.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert reopened.page_count == count + 6
    finally:
        with reopened.lock:
            reopened.document.close()
    assert_reads_everywhere(out, count + 6)


def test_round_trip_insert_blank(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    page_actions.insert_blank(s, InsertBlankPage(at=1))
    out = s.save(tmp_path / "blank.pdf")
    reopened = DocumentSession.open(out)
    try:
        after = texts(reopened)
    finally:
        with reopened.lock:
            reopened.document.close()
    assert len(after) == count + 1
    assert after[1].strip() == ""
    assert "needle-1" in after[0] and "needle-2" in after[2]
    record("text_contains_pdfium", out, page=2, text="needle-2")
    assert_reads_everywhere(out, count + 1)


def test_insert_blank_page_with_size_undo_and_redo(open_copy: Opener) -> None:
    s = open_copy("text_multipage")
    before = len(rects(s))
    result = page_actions.insert_blank(s, InsertBlankPage(at=1, width=595.28, height=841.89))
    assert result == ActionResult("Insert Blank Page", None)
    after = rects(s)
    assert len(after) == before + 1
    assert (after[1].width, after[1].height) == pytest.approx((595.28, 841.89), abs=0.05)
    assert s.undo() and len(rects(s)) == before
    assert s.redo() and len(rects(s)) == before + 1
    assert s.undo() and len(rects(s)) == before


@pytest.mark.parametrize("sides", [{"width": 595.28}, {"height": 841.89}])
def test_insert_blank_page_with_one_side_is_refused(open_copy: Opener, sides: dict) -> None:
    s = open_copy("text_multipage")
    before = len(rects(s))
    with pytest.raises(Refused, match="both the width and the height"):
        page_actions.insert_blank(s, InsertBlankPage(at=1, **sides))
    assert len(rects(s)) == before and not s.undo_stack.can_undo


@pytest.mark.parametrize("side", [2.9, 14_401.0])
def test_insert_blank_page_size_out_of_range_is_refused(open_copy: Opener, side: float) -> None:
    s = open_copy("text_multipage")
    before = len(rects(s))
    with pytest.raises(Refused, match="between 3 and 14,400 points"):
        page_actions.insert_blank(s, InsertBlankPage(at=1, width=side, height=841.89))
    assert len(rects(s)) == before and not s.undo_stack.can_undo


def test_insert_blank_page_into_empty_document_is_refused() -> None:
    engine = get_engine()
    with ENGINE_LOCK:
        doc = engine.new_document()
    s = DocumentSession(doc, engine)
    try:
        with pytest.raises(Refused, match="Choose a page size"):
            page_actions.insert_blank(s, InsertBlankPage(at=0))
        with pytest.raises(Refused, match="has no pages"):
            page_actions.insert_blank(s, InsertBlankPage(at=0, width=612, height=792))
        assert s.page_count == 0 and not s.undo_stack.can_undo
    finally:
        with s.lock:
            doc.close()


def test_round_trip_insert_blank_with_size(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    page_actions.insert_blank(s, InsertBlankPage(at=1, width=595.28, height=841.89))
    out = s.save(tmp_path / "blank-a4.pdf")
    reopened = DocumentSession.open(out)
    try:
        after = rects(reopened)
    finally:
        with reopened.lock:
            reopened.document.close()
    assert len(after) == count + 1
    assert (after[1].width, after[1].height) == pytest.approx((595.28, 841.89), abs=0.05)
    assert_reads_everywhere(out, count + 1)


def test_round_trip_blank_pages_on_new_document(tmp_path: Path) -> None:
    engine = get_engine()
    with ENGINE_LOCK:
        doc = create_blank(engine, LETTER, 1)
    s = DocumentSession(doc, engine)
    try:
        page_actions.insert_blank(s, InsertBlankPage(at=1, like_page=0))
        page_actions.insert_blank(s, InsertBlankPage(at=1, width=595.28, height=841.89))
        out = s.save(tmp_path / "untitled.pdf")
    finally:
        with s.lock:
            doc.close()
    reopened = DocumentSession.open(out)
    try:
        after = rects(reopened)
    finally:
        with reopened.lock:
            reopened.document.close()
    assert len(after) == 3
    assert (after[0].width, after[0].height) == pytest.approx((612, 792), abs=0.05)
    assert (after[1].width, after[1].height) == pytest.approx((595.28, 841.89), abs=0.05)
    assert (after[2].width, after[2].height) == pytest.approx((612, 792), abs=0.05)
    assert_reads_everywhere(out, 3)


def test_round_trip_duplicate(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    before = texts(s)
    page_actions.duplicate(s, DuplicatePages((0, 2)))
    out = s.save(tmp_path / "duplicated.pdf")
    reopened = DocumentSession.open(out)
    try:
        after = texts(reopened)
    finally:
        with reopened.lock:
            reopened.document.close()
    # The copies of pages 1 and 3 go right after page 3, the last chosen one.
    assert after == [before[0], before[1], before[2], before[0], before[2], *before[3:]]
    record("text_contains_pdfium", out, page=3, text="needle-1")
    record("text_contains_pdfium", out, page=4, text="needle-3")
    assert_reads_everywhere(out, len(before) + 2)


def test_round_trip_crop_margins(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    before = rects(s)[0]
    page_actions.crop_margins(s, CropMargins((0,), 10, 20, 30, 40))
    out = s.save(tmp_path / "cropped.pdf")
    record("crop_box_size_pikepdf", out, width=before.width - 40, height=before.height - 60)
    assert_reads_everywhere(out, s.page_count)


def test_round_trip_set_labels(open_copy: Opener, tmp_path: Path) -> None:
    s = open_copy("text_multipage")
    rules = (PageLabelRule(0, LabelStyle.ROMAN_LOWER),)
    page_actions.set_labels(s, SetPageLabels(rules))
    out = s.save(tmp_path / "labelled.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert page_rules(reopened) == list(rules)
    finally:
        with reopened.lock:
            reopened.document.close()
    record("catalog_has_key_pikepdf", out, key="/PageLabels")
    assert_reads_everywhere(out, s.page_count)


# -- the pixel limit on images a page is made from (#1027) ----------------------------------


def header_png(width: int, height: int) -> bytes:
    """A PNG whose header declares the size and whose image data is missing. Pillow reads only
    the header, so nothing is decoded (as in tests/mcp/test_image_pixels.py)."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


@pytest.fixture
def web_platform() -> Iterator[None]:
    previous = model_platform.current()
    configure_web()
    try:
        yield
    finally:
        model_platform.configure(previous)


def spy_engine(monkeypatch: pytest.MonkeyPatch, session: DocumentSession) -> list[int]:
    """Record each call that reaches the engine's insert; the picture is not inserted, so a
    header-only image never has to decode."""
    calls: list[int] = []
    engine_document = type(session.document)

    def spy(self: object, at: int, data: bytes) -> None:
        calls.append(at)

    monkeypatch.setattr(engine_document, "insert_image_page", spy)
    return calls


def test_web_refuses_a_48_mp_image_before_the_engine(
    open_copy: Opener, web_platform: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = open_copy("text_multipage")
    count = s.page_count
    calls = spy_engine(monkeypatch, s)
    data = header_png(8000, 6000)  # 48 MP, over the web's 25 MP
    with pytest.raises(Refused) as by_image:
        page_actions.insert_image(s, InsertImage(at=0, data=data, label="Insert Image"))
    assert by_image.value.reason == "image_too_many_pixels"
    with pytest.raises(Refused) as by_file:
        page_actions.insert_file(s, InsertFile(data, "scan.png", at=0))
    assert by_file.value.reason == "image_too_many_pixels"
    assert calls == [] and s.page_count == count
    assert not s.undo()  # no undo step was made


def test_web_refuses_an_image_over_the_byte_cap_or_unreadable(
    open_copy: Opener, web_platform: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = open_copy("text_multipage")
    calls = spy_engine(monkeypatch, s)
    with pytest.raises(Refused) as too_large:
        page_actions.insert_image(
            s, InsertImage(at=0, data=b"\0" * (60 * 1024**2), label="Insert Image")
        )
    assert too_large.value.reason == "image_too_large"
    with pytest.raises(Refused) as unreadable:
        page_actions.insert_image(s, InsertImage(at=0, data=b"not an image", label="Insert Image"))
    assert unreadable.value.reason == "image_unreadable"
    assert calls == []


def test_the_desktop_refuses_only_a_pillow_bomb(
    open_copy: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = open_copy("text_multipage")
    calls = spy_engine(monkeypatch, s)
    with pytest.raises(Refused) as bomb:
        page_actions.insert_image(
            s, InsertImage(at=0, data=header_png(20000, 10000), label="Insert Image")
        )
    assert bomb.value.reason == "image_too_many_pixels"
    assert calls == []
    # 48 MP is not refused by the check: the call reaches the engine (the spy stops it there).
    page_actions.insert_image(
        s, InsertImage(at=0, data=header_png(8000, 6000), label="Insert Image")
    )
    assert calls == [0]


@pytest.mark.parametrize("web", [False, True], ids=["desktop", "web"])
@pytest.mark.parametrize("image_format", ["PNG", "JPEG"])
def test_a_1_mp_image_still_inserts_and_round_trips(
    open_copy: Opener,
    tmp_path: Path,
    request: pytest.FixtureRequest,
    web: bool,
    image_format: str,
) -> None:
    if web:
        request.getfixturevalue("web_platform")
    s = open_copy("text_multipage")
    count = s.page_count
    buf = io.BytesIO()
    Image.new("RGB", (1000, 1000), "white").save(buf, image_format)  # 1 MP
    page_actions.insert_image(s, InsertImage(at=1, data=buf.getvalue(), label="Insert Image"))
    assert s.page_count == count + 1
    out = s.save(tmp_path / f"image-{web}-{image_format}.pdf")
    reopened = DocumentSession.open(out)
    try:
        assert reopened.page_count == count + 1
    finally:
        with reopened.lock:
            reopened.document.close()
    assert_reads_everywhere(out, count + 1)
