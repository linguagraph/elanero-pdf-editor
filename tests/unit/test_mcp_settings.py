"""The agent access settings file (design m4.md 2.1, M4.1a): defaults, round trip, malformed input,
folder rules and the atomic save."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pdfeditor import bundle, mcp_settings
from pdfeditor.mcp_settings import Folder, McpSettings

pytestmark = pytest.mark.desktop_only


def test_missing_file_gives_the_defaults(tmp_path: Path) -> None:
    assert mcp_settings.load(tmp_path / "settings.json") == McpSettings()
    assert McpSettings() == McpSettings(enabled=False, folders=())


def test_round_trip(tmp_path: Path) -> None:
    target = tmp_path / "mcp" / "settings.json"
    folders = (Folder(path=str(tmp_path / "Contracts")), Folder(path=str(tmp_path), overwrite=True))
    settings = McpSettings(enabled=True, folders=folders)
    mcp_settings.save(settings, target)
    assert mcp_settings.load(target) == settings
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["enabled"] is True
    assert data["folders"][1] == {"path": str(tmp_path), "overwrite": True}


def test_malformed_file_gives_defaults_and_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "settings.json"
    target.write_text('{"version": 1, "enabled": "yes"', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pdfeditor.mcp_settings"):
        assert mcp_settings.load(target) == McpSettings()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert str(target) not in warnings[0].getMessage()
    assert "settings.json" not in warnings[0].getMessage()


@pytest.mark.parametrize(
    "payload",
    [
        {"enabled": True},  # no version
        {"version": 2, "enabled": True, "folders": []},
        {"version": 1, "enabled": 1, "folders": []},
        {"version": 1, "enabled": False, "folders": [{"path": 5}]},
        {"version": 1, "enabled": False, "folders": [{"path": "C:/x", "overwrite": "no"}]},
        {"version": 1, "enabled": False, "folders": [{"path": "C:/x"}] * 33},
        [],
    ],
)
def test_unknown_shapes_give_defaults(
    tmp_path: Path, payload: object, caplog: pytest.LogCaptureFixture
) -> None:
    target = tmp_path / "settings.json"
    target.write_text(json.dumps(payload), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pdfeditor.mcp_settings"):
        assert mcp_settings.load(target) == McpSettings()
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_unreadable_file_gives_defaults(tmp_path: Path) -> None:
    # A directory where the file should be cannot be read as text.
    target = tmp_path / "settings.json"
    target.mkdir()
    assert mcp_settings.load(target) == McpSettings()


def test_deeply_nested_file_gives_defaults_and_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # json.loads raises RecursionError here, which is a RuntimeError, not a ValueError.
    target = tmp_path / "settings.json"
    target.write_text("[" * 100000, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pdfeditor.mcp_settings"):
        assert mcp_settings.load(target) == McpSettings()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert str(target) not in warnings[0].getMessage()


def test_data_folder_failure_gives_defaults_and_one_warning(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_data_dir() -> Path:
        raise OSError("data folder is read-only")

    monkeypatch.setattr(mcp_settings, "data_dir", failing_data_dir)
    with caplog.at_level(logging.WARNING, logger="pdfeditor.mcp_settings"):
        assert mcp_settings.load() == McpSettings()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "read-only" not in warnings[0].getMessage()


def test_folder_rules(tmp_path: Path) -> None:
    assert mcp_settings.folder_problem(str(tmp_path)) is None
    assert mcp_settings.folder_problem("Contracts") == "not an absolute local path"
    assert mcp_settings.folder_problem("\\\\server\\share") == "not an absolute local path"
    assert mcp_settings.folder_problem("\\\\?\\C:\\Users") == "not an absolute local path"
    assert mcp_settings.folder_problem("\\\\.\\C:") == "not an absolute local path"
    assert mcp_settings.folder_problem("C:\\x\0y") == "not an absolute local path"
    assert mcp_settings.folder_problem("${DOCUMENTS}") == "an unexpanded placeholder"


def test_packaged_build_refuses_appdata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Store build redirects AppData writes (m3.md 7.1, D52); a folder under it is refused,
    and the same folder is fine in the installer or portable build."""
    local = tmp_path / "Local"
    roaming = tmp_path / "Roaming"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(roaming))
    inside = str(local / "Temp" / "contracts")
    monkeypatch.setattr(bundle, "is_packaged", lambda: False)
    assert mcp_settings.folder_problem(inside) is None
    monkeypatch.setattr(bundle, "is_packaged", lambda: True)
    assert mcp_settings.folder_problem(inside) == (
        "inside AppData, which the Microsoft Store version redirects"
    )
    assert mcp_settings.folder_problem(str(roaming / "x")) is not None
    assert mcp_settings.folder_problem(str(tmp_path / "Documents")) is None


def _packaged_with_app_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pretend to be the Store build, with LOCALAPPDATA and APPDATA under tmp_path; return Local."""
    local = tmp_path / "Local"
    local.mkdir()
    (tmp_path / "Roaming").mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setattr(bundle, "is_packaged", lambda: True)
    return local


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_packaged_refuses_junction_into_appdata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A junction outside AppData that points into it names the redirected folder (D52). Its text is
    outside AppData, so only the real location shows the refusal."""
    local = _packaged_with_app_data(tmp_path, monkeypatch)
    target = local / "Temp" / "contracts"
    target.mkdir(parents=True)
    link = tmp_path / "shared"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True)
    assert mcp_settings.folder_problem(str(link)) == (
        "inside AppData, which the Microsoft Store version redirects"
    )


@pytest.mark.skipif(sys.platform != "win32", reason="8.3 short names are a Windows feature")
def test_packaged_refuses_short_name_into_appdata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same folder under its 8.3 short name is still under AppData (D52)."""
    local = _packaged_with_app_data(tmp_path, monkeypatch)
    folder = local / "Temp" / "contracts"
    folder.mkdir(parents=True)
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(folder), buffer, 32768)  # type: ignore[attr-defined]
    short = buffer.value[:length]
    if not short or short.lower() == str(folder).lower():
        pytest.skip("8.3 short names are not generated on this volume")
    assert mcp_settings.folder_problem(short) == (
        "inside AppData, which the Microsoft Store version redirects"
    )


def test_packaged_refuses_parent_of_appdata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder that holds AppData, such as the user profile, is refused in the Store build: an
    agent could write into AppData below it."""
    _packaged_with_app_data(tmp_path, monkeypatch)
    assert mcp_settings.folder_problem(str(tmp_path)) == (
        "a folder that contains AppData, which the Microsoft Store version redirects"
    )
    assert mcp_settings.folder_problem(str(tmp_path.parent)) is not None


def test_packaged_unset_variables_use_the_profile_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With LOCALAPPDATA and APPDATA unset, the profile's AppData folders still count (as the launch
    code does), so the check does not pass silently."""
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(bundle, "is_packaged", lambda: True)
    inside = tmp_path / "AppData" / "Local" / "Temp" / "x"
    assert mcp_settings.folder_problem(str(inside)) == (
        "inside AppData, which the Microsoft Store version redirects"
    )


def test_stored_appdata_folder_still_saves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored AppData folder must not stop the switch from being saved: the server skips it at
    start, and the Preferences dialog must be able to turn agent access off (review of M3.6)."""
    local = _packaged_with_app_data(tmp_path, monkeypatch)
    inside = str(local / "Temp" / "contracts")
    target = tmp_path / "settings.json"
    mcp_settings.save(McpSettings(enabled=False, folders=(Folder(path=inside),)), target)
    assert mcp_settings.load(target) == McpSettings(enabled=False, folders=(Folder(path=inside),))
    with pytest.raises(ValueError):
        mcp_settings.save(McpSettings(folders=(Folder(path="relative"),)), target)


def test_save_refuses_what_load_would_refuse(tmp_path: Path) -> None:
    target = tmp_path / "settings.json"
    with pytest.raises(ValueError):
        mcp_settings.save(McpSettings(folders=(Folder(path="relative"),)), target)
    many = tuple(Folder(path=str(tmp_path)) for _ in range(33))
    with pytest.raises(ValueError):
        mcp_settings.save(McpSettings(folders=many), target)
    assert not target.exists()


def test_save_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "settings.json"
    mcp_settings.save(McpSettings(enabled=True), target)
    before = target.read_text(encoding="utf-8")
    replaced: list[tuple[str, str]] = []
    real_replace = os.replace

    def failing_replace(src: str, dst: str) -> None:
        replaced.append((src, dst))
        raise OSError("disk full")

    monkeypatch.setattr(mcp_settings.os, "replace", failing_replace)
    with pytest.raises(OSError):
        mcp_settings.save(McpSettings(enabled=False), target)
    # The temporary file sits beside the target, the target is untouched, and no temp is left.
    ((src, dst),) = replaced
    assert Path(src).parent == tmp_path and Path(dst) == target
    assert target.read_text(encoding="utf-8") == before
    assert not Path(src).exists()

    monkeypatch.setattr(mcp_settings.os, "replace", real_replace)
    mcp_settings.save(McpSettings(enabled=False), target)
    assert mcp_settings.load(target) == McpSettings(enabled=False)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]
