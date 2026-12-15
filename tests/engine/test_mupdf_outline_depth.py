"""A deep outline is refused before MuPDF loads it (design m6-followups 2.1, slice A1).

MuPDF loads an outline recursively in C, and a deep enough one overflows the stack, which ends
the process with no exception to catch. So the 15,000-level file is opened in a child process: a
regression fails this test by exit code instead of killing pytest.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest

from pdfeditor.engine.base import OutlineTooDeep, PasswordRequired
from pdfeditor.engine.mupdf import pages
from pdfeditor.engine.mupdf.document import OUTLINE_MAX_DEPTH, open_document
from pdfeditor.model.outline import OutlineItem

_CHILD = """
import sys
from pathlib import Path
from pdfeditor.engine.base import OutlineTooDeep
from pdfeditor.engine.mupdf.document import open_document
try:
    open_document(Path(sys.argv[1]), None)
except OutlineTooDeep:
    print("refused")
else:
    print("opened")
"""


def _chain(levels: int) -> list[OutlineItem]:
    """One outline item per level, each the only child of the one before."""
    root = OutlineItem(title="Level 1")
    item = root
    for level in range(2, levels + 1):
        child = OutlineItem(title=f"Level {level}")
        item.children.append(child)
        item = child
    return [root]


@pytest.mark.desktop_only
def test_a_15000_level_outline_is_refused_in_a_child_process(
    fixture_pdf: Callable[[str], Path],
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CHILD, str(fixture_pdf("adversarial_too_deep_outline"))],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    # A stack overflow ends the child with a nonzero exit code (127 on Windows).
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "refused"


def test_an_outline_one_level_past_the_limit_is_refused(fixture_pdf: Callable[[str], Path]) -> None:
    with pytest.raises(OutlineTooDeep):
        open_document(fixture_pdf("adversarial_limit_outline"), None)


def test_an_outline_at_the_limit_opens_with_every_level(fixture_pdf: Callable[[str], Path]) -> None:
    document = open_document(fixture_pdf("adversarial_deep_outline"), None)
    try:
        levels = [level for level, *_ in document._outline_entries()]
        assert levels == list(range(1, OUTLINE_MAX_DEPTH + 1))
    finally:
        document.close()


def test_a_next_cycle_in_the_outline_is_walked_once(fixture_pdf: Callable[[str], Path]) -> None:
    document = open_document(fixture_pdf("adversarial_outline_cycle"), None)
    document.close()


def test_an_encrypted_deep_outline_asks_the_callback_once_then_refuses(tmp_path: Path) -> None:
    source = tmp_path / "encrypted.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Locked", fontsize=12)
    doc.set_toc([[level, f"Level {level}", 1] for level in range(1, OUTLINE_MAX_DEPTH + 2)])
    doc.save(source, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    doc.close()

    asked: list[int] = []

    def callback(attempt: int) -> str | None:
        asked.append(attempt)
        return "secret"

    with pytest.raises(OutlineTooDeep):
        open_document(source, callback)
    assert asked == [1]


def test_an_encrypted_file_without_its_password_is_still_refused_as_locked(
    tmp_path: Path,
) -> None:
    source = tmp_path / "locked.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Locked", fontsize=12)
    doc.save(source, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    doc.close()
    with pytest.raises(PasswordRequired):
        open_document(source, None)


def test_set_outline_refuses_one_level_past_the_limit(fixture_pdf: Callable[[str], Path]) -> None:
    document = open_document(fixture_pdf("text_multipage"), None)
    try:
        before = document.outline()
        with pytest.raises(ValueError):
            document.set_outline(_chain(OUTLINE_MAX_DEPTH + 1))
        assert document.outline() == before
    finally:
        document.close()


def test_deleting_a_page_prunes_a_deep_outline_without_recursion(tmp_path: Path) -> None:
    source = tmp_path / "deep_pages.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    doc.set_toc([[1, "Keep", 1]] + [[level, f"Gone {level}", 2] for level in range(2, 1001)])
    doc.save(source)
    doc.close()

    document = open_document(source, None)
    try:
        pages.select(document, [0])  # the second page, with every bookmark that points at it, goes
        assert [entry[1] for entry in document._outline_entries()] == ["Keep"]
    finally:
        document.close()
