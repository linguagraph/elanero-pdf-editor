"""File > New Document: the dialog, the unsaved tab it opens, Save, and the Ctrl+N shortcut."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QMessageBox

from pdfeditor.ui.dialogs.new_document import CUSTOM, NewDocumentDialog, default_size_name
from pdfeditor.ui.main_window import MainWindow
from pdfeditor.ui.settings import AppSettings

pytestmark = [pytest.mark.gui, pytest.mark.desktop_only]


def _prefs(tmp_path: Path) -> AppSettings:
    """Settings in a throwaway file, so a test never changes the user's preferences."""
    return AppSettings(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))


@pytest.fixture
def window(tmp_path: Path) -> Iterator[MainWindow]:
    # Not registered with qtbot: its teardown closes widgets before our fixtures run, and an
    # unsaved tab would then open a modal "save changes?" prompt and block the run.
    w = MainWindow()
    w.prefs = _prefs(tmp_path)
    yield w
    for view in w.views():
        view.session.undo_stack.set_clean()
    w.close()
    QApplication.processEvents()
    w.deleteLater()


def _answer(monkeypatch: pytest.MonkeyPatch, configure) -> None:
    """Answer the New Document dialog: ``configure`` sets its fields, then Create is pressed."""

    def fake_exec(self: NewDocumentDialog) -> int:
        configure(self)
        self.primary_clicked()
        return self.result()

    monkeypatch.setattr(NewDocumentDialog, "exec", fake_exec)


def _choose(dialog: NewDocumentDialog, name: str, *, landscape: bool, pages: int) -> None:
    dialog.size_input.setCurrentIndex(dialog.size_input.findData(name))
    dialog.orientation_input.setCurrentIndex(1 if landscape else 0)
    dialog.count_input.setValue(pages)


def test_default_size_follows_the_measurement_system() -> None:
    assert default_size_name(True) == "Letter"
    assert default_size_name(False) == "A4"


def test_first_use_offers_the_default_size(qtbot, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("pdfeditor.ui.dialogs.new_document._system_uses_us_units", lambda: True)
    dialog = NewDocumentDialog(_prefs(tmp_path))
    qtbot.addWidget(dialog)
    assert dialog.size_input.currentData() == "Letter"
    assert dialog.orientation_input.currentData() is False
    assert dialog.count_input.value() == 1


def test_letter_landscape_three_pages_opens_an_unsaved_tab(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answer(monkeypatch, lambda d: _choose(d, "Letter", landscape=True, pages=3))
    window.new_document()

    view = window.current_view()
    assert view is not None
    session = view.session
    assert session.display_name == "Untitled.pdf"
    assert session.save_target() is None
    assert session.is_dirty  # marked dirty: closing the tab asks to save
    with session.lock:
        assert session.document.page_count == 3
        rects = [session.document.page(i).rect for i in range(3)]
    assert all((r.width, r.height) == (792.0, 612.0) for r in rects)


def test_untitled_names_count_up_past_open_tabs(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answer(monkeypatch, lambda d: _choose(d, "A4", landscape=False, pages=1))
    window.new_document()
    window.new_document()
    names = [view.session.display_name for view in window.views()]
    assert names == ["Untitled.pdf", "Untitled 2.pdf"]


def test_save_asks_for_a_file_and_writes_a_valid_pdf(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _answer(monkeypatch, lambda d: _choose(d, "Letter", landscape=True, pages=3))
    window.new_document()
    target = tmp_path / "new-doc.pdf"
    asked: list[str] = []
    monkeypatch.setattr(window, "choose_save_path", lambda start: asked.append(start) or target)

    assert window.save() is True
    assert asked == ["Untitled.pdf"]
    assert target.exists()

    # Round trip: Elanero reopens it with three pages of the chosen size ...
    reopened = window.open_path(target)
    assert reopened is not None
    with reopened.session.lock:
        assert reopened.session.document.page_count == 3
        assert reopened.session.document.page(0).rect.width == 792.0
    # ... and the independent readers open and render it.
    with pikepdf.open(target) as pdf:
        assert len(pdf.pages) == 3
        box = [float(v) for v in pdf.pages[0].MediaBox]
        assert box[2] - box[0] == 792.0
        assert box[3] - box[1] == 612.0
    pdf_doc = pdfium.PdfDocument(str(target))
    try:
        assert pdf_doc[0].get_size() == (792.0, 612.0)
        assert pdf_doc[0].render(scale=1).to_pil().size == (792, 612)
    finally:
        pdf_doc.close()


def test_the_dialog_remembers_the_last_size(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    _answer(monkeypatch, lambda d: _choose(d, "Legal", landscape=True, pages=2))
    window.new_document()

    again = NewDocumentDialog(window.prefs)
    qtbot.addWidget(again)
    assert again.size_input.currentData() == "Legal"
    assert again.orientation_input.currentData() is True
    assert again.count_input.value() == 1  # the page count is not remembered


def test_a_custom_size_is_remembered_with_its_unit(qtbot, tmp_path: Path) -> None:
    prefs = _prefs(tmp_path)
    first = NewDocumentDialog(prefs)
    qtbot.addWidget(first)
    first.size_input.setCurrentIndex(first.size_input.findData(CUSTOM))
    first.unit_input.setCurrentIndex(first.unit_input.findData("in"))
    first.custom_width.setValue(8.5)
    first.custom_height.setValue(11.25)
    first.primary_clicked()  # accepts: the choice is saved

    again = NewDocumentDialog(prefs)
    qtbot.addWidget(again)
    assert again.size_input.currentData() == CUSTOM
    assert again.unit_input.currentData() == "in"
    assert again.custom_width.value() == 8.5
    assert again.custom_height.value() == 11.25


def test_a_preset_choice_still_restores_as_the_preset(qtbot, tmp_path: Path) -> None:
    prefs = _prefs(tmp_path)
    first = NewDocumentDialog(prefs)
    qtbot.addWidget(first)
    first.size_input.setCurrentIndex(first.size_input.findData(CUSTOM))
    first.unit_input.setCurrentIndex(first.unit_input.findData("in"))
    first.custom_width.setValue(8.5)
    first.custom_height.setValue(11.25)
    first.primary_clicked()
    # A later preset choice must not be overridden by the saved custom size.
    preset = NewDocumentDialog(prefs)
    qtbot.addWidget(preset)
    preset.size_input.setCurrentIndex(preset.size_input.findData("A5"))
    preset.primary_clicked()

    again = NewDocumentDialog(prefs)
    qtbot.addWidget(again)
    assert again.size_input.currentData() == "A5"
    assert again.custom_width.value() == 8.5  # the custom values are kept for later use


def test_custom_size_is_converted_and_turned_to_the_orientation(qtbot, tmp_path: Path) -> None:
    dialog = NewDocumentDialog(_prefs(tmp_path))
    qtbot.addWidget(dialog)
    dialog.size_input.setCurrentIndex(dialog.size_input.findData(CUSTOM))
    dialog.unit_input.setCurrentIndex(dialog.unit_input.findData("in"))
    dialog.custom_width.setValue(8.5)
    dialog.custom_height.setValue(11)
    dialog.orientation_input.setCurrentIndex(0)
    size = dialog.page_size()
    assert (round(size.width, 2), round(size.height, 2)) == (612.0, 792.0)
    dialog.orientation_input.setCurrentIndex(1)
    assert dialog.page_size().is_landscape


def test_a_size_outside_the_pdf_limit_is_refused(
    qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda _p, _t, text, *a: warnings.append(text))
    )
    dialog = NewDocumentDialog(_prefs(tmp_path))
    qtbot.addWidget(dialog)
    dialog.size_input.setCurrentIndex(dialog.size_input.findData(CUSTOM))
    dialog.unit_input.setCurrentIndex(dialog.unit_input.findData("pt"))
    dialog.custom_width.setValue(2.9)
    dialog.primary_clicked()
    assert warnings == ["The page size must be between 3 and 14,400 points."]
    assert dialog.result() == 0  # the dialog stays open


def test_ctrl_n_is_new_document_and_new_window_has_no_shortcut(window: MainWindow) -> None:
    assert window.act_new_document.shortcut() == QKeySequence(QKeySequence.StandardKey.New)
    assert window.act_new_window.shortcut().isEmpty()


def test_new_document_is_off_when_the_engine_cannot_add_pages(
    qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfeditor.ui.main_window import get_engine

    real = get_engine()

    class NoPageOps:
        """The real engine, except that it reports no page operations."""

        capabilities = replace(real.capabilities, page_ops=False)

        def __getattr__(self, name: str):
            return getattr(real, name)

    monkeypatch.setattr(MainWindow, "engine", lambda self: NoPageOps())
    w = MainWindow()
    w.prefs = _prefs(tmp_path)
    qtbot.addWidget(w)
    assert w.act_new_document.isEnabled() is False
    assert w.start_page.new_button.isEnabled() is False


def test_start_page_button_asks_for_a_new_document(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, qtbot
) -> None:
    asked: list[bool] = []
    monkeypatch.setattr(window, "new_document", lambda: asked.append(True))
    assert window.start_page.new_button.isEnabled()
    window.start_page.new_button.click()
    assert asked == [True]
