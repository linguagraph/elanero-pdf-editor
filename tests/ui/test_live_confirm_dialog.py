"""The window's side of a live confirmation (design m4.md section 5, D82, D97; M4.4b): a non-modal
dialog per question that names the pages, has Cancel as its default, and closes on Stop or when
its ticket closes. Headless under offscreen Qt: the host's LiveConfirm is driven directly, and no
pipe is used."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from pdfeditor.core.session import DocumentSession
from pdfeditor.ui.dialogs.confirm import ConfirmDialog
from pdfeditor.ui.live_share import LiveShare

pytestmark = [pytest.mark.gui, pytest.mark.desktop_only]

DOC = "live_test"


@pytest.fixture
def window(qtbot: Any) -> QWidget:
    parent = QWidget()
    qtbot.addWidget(parent)
    return parent


def _ask(share: LiveShare, tool: str, arguments: dict[str, Any], answers: list[bool]) -> Any:
    """The host's LiveConfirm call, as the window receives it (the GUI thread, so it is direct)."""
    return share._bridge.ask(tool, arguments, answers.append)


def test_the_question_names_the_pages_and_cancel_is_the_default(
    qtbot: Any, window: QWidget
) -> None:
    share = LiveShare(window, None)
    answers: list[bool] = []
    _ask(share, "pages_delete", {"doc": DOC, "pages": [2, 0]}, answers)
    qtbot.waitUntil(lambda: len(share.questions()) == 1)
    dialog = share.questions()[0]
    assert "pages 1, 3" in dialog.message.text()  # 0-based indices, shown 1-based
    assert dialog.isVisible()
    assert dialog.windowModality() == Qt.WindowModality.NonModal
    assert dialog.cancel_button is not None and dialog.cancel_button.isDefault()
    assert dialog.action_button is not None and not dialog.action_button.isDefault()
    assert answers == []  # the question alone answers nothing


def test_a_single_page_and_an_unlimited_redaction_are_named(qtbot: Any, window: QWidget) -> None:
    share = LiveShare(window, None)
    _ask(share, "pages_delete", {"doc": DOC, "pages": [4]}, [])
    _ask(share, "redaction_apply", {"doc": DOC, "marks": None}, [])
    qtbot.waitUntil(lambda: len(share.questions()) == 2)
    texts = [dialog.message.text() for dialog in share.questions()]
    assert "page 5" in texts[0]
    assert "every mark in the document" in texts[1]


def test_yes_answers_the_ticket_and_no_declines_it(qtbot: Any, window: QWidget) -> None:
    share = LiveShare(window, None)
    yes: list[bool] = []
    no: list[bool] = []
    _ask(share, "pages_delete", {"doc": DOC, "pages": [0]}, yes)
    _ask(share, "pages_delete", {"doc": DOC, "pages": [1]}, no)
    qtbot.waitUntil(lambda: len(share.questions()) == 2)
    first, second = share.questions()
    assert first.action_button is not None
    first.action_button.click()  # the red button: Yes
    second.cancel_button.click()  # Cancel: No
    assert yes == [True]
    assert no == [False]
    qtbot.waitUntil(lambda: share.questions() == [])


def test_a_closed_ticket_hides_its_dialog_without_an_answer(qtbot: Any, window: QWidget) -> None:
    share = LiveShare(window, None)
    answers: list[bool] = []
    closer: Callable[[], None] = _ask(share, "pages_delete", {"doc": DOC, "pages": [0]}, answers)
    qtbot.waitUntil(lambda: len(share.questions()) == 1)
    dialog: ConfirmDialog = share.questions()[0]
    closer()  # a cancel, a decline, the TTL or Stop closes the ticket
    qtbot.waitUntil(lambda: share.questions() == [])
    assert not dialog.isVisible()
    assert answers == []  # a closed ticket hears nothing from its dialog


def test_stop_closes_every_open_question(qtbot: Any, window: QWidget) -> None:
    closers: list[Callable[[], None]] = []

    class _Link:
        """A link whose stop closes the questions, as the host's stop does."""

        def start(self) -> None:
            return None

        def stop(self) -> None:
            for closer in closers:
                closer()

    share = LiveShare(window, lambda _session, _hooks: _Link())
    session = cast(
        DocumentSession,
        SimpleNamespace(set_dispatcher=lambda _fn: None, path=Path("report.pdf")),
    )
    assert share.share(session) is None
    closers.append(_ask(share, "pages_delete", {"doc": DOC, "pages": [0]}, []))
    closers.append(_ask(share, "redaction_apply", {"doc": DOC, "marks": None}, []))
    qtbot.waitUntil(lambda: len(share.questions()) == 2)
    dialogs = share.questions()
    share.stop()
    qtbot.waitUntil(lambda: share.questions() == [])
    assert not any(dialog.isVisible() for dialog in dialogs)
