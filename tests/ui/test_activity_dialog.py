"""The activity log viewer (M4.2b, design m4.md 3.3): rows newest first with the five columns, no
document text in the table, the empty state, Clear asks first, and the Preferences button opens it.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from pdfeditor import mcp_settings
from pdfeditor.ui.dialogs import activity as activity_module
from pdfeditor.ui.dialogs import preferences as prefs_module
from pdfeditor.ui.dialogs.activity import ActivityDialog
from pdfeditor.ui.dialogs.preferences import PreferencesDialog
from pdfeditor.ui.settings import AppSettings

pytestmark = [pytest.mark.gui, pytest.mark.desktop_only]

NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def agent_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The per-user data folder, redirected to a temporary folder."""
    data = tmp_path / "data"
    monkeypatch.setattr(mcp_settings, "data_dir", lambda: data)
    return data


def _log_line(moment: datetime, tool: str, file: str, **extra: object) -> str:
    entry: dict[str, object] = {
        "t": moment.strftime("%Y-%m-%dT%H:%M:%S") + ".000Z",
        "tool": tool,
        "file": file,
        "result": "ok",
        "ms": 3,
        "live": False,
        "client": "claude-desktop",
    }
    entry.update(extra)
    return json.dumps(entry) + "\n"


def _write_log(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "20261212T000000-8.jsonl").write_text(
        _log_line(NOW - timedelta(minutes=10), "pages_rotate", "report.pdf")
        + _log_line(
            NOW - timedelta(minutes=1),
            "search",
            "contract.pdf",
            result="DECLINED",
            text="SECRET WORDS IN THE DOCUMENT",
        ),
        encoding="utf-8",
    )


def _cells(dialog: ActivityDialog) -> list[list[str]]:
    table = dialog.table
    return [
        [table.item(row, column).text() for column in range(table.columnCount())]
        for row in range(table.rowCount())
    ]


def test_the_dialog_lists_newest_first_and_never_shows_document_text(
    qtbot: object, agent_dir: Path
) -> None:
    _write_log(mcp_settings.activity_dir())
    dialog = ActivityDialog()
    qtbot.addWidget(dialog)  # type: ignore[attr-defined]
    cells = _cells(dialog)
    assert [row[1] for row in cells] == ["search", "pages_rotate"]
    assert cells[0][2] == "contract.pdf"
    assert cells[0][3] == "DECLINED"
    assert cells[0][4] == "claude-desktop"
    assert not dialog.table.isHidden()
    assert dialog.empty_message.isHidden()
    assert all("SECRET" not in cell for row in cells for cell in row)


def test_an_empty_log_shows_the_empty_message(qtbot: object, agent_dir: Path) -> None:
    dialog = ActivityDialog()
    qtbot.addWidget(dialog)  # type: ignore[attr-defined]
    assert _cells(dialog) == []
    assert dialog.table.isHidden()
    assert not dialog.empty_message.isHidden()
    assert not dialog.clear_button.isEnabled()


def test_clear_asks_first_and_deletes_only_when_confirmed(
    qtbot: object, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_log(mcp_settings.activity_dir())
    dialog = ActivityDialog()
    qtbot.addWidget(dialog)  # type: ignore[attr-defined]
    asked: list[str] = []

    def decline(*args: object) -> bool:
        asked.append("asked")
        return False

    monkeypatch.setattr(activity_module, "confirm_destructive", decline)
    dialog.clear_log()
    assert asked == ["asked"]
    assert len(_cells(dialog)) == 2  # declined: nothing deleted

    monkeypatch.setattr(activity_module, "confirm_destructive", lambda *args: True)
    dialog.clear_log()
    assert _cells(dialog) == []
    assert not list(mcp_settings.activity_dir().glob("*.jsonl"))


def test_the_preferences_button_opens_the_viewer_even_with_agent_access_off(
    qtbot: object, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AppSettings(
        QSettings(str(agent_dir.parent / "prefs.ini"), QSettings.Format.IniFormat)
    )
    dialog = PreferencesDialog(settings)
    qtbot.addWidget(dialog)  # type: ignore[attr-defined]
    dialog.show_category("Agent access")
    assert not dialog.agent_switch.isChecked()
    assert dialog.activity_button.isEnabled()
    opened: list[object] = []
    monkeypatch.setattr(prefs_module.ActivityDialog, "exec", lambda self: opened.append(self) or 0)
    dialog.activity_button.click()
    assert len(opened) == 1
