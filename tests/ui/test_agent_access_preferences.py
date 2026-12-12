"""Preferences → Agent access (M4.1b, design m4.md 2.3): the switch is off by default, folders are
added and removed and saved to the settings file, a refused folder is not added, Copy configuration
puts valid JSON on the clipboard for each host, and the guide link opens the MCP page."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog

from pdfeditor import mcp_settings
from pdfeditor.mcp_settings import Folder, McpSettings
from pdfeditor.ui import help as help_module
from pdfeditor.ui.dialogs import preferences as prefs_module
from pdfeditor.ui.dialogs.preferences import AGENT_HOSTS, PreferencesDialog
from pdfeditor.ui.settings import AppSettings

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
