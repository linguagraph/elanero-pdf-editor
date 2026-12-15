"""The config snippets (design m3.md 5, slice M3.4): shapes per host, paths, the Store alias, the
one-file note, the Documents default, usage errors and the console-less output."""

from __future__ import annotations

import io
import json
import logging
import sys
from pathlib import Path

import pytest

from pdfeditor import app, bundle, mcp_config

pytestmark = pytest.mark.desktop_only

_HOSTS = ("claude-desktop", "claude-code", "vscode")


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = mcp_config.main(list(args))
    return code, capsys.readouterr().out


def _source_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bundle, "is_frozen", lambda: False)


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bundle, "is_frozen", lambda: True)


def test_each_host_has_its_own_shape(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _source_run(monkeypatch)
    for host in _HOSTS:
        code, out = _run(capsys, "--mcp-config", host, "--allow-dir", str(tmp_path))
        assert code == 0
        data = json.loads(out)
        if host == "vscode":
            entry = data["servers"]["elanero"]
            assert entry["type"] == "stdio"
        elif host == "claude-code":
            entry = data["mcpServers"]["elanero"]
            assert entry["type"] == "stdio"
            assert entry["env"] == {}
        else:
            entry = data["mcpServers"]["elanero"]
            assert "type" not in entry
        assert entry["command"] == sys.executable
        assert entry["args"] == ["-m", "pdfeditor", "--mcp", "--allow-dir", str(tmp_path)]


def test_paths_with_spaces_and_backslashes_round_trip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _source_run(monkeypatch)
    folder = tmp_path / "My Contracts" / "Q1 été"
    folder.mkdir(parents=True)
    overwrite = tmp_path / "Out"
    overwrite.mkdir()
    code, out = _run(
        capsys,
        "--mcp-config",
        "claude-desktop",
        "--allow-dir",
        str(folder),
        "--allow-overwrite",
        str(overwrite),
    )
    assert code == 0
    args = json.loads(out)["mcpServers"]["elanero"]["args"]
    assert args[-4:] == ["--allow-dir", str(folder), "--allow-overwrite", str(overwrite)]
    assert "é" in out  # written as UTF-8, not escaped


def test_frozen_installer_copy_uses_its_own_exe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    exe = tmp_path / "Elanero.exe"
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(bundle, "is_frozen", lambda: True)
    monkeypatch.setattr(bundle, "channel", lambda: "Installer")
    code, out = _run(capsys, "--mcp-config", "vscode", "--allow-dir", str(tmp_path))
    assert code == 0
    entry = json.loads(out)["servers"]["elanero"]
    assert entry["command"] == str(exe)
    assert entry["args"] == ["--mcp", "--allow-dir", str(tmp_path)]


def test_store_copy_uses_the_execution_alias(
    monkeypatch: pytest.MonkeyPatch,
    frozen: None,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(bundle, "channel", lambda: "Microsoft Store")
    alias = tmp_path / "Microsoft" / "WindowsApps" / "Elanero.exe"
    alias.parent.mkdir(parents=True)
    alias.write_bytes(b"")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    code, out = _run(capsys, "--mcp-config", "claude-desktop", "--allow-dir", str(tmp_path))
    assert code == 0
    assert json.loads(out)["mcpServers"]["elanero"]["command"] == str(alias)


def test_store_copy_warns_when_the_alias_is_off(
    monkeypatch: pytest.MonkeyPatch,
    frozen: None,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(bundle, "channel", lambda: "Microsoft Store")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with caplog.at_level(logging.WARNING):
        code, _ = _run(capsys, "--mcp-config", "vscode", "--allow-dir", str(tmp_path))
    assert code == 0
    assert "execution alias is missing" in caplog.text


def test_one_file_build_gets_a_note(
    monkeypatch: pytest.MonkeyPatch,
    frozen: None,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(sys, "executable", str(app_dir / "Elanero.exe"))
    monkeypatch.setattr(bundle, "channel", lambda: "Portable")
    unpacked = tmp_path / "temp" / "_MEI1234"
    unpacked.mkdir(parents=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(unpacked), raising=False)
    with caplog.at_level(logging.WARNING):
        code, out = _run(capsys, "--mcp-config", "claude-code", "--allow-dir", str(tmp_path))
    assert code == 0
    assert mcp_config.one_file_notice() in caplog.text
    assert "not supported for agent access" in caplog.text
    assert json.loads(out)["mcpServers"]["elanero"]["command"] == str(app_dir / "Elanero.exe")


@pytest.mark.parametrize("channel", ["Installer", "Microsoft Store"])
def test_installed_copies_have_no_notice(
    monkeypatch: pytest.MonkeyPatch, frozen: None, tmp_path: Path, channel: str
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(sys, "executable", str(app_dir / "Elanero.exe"))
    monkeypatch.setattr(bundle, "channel", lambda: channel)
    monkeypatch.setattr(sys, "_MEIPASS", str(app_dir / "_internal"), raising=False)
    assert mcp_config.one_file_notice() is None


def test_source_run_has_no_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    _source_run(monkeypatch)
    assert mcp_config.one_file_notice() is None


def test_folder_build_gets_no_note(
    monkeypatch: pytest.MonkeyPatch,
    frozen: None,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(sys, "executable", str(app_dir / "Elanero.exe"))
    monkeypatch.setattr(bundle, "channel", lambda: "Portable")
    monkeypatch.setattr(sys, "_MEIPASS", str(app_dir / "_internal"), raising=False)
    with caplog.at_level(logging.WARNING):
        code, _ = _run(capsys, "--mcp-config", "vscode", "--allow-dir", str(tmp_path))
    assert code == 0
    assert "one-file" not in caplog.text


def test_no_folder_means_the_documents_folder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _source_run(monkeypatch)
    documents = tmp_path / "Documents"
    monkeypatch.setattr(mcp_config, "_documents_folder", lambda: documents)
    code, out = _run(capsys, "--mcp-config", "claude-desktop")
    assert code == 0
    args = json.loads(out)["mcpServers"]["elanero"]["args"]
    assert args[-2:] == ["--allow-dir", str(documents)]


def test_packaged_default_documents_folder_in_appdata_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The default folder gets the same packaged AppData rule as a given one (D52): a snippet must
    not name a folder the server would refuse at start."""
    _source_run(monkeypatch)
    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setattr(bundle, "is_packaged", lambda: True)
    monkeypatch.setattr(mcp_config, "_documents_folder", lambda: local / "Temp" / "docs")
    code, out = _run(capsys, "--mcp-config", "claude-desktop")
    assert code == 2
    assert out == ""


def test_relative_folder_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _source_run(monkeypatch)
    code, out = _run(capsys, "--mcp-config", "vscode", "--allow-dir", "Contracts")
    assert code == 2
    assert out == ""


def test_unc_and_placeholder_folders_are_usage_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _source_run(monkeypatch)
    assert _run(capsys, "--mcp-config", "vscode", "--allow-dir", "\\\\server\\share")[0] == 2
    assert _run(capsys, "--mcp-config", "vscode", "--allow-dir", "${DOCUMENTS}")[0] == 2


def test_unknown_or_missing_host_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _source_run(monkeypatch)
    assert _run(capsys, "--mcp-config", "cursor")[0] == 2
    assert _run(capsys, "--mcp-config")[0] == 2


def test_missing_folder_is_kept_with_a_warning(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    _source_run(monkeypatch)
    absent = tmp_path / "not-yet"
    with caplog.at_level(logging.WARNING):
        code, out = _run(capsys, "--mcp-config", "vscode", "--allow-dir", str(absent))
    assert code == 0
    assert "does not exist yet" in caplog.text
    assert json.loads(out)["servers"]["elanero"]["args"][-1] == str(absent)


def test_no_console_and_no_stdout_exits_1_with_nothing_printed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _source_run(monkeypatch)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(mcp_config, "_attach_parent_console", lambda: False)
    code = mcp_config.main(["--mcp-config", "vscode", "--allow-dir", str(tmp_path)])
    assert code == 1
    assert capsys.readouterr().out == ""


class _Console(io.BytesIO):
    """A stand-in for CONOUT$ that stays readable after the run closes it."""

    def close(self) -> None:
        pass


def _console_buffer(monkeypatch: pytest.MonkeyPatch) -> _Console:
    """The console is 'attached' and its writes land in the returned buffer."""
    console = _Console()
    monkeypatch.setattr(mcp_config, "_attach_parent_console", lambda: True)
    monkeypatch.setattr(mcp_config, "_open_console", lambda: console)
    return console


def test_console_attach_is_used_when_stdout_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _source_run(monkeypatch)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    console = _console_buffer(monkeypatch)
    code = mcp_config.main(["--mcp-config", "vscode", "--allow-dir", str(tmp_path)])
    assert code == 0
    assert json.loads(console.getvalue())["servers"]["elanero"]["args"][0] == "-m"


def test_notes_reach_the_console_when_stderr_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Documents notice and a missing-folder warning are written to the console, not lost
    with the missing stderr (design 5.1, 5.2)."""
    _source_run(monkeypatch)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(mcp_config, "_documents_folder", lambda: tmp_path / "Docs")
    console = _console_buffer(monkeypatch)
    code = mcp_config.main(
        ["--mcp-config", "claude-desktop", "--allow-overwrite", str(tmp_path / "gone")]
    )
    assert code == 0
    text = console.getvalue().decode("utf-8")
    assert "Documents folder" in text
    assert "does not exist yet" in text
    args = json.loads(text[text.index("{") :])["mcpServers"]["elanero"]["args"]
    assert args[-4:-2] == ["--allow-dir", str(tmp_path / "Docs")]


def test_usage_error_reaches_the_console_when_stderr_is_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _source_run(monkeypatch)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    console = _console_buffer(monkeypatch)
    code = mcp_config.main(["--mcp-config", "vscode", "--allow-dir", "Contracts"])
    assert code == 2
    assert "a folder is not an absolute local path" in console.getvalue().decode("utf-8")


def test_no_destination_for_the_notes_exits_1_with_no_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A note needs stderr or the console. With neither, the JSON is not printed either."""
    _source_run(monkeypatch)
    stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(mcp_config, "_attach_parent_console", lambda: False)
    code = mcp_config.main(["--mcp-config", "vscode", "--allow-dir", str(tmp_path / "gone")])
    assert code == 1
    stdout.flush()
    assert stdout.buffer.getvalue() == b""  # type: ignore[attr-defined]


def test_app_dispatches_the_flag_before_the_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _source_run(monkeypatch)
    code = app.run(["Elanero.exe", "--mcp-config", "vscode", "--allow-dir", str(tmp_path)])
    assert code == 0
    assert "servers" in json.loads(capsys.readouterr().out)
