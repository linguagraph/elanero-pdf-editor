"""The three rows of design m4.md 2.2: which folders ``--mcp`` uses, by command line and by the
Preferences file (M4.1a, D68). Run through the parser and ``_config`` in-process, with no child."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from pdfeditor import bundle, mcp_settings
from pdfeditor.mcp import stdio
from pdfeditor.mcp_settings import Folder, McpSettings

pytestmark = pytest.mark.desktop_only


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setenv("PDFEDITOR_DATA_DIR", str(root))
    return root


def _config(args: list[str]) -> stdio.ServerConfig | None:
    return stdio._config(stdio._parser().parse_args(args))


def test_command_line_folders_win_over_the_switch(
    data_root: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    preferred, given = tmp_path / "Preferred", tmp_path / "Given"
    preferred.mkdir()
    given.mkdir()
    mcp_settings.save(McpSettings(enabled=True, folders=(Folder(path=str(preferred)),)))
    with caplog.at_level(logging.WARNING):
        config = _config(["--allow-dir", str(given)])
    assert config is not None
    assert config.allowed_dirs == (given,)
    assert "agent access" not in caplog.text.lower()


def test_bare_option_counts_as_given(data_root: Path, tmp_path: Path) -> None:
    preferred = tmp_path / "Preferred"
    preferred.mkdir()
    mcp_settings.save(McpSettings(enabled=True, folders=(Folder(path=str(preferred)),)))
    # An MCPB list that expanded to the bare option: given, so Preferences is ignored (D68).
    config = _config(["--allow-dir"])
    assert config is not None
    assert config.allowed_dirs == ()


def test_switch_off_means_no_folders_and_one_warning(
    data_root: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    preferred = tmp_path / "Preferred"
    preferred.mkdir()
    mcp_settings.save(McpSettings(enabled=False, folders=(Folder(path=str(preferred)),)))
    with caplog.at_level(logging.WARNING):
        config = _config([])
    assert config is not None
    assert config.allowed_dirs == ()
    assert config.overwrite_dirs == ()
    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert messages == ["Agent access is off in Preferences; every path tool will refuse its path."]


def test_switch_on_uses_the_preference_folders(
    data_root: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    contracts, scans = tmp_path / "Contracts", tmp_path / "Scans"
    contracts.mkdir()
    scans.mkdir()
    missing = tmp_path / "Disconnected"
    # Written by hand, as a user might edit it: save() would refuse the relative entry.
    entries = [
        {"path": str(contracts), "overwrite": False},
        {"path": str(scans), "overwrite": True},
        {"path": str(missing), "overwrite": False},
        {"path": "Relative", "overwrite": False},
    ]
    settings_file = data_root / "mcp" / "settings.json"
    settings_file.parent.mkdir(parents=True)
    settings_file.write_text(json.dumps({"version": 1, "enabled": True, "folders": entries}))
    with caplog.at_level(logging.WARNING):
        config = _config([])
    assert config is not None
    assert config.allowed_dirs == (contracts, scans)
    assert config.overwrite_dirs == (scans,)
    text = caplog.text
    assert "the folder does not exist" in text
    assert "not an absolute local path" in text
    assert "Disconnected" not in text and "Relative" not in text


def test_switch_on_with_no_folders_warns_once(
    data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mcp_settings.save(McpSettings(enabled=True))
    with caplog.at_level(logging.WARNING):
        config = _config([])
    assert config is not None
    assert config.allowed_dirs == ()
    assert [r.getMessage() for r in caplog.records].count(
        "No allowed folder: every path tool will refuse its path."
    ) == 1


def test_packaged_build_skips_a_stored_appdata_folder(
    data_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The Store build refuses a folder inside AppData (m3.md D52). The settings file keeps such a
    folder, so the server must skip it at start while still serving the other folders."""
    local, roaming = tmp_path / "Local", tmp_path / "Roaming"
    stored = local / "Temp" / "contracts"
    documents = tmp_path / "Documents"
    for folder in (stored, roaming, documents):
        folder.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setattr(bundle, "is_packaged", lambda: True)
    mcp_settings.save(
        McpSettings(enabled=True, folders=(Folder(path=str(stored)), Folder(path=str(documents)))),
    )
    with caplog.at_level(logging.WARNING):
        config = _config([])
    assert config is not None
    assert config.allowed_dirs == (documents,)
    assert "inside AppData" in caplog.text
    assert "contracts" not in caplog.text


def test_missing_settings_file_is_switch_off(data_root: Path) -> None:
    config = _config([])
    assert config is not None
    assert config.allowed_dirs == ()
