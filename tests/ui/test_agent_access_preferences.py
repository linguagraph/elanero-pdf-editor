"""Preferences → Agent access (M4.1b, design m4.md 2.3): the switch is off by default, folders are
added and removed and saved to the settings file, a refused folder is not added, Copy configuration
puts valid JSON on the clipboard for each host, and the guide link opens the MCP page."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog, QPushButton

from pdfeditor import mcp_settings
from pdfeditor.mcp_settings import Folder, McpSettings
from pdfeditor.ui import help as help_module
from pdfeditor.ui.dialogs import preferences as prefs_module
from pdfeditor.ui.dialogs.preferences import AGENT_HOSTS, CATEGORIES, PreferencesDialog
from pdfeditor.ui.settings import AppSettings
from pdfeditor.ui.style.qss import stylesheet
from pdfeditor.ui.style.tokens import build_colors

pytestmark = [pytest.mark.gui, pytest.mark.desktop_only]


@pytest.fixture
def settings(tmp_path: Path) -> AppSettings:
    return AppSettings(QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat))


@pytest.fixture
def agent_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The per-user data folder the settings file lives in, redirected to a temporary folder."""
    data = tmp_path / "data"
    monkeypatch.setattr(mcp_settings, "data_dir", lambda: data)
    return data


def _open(qtbot: object, settings: AppSettings) -> PreferencesDialog:
    dialog = PreferencesDialog(settings)
    qtbot.addWidget(dialog)  # type: ignore[attr-defined]
    dialog.show_category("Agent access")
    return dialog


def _folder_paths(dialog: PreferencesDialog) -> list[str]:
    return [
        dialog.folder_table.item(row, 0).text() for row in range(dialog.folder_table.rowCount())
    ]


def test_the_switch_is_off_by_default_and_greys_the_folders(
    qtbot: object, settings: AppSettings, agent_dir: Path
) -> None:
    dialog = _open(qtbot, settings)
    assert not dialog.agent_switch.isChecked()
    assert dialog.folder_table.rowCount() == 0
    assert not dialog.folder_table.isEnabled()
    assert not dialog.copy_button.isEnabled()
    assert dialog.guide_button.isEnabled()  # the guide link stays usable with the switch off
    dialog.agent_switch.setChecked(True)
    assert dialog.folder_table.isEnabled()
    assert dialog.copy_button.isEnabled()


def test_adding_and_removing_a_folder_updates_the_settings_file(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contracts = tmp_path / "Contracts"
    contracts.mkdir()
    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args, **_kw: str(contracts))
    dialog._add_folder()
    assert _folder_paths(dialog) == [str(contracts)]
    dialog.folder_table.item(0, 1).setCheckState(Qt.CheckState.Checked)
    dialog.accept()

    saved = mcp_settings.load()
    assert saved == McpSettings(enabled=True, folders=(Folder(str(contracts), overwrite=True),))

    reopened = _open(qtbot, settings)
    assert reopened.agent_switch.isChecked()
    assert _folder_paths(reopened) == [str(contracts)]
    assert reopened.folder_table.item(0, 1).checkState() == Qt.CheckState.Checked

    reopened.folder_table.selectRow(0)
    reopened._remove_folder()
    reopened.accept()
    assert mcp_settings.load() == McpSettings(enabled=True, folders=())


def test_a_refused_folder_is_not_added(
    qtbot: object, settings: AppSettings, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = _open(qtbot, settings)
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_args, **_kw: "\\\\server\\share\\files"
    )
    dialog._add_folder()
    assert dialog.folder_table.rowCount() == 0
    assert "not an absolute local path" in dialog.folder_message.text()
    assert "server" not in dialog.folder_message.text()  # the reason names no folder


@pytest.mark.parametrize("host", list(AGENT_HOSTS))
def test_copy_configuration_puts_valid_json_on_the_clipboard(
    qtbot: object, settings: AppSettings, agent_dir: Path, host: str
) -> None:
    dialog = _open(qtbot, settings)
    dialog.copy_configuration(host)
    config = json.loads(QGuiApplication.clipboard().text())
    # VS Code keeps its servers under "servers" (m3.md 5.1).
    entry = config["servers"]["elanero"] if host == "vscode" else config["mcpServers"]["elanero"]
    if host == "claude-desktop":
        assert "type" not in entry
    else:
        assert entry["type"] == "stdio"
    assert entry["args"][-1] == "--mcp"
    assert "--allow-dir" not in entry["args"]  # the server follows Preferences, not the host
    assert "--allow-overwrite" not in entry["args"]
    assert AGENT_HOSTS[host] in dialog.copy_status.text()


def test_the_copy_menu_offers_each_host(
    qtbot: object, settings: AppSettings, agent_dir: Path
) -> None:
    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)
    menu = dialog.copy_button.menu()
    assert menu is not None
    assert [action.text() for action in menu.actions()] == list(AGENT_HOSTS.values())
    menu.actions()[0].trigger()
    config = json.loads(QGuiApplication.clipboard().text())
    assert config["mcpServers"]["elanero"]["args"][-1] == "--mcp"


def test_the_guide_link_opens_the_mcp_page(
    qtbot: object, settings: AppSettings, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(prefs_module, "open_docs", lambda page, _parent=None: opened.append(page))
    dialog = _open(qtbot, settings)
    dialog.guide_button.click()
    assert opened == ["mcp/"]
    assert help_module.docs_url("mcp/").endswith("/guide/mcp/")


@pytest.mark.skipif(os.path.normcase("A") == "A", reason="folder names compare by case on Windows")
def test_the_same_folder_with_other_case_is_added_once(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docs = tmp_path / "Docs"
    docs.mkdir()
    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args, **_kw: str(docs))
    dialog._add_folder()
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_args, **_kw: str(docs).swapcase()
    )
    dialog._add_folder()
    assert _folder_paths(dialog) == [str(docs)]  # the first spelling stays


def test_a_malformed_settings_file_is_kept_unless_an_agent_setting_changes(
    qtbot: object, settings: AppSettings, agent_dir: Path
) -> None:
    path = mcp_settings.settings_path()
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    dialog = _open(qtbot, settings)
    assert "could not be read" in dialog.folder_message.text()
    dialog.accept()  # a plain OK with no change
    assert path.read_text(encoding="utf-8") == "{not json"

    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)
    dialog.accept()  # a changed setting replaces the file
    assert mcp_settings.load() == McpSettings(enabled=True, folders=())


def test_an_invalid_stored_folder_is_removed_on_ok(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = mcp_settings.settings_path()
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"version": 1, "enabled": True, "folders": [{"path": "relative\\dir"}]}),
        encoding="utf-8",
    )
    warnings: list[str] = []
    notices: list[str] = []
    monkeypatch.setattr(
        prefs_module.QMessageBox, "warning", lambda *a, **_kw: warnings.append(str(a[2]))
    )
    monkeypatch.setattr(
        prefs_module.QMessageBox, "information", lambda *a, **_kw: notices.append(str(a[2]))
    )
    dialog = _open(qtbot, settings)
    assert _folder_paths(dialog) == ["relative\\dir"]
    dialog.accept()
    assert warnings == []
    assert len(notices) == 1
    assert "relative\\dir" in notices[0]  # the notice names the folder it removed
    assert mcp_settings.load() == McpSettings(enabled=True, folders=())


def test_switching_agent_access_on_and_off_replaces_an_unreadable_file(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The file says enabled, but it could not be read when Preferences opened.
    path = mcp_settings.settings_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "enabled": True, "folders": []}), encoding="utf-8")
    monkeypatch.setattr(mcp_settings, "load_checked", lambda *_a, **_kw: None)
    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)
    dialog.agent_switch.setChecked(False)  # back to the defaults, but a change was made
    dialog.accept()
    # Read the file itself: load() goes through the patched load_checked and would hide the result.
    assert json.loads(path.read_text(encoding="utf-8"))["enabled"] is False


def test_an_unreadable_file_with_no_change_is_kept(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = mcp_settings.settings_path()
    path.parent.mkdir(parents=True)
    original = json.dumps({"version": 1, "enabled": True, "folders": []})
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(mcp_settings, "load_checked", lambda *_a, **_kw: None)
    dialog = _open(qtbot, settings)
    dialog.accept()
    assert path.read_text(encoding="utf-8") == original


def test_a_failed_save_shows_the_warning_and_keeps_the_old_file(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = mcp_settings.settings_path()
    path.parent.mkdir(parents=True)
    old = json.dumps({"version": 1, "enabled": False, "folders": []})
    path.write_text(old, encoding="utf-8")
    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)

    def refuse(*_args: object, **_kw: object) -> None:
        raise OSError("disk full")

    warnings: list[str] = []
    monkeypatch.setattr(mcp_settings, "save", refuse)
    monkeypatch.setattr(
        prefs_module.QMessageBox, "warning", lambda *a, **_kw: warnings.append(str(a[2]))
    )
    dialog.accept()
    assert len(warnings) == 1
    assert "couldn't be saved" in warnings[0]
    assert path.read_text(encoding="utf-8") == old


def test_a_failed_save_does_not_claim_that_folders_were_removed(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = mcp_settings.settings_path()
    path.parent.mkdir(parents=True)
    old = json.dumps({"version": 1, "enabled": True, "folders": [{"path": "relative\\dir"}]})
    path.write_text(old, encoding="utf-8")

    def refuse(*_args: object, **_kw: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mcp_settings, "save", refuse)
    warnings: list[str] = []
    notices: list[str] = []
    monkeypatch.setattr(
        prefs_module.QMessageBox, "warning", lambda *a, **_kw: warnings.append(str(a[2]))
    )
    monkeypatch.setattr(
        prefs_module.QMessageBox, "information", lambda *a, **_kw: notices.append(str(a[2]))
    )
    dialog = _open(qtbot, settings)
    dialog.accept()
    assert len(warnings) == 1
    assert notices == []
    assert path.read_text(encoding="utf-8") == old


def test_the_folder_limit_refuses_a_33rd_folder(
    qtbot: object,
    settings: AppSettings,
    agent_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = _open(qtbot, settings)
    dialog.agent_switch.setChecked(True)
    for index in range(mcp_settings.MAX_FOLDERS):
        dialog._append_folder(Folder(path=str(tmp_path / f"f{index}")))

    def must_not_open(*_args: object, **_kw: object) -> str:
        raise AssertionError("the dialog must not open at the limit")

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", must_not_open)
    dialog._add_folder()
    assert dialog.folder_table.rowCount() == mcp_settings.MAX_FOLDERS
    assert str(mcp_settings.MAX_FOLDERS) in dialog.folder_message.text()


def test_remove_ignores_a_current_row_that_is_not_highlighted(
    qtbot: object, settings: AppSettings, agent_dir: Path, tmp_path: Path
) -> None:
    dialog = _open(qtbot, settings)
    dialog._append_folder(Folder(path=str(tmp_path / "kept")))
    dialog.folder_table.setCurrentCell(0, 0)
    dialog.folder_table.clearSelection()  # the current row stays, the highlight goes
    dialog._remove_folder()
    assert dialog.folder_message.text() == "Select a folder to remove."
    assert _folder_paths(dialog) == [str(tmp_path / "kept")]


def test_remove_with_no_selection_shows_a_hint(
    qtbot: object, settings: AppSettings, agent_dir: Path, tmp_path: Path
) -> None:
    dialog = _open(qtbot, settings)
    dialog._append_folder(Folder(path=str(tmp_path / "kept")))
    dialog.folder_table.clearSelection()
    dialog.folder_table.setCurrentCell(-1, -1)
    dialog._remove_folder()
    assert dialog.folder_message.text() == "Select a folder to remove."
    assert _folder_paths(dialog) == [str(tmp_path / "kept")]


def test_the_one_file_caption_shows_only_when_there_is_a_notice(
    qtbot: object, settings: AppSettings, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prefs_module.mcp_config, "one_file_notice", lambda: "one-file note")
    dialog = _open(qtbot, settings)
    assert not dialog.one_file_caption.isHidden()
    dialog.copy_configuration("vscode")  # copying still works on the one-file build
    assert json.loads(QGuiApplication.clipboard().text())["servers"]["elanero"]


def test_the_one_file_caption_is_hidden_without_a_notice(
    qtbot: object, settings: AppSettings, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prefs_module.mcp_config, "one_file_notice", lambda: None)
    dialog = _open(qtbot, settings)
    assert dialog.one_file_caption.isHidden()


# Issue #1119: the buttons at the bottom of the Agent access page were cut off. The tests lay the
# page out at its own minimum width (the offscreen font hides the bug at the dialog's natural
# width), with the app style sheet, whose min-width for every QPushButton is what clipped them.


def _styled_dialog(qtbot: object, settings: AppSettings) -> PreferencesDialog:
    dialog = PreferencesDialog(settings)
    qtbot.addWidget(dialog)  # type: ignore[attr-defined]
    dialog.setStyleSheet(stylesheet(build_colors("light")))
    return dialog


def _agent_page(dialog: PreferencesDialog) -> object:
    return dialog.pages.widget(CATEGORIES.index("Agent access"))


def _lay_out_at_minimum(dialog: PreferencesDialog) -> None:
    dialog.show_category("Agent access")
    dialog.show()
    page = _agent_page(dialog)
    width = page.minimumSizeHint().width()  # type: ignore[attr-defined]
    page.resize(width, page.height())  # type: ignore[attr-defined]
    page.layout().setGeometry(QRect(0, 0, width, page.height()))  # type: ignore[attr-defined]


def _in_page(dialog: PreferencesDialog, button: QPushButton) -> QRect:
    page = _agent_page(dialog)
    return QRect(button.mapTo(page, QPoint(0, 0)), button.size())  # type: ignore[attr-defined]


def _agent_buttons(dialog: PreferencesDialog) -> tuple[QPushButton, ...]:
    return (
        dialog.copy_button,
        dialog.guide_button,
        dialog.activity_button,
        dialog.add_folder_button,
        dialog.remove_folder_button,
    )


def test_the_agent_buttons_are_not_cut_at_the_page_minimum_width(
    qtbot: object, settings: AppSettings, agent_dir: Path
) -> None:
    dialog = _styled_dialog(qtbot, settings)
    _lay_out_at_minimum(dialog)
    for button in _agent_buttons(dialog):
        assert button.width() >= button.sizeHint().width(), button.text()
    links = (dialog.copy_button, dialog.guide_button, dialog.activity_button)
    for i, first in enumerate(links):
        for second in links[i + 1 :]:
            assert not _in_page(dialog, first).intersects(_in_page(dialog, second))


def test_the_guide_and_activity_log_have_their_own_row(
    qtbot: object, settings: AppSettings, agent_dir: Path
) -> None:
    dialog = _styled_dialog(qtbot, settings)
    _lay_out_at_minimum(dialog)
    copy = _in_page(dialog, dialog.copy_button)
    guide = _in_page(dialog, dialog.guide_button)
    activity = _in_page(dialog, dialog.activity_button)
    assert copy.top() != guide.top()  # the copy button keeps its help text under it
    assert guide.top() == activity.top()
    assert activity.left() > guide.left()


def test_longer_button_text_widens_the_dialog_instead_of_cutting_it(
    qtbot: object, settings: AppSettings, agent_dir: Path
) -> None:
    dialog = _styled_dialog(qtbot, settings)
    for button in _agent_buttons(dialog):
        # About 35 % longer, as the pseudo-translation in test_a11y_u10.py makes it
        button.setText(button.text() + "~" * max(2, len(button.text()) * 35 // 100))
    _lay_out_at_minimum(dialog)
    assert dialog.width() >= dialog.minimumSizeHint().width()
    for button in _agent_buttons(dialog):
        assert button.width() >= button.sizeHint().width(), button.text()
