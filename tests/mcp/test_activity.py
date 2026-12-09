"""The activity log writer: one line per call, no argument values, retention, the size cap and a
writer that never fails a call (design m4.md 3.1 and 3.2, M4.2a, D70, D71)."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core.jobs import CancelToken
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.activity import (
    MAX_AGE_SECONDS,
    MAX_FILE_BYTES,
    ActivityLog,
    clean_client,
    prune,
)
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore
from pdfeditor.mcp.errors import ProtocolFault, ToolError

pytestmark = pytest.mark.desktop_only

NOW = 1_800_000_000.0  # 2027-01-15, a fixed clock for the log and its retention
DAY = 24 * 3600
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
_CLIENT = re.compile(r"[A-Za-z0-9 ._-]{1,64}")


@pytest.fixture
def logs(tmp_path: Path) -> Path:
    return tmp_path / "logs"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    return allowed


@pytest.fixture
def copies(folder: Path, fixture_pdf: Callable[[str], Path]) -> Callable[[int], list[Path]]:
    """``copies(n)``: n separate copies of a small fixture, inside the allowed folder."""
    source = fixture_pdf("text_multipage")

    def make(count: int) -> list[Path]:
        paths = []
        for index in range(count):
            target = folder / f"doc{index}.pdf"
            shutil.copyfile(source, target)
            paths.append(target)
        return paths

    return make


@pytest.fixture
def make_core(folder: Path, logs: Path) -> Iterator[Callable[..., McpCore]]:
    """A core whose calls are logged to ``logs``. Every core is closed at the end of its test."""
    cores: list[McpCore] = []

    def build(**overrides: Any) -> McpCore:
        activity = ActivityLog.start(logs, clock=lambda: NOW)
        config = ServerConfig(allowed_dirs=(folder,), activity=activity, **overrides)
        core = McpCore(config, catalogue_module.TOOLS)
        cores.append(core)
        return core

    yield build
    for core in cores:
        core.close()


def _run(core: McpCore, name: str, arguments: dict[str, Any], client: ClientInfo | None = None):
    future = core.submit(name, arguments, client or ClientInfo(), NO_PROGRESS, CancelToken())
    return future.result().structured


def _entries(logs: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for path in sorted(logs.glob("*.jsonl")):
        for raw in path.read_text(encoding="utf-8").splitlines():
            entries.append(json.loads(raw))
    return entries


def _text(logs: Path) -> str:
    return "".join(path.read_text(encoding="utf-8") for path in logs.glob("*.jsonl"))


def _file(path: Path, size: int, age_days: float) -> None:
    path.write_bytes(b"x" * size)
    os.utime(path, (NOW - age_days * DAY, NOW - age_days * DAY))


def test_one_line_per_call_with_the_record_fields(
    make_core: Callable[..., McpCore], logs: Path, copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    path = copies(1)[0]
    doc = _run(core, "open_document", {"path": str(path)})["doc"]
    _run(core, "close_document", {"doc": doc})
    core.close()

    first, second = _entries(logs)
    assert set(first) == {"t", "tool", "file", "result", "ms", "live", "client"}
    assert _TIME.fullmatch(first["t"])
    assert first == {
        "t": first["t"],
        "tool": "open_document",
        "file": path.name,  # the last segment only, from the handle the call opened
        "result": "ok",
        "ms": first["ms"],
        "live": False,
        "client": None,
    }
    assert isinstance(first["ms"], int) and first["ms"] >= 0
    assert (second["tool"], second["file"], second["result"]) == (
        "close_document",
        path.name,
        "ok",
    )


def test_no_argument_value_is_written(
    make_core: Callable[..., McpCore], logs: Path, copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    path = copies(1)[0]
    secret = "Zq7Secret_Phrase_4417"
    doc = _run(core, "open_document", {"path": str(path)})["doc"]
    _run(core, "search", {"doc": doc, "query": secret})
    core.close()

    text = _text(logs)
    assert secret not in text
    assert str(path) not in text
    assert str(path.parent) not in text


def test_an_unknown_tool_is_logged_as_unknown(
    make_core: Callable[..., McpCore], logs: Path
) -> None:
    core = make_core()
    with pytest.raises(ProtocolFault):
        _run(core, "no_such_tool_XYZ", {})
    core.close()

    (entry,) = _entries(logs)
    assert (entry["tool"], entry["result"], entry["file"]) == ("unknown", "protocol:-32602", None)
    assert "no_such_tool_XYZ" not in _text(logs)


def test_a_tool_error_is_logged_with_its_code(
    make_core: Callable[..., McpCore],
    logs: Path,
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
) -> None:
    core = make_core()
    outside = tmp_path / "elsewhere" / "outside.pdf"
    outside.parent.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), outside)
    with pytest.raises(ToolError) as info:
        _run(core, "open_document", {"path": str(outside)})
    assert info.value.code == "PATH_NOT_ALLOWED"
    core.close()

    (entry,) = _entries(logs)
    assert (entry["tool"], entry["result"], entry["file"]) == (
        "open_document",
        "PATH_NOT_ALLOWED",
        None,
    )
    assert str(outside) not in _text(logs)


def test_the_client_name_is_cleaned_before_it_is_written(
    make_core: Callable[..., McpCore], logs: Path, copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    path = copies(1)[0]
    host = ClientInfo(client_name="Claude Desktop/ü?" + "x" * 100)
    _run(core, "open_document", {"path": str(path)}, host)
    core.close()

    (entry,) = _entries(logs)
    assert entry["client"] == clean_client(host.client_name)
    assert _CLIENT.fullmatch(entry["client"])
    assert entry["client"].startswith("Claude Desktop___")


def test_clean_client_keeps_only_the_allowed_characters() -> None:
    assert clean_client("Claude Desktop/ü?") == "Claude Desktop___"
    assert clean_client("a" * 100) == "a" * 64
    assert clean_client("") is None
    assert clean_client(None) is None


def test_a_file_stops_at_one_megabyte_with_one_truncation_line(logs: Path) -> None:
    log = ActivityLog.start(logs, clock=lambda: NOW)
    for _ in range(2000):  # about 2 MB of lines
        log.record(tool="t" * 1000, file=None, result="ok", ms=1, client=None)
    log.record(tool="after", file=None, result="ok", ms=1, client=None)
    log.close()

    (path,) = list(logs.glob("*.jsonl"))
    assert path.stat().st_size <= MAX_FILE_BYTES
    lines = [json.loads(raw) for raw in path.read_text(encoding="utf-8").splitlines()]
    assert lines[-1]["result"] == "log_truncated"
    assert sum(1 for line in lines if line.get("result") == "log_truncated") == 1
    assert "after" not in path.read_text(encoding="utf-8")


def test_retention_deletes_old_files_then_the_oldest_until_under_five_megabytes(
    logs: Path,
) -> None:
    logs.mkdir(parents=True)
    _file(logs / "20260101T000000-1.jsonl", 10, age_days=40)  # too old: deleted
    _file(logs / "20270110T000001-1.jsonl", 2 << 20, age_days=3)  # oldest left: deleted
    _file(logs / "20270110T000002-2.jsonl", 2 << 20, age_days=2)
    _file(logs / "20270110T000003-3.jsonl", 2 << 20, age_days=1)
    _file(logs / "notes.jsonl", 3 << 20, age_days=400)  # not a log name: untouched
    _file(logs / "readme.txt", 10, age_days=400)  # not a log name: untouched

    ActivityLog.start(logs, clock=lambda: NOW)  # retention runs at start

    names = sorted(path.name for path in logs.iterdir())
    assert names == [
        "20270110T000002-2.jsonl",
        "20270110T000003-3.jsonl",
        "notes.jsonl",
        "readme.txt",
    ]


def test_prune_keeps_files_younger_than_thirty_days(logs: Path) -> None:
    logs.mkdir(parents=True)
    _file(logs / "20270101T000000-1.jsonl", 10, age_days=29)
    _file(logs / "20260101T000000-2.jsonl", 10, age_days=31)
    prune(logs, NOW)
    assert [path.name for path in logs.iterdir()] == ["20270101T000000-1.jsonl"]
    assert MAX_AGE_SECONDS == 30 * DAY


def test_each_process_writes_its_own_file(logs: Path) -> None:
    logs.mkdir(parents=True)
    first = ActivityLog(logs, pid=101, started=NOW)
    second = ActivityLog(logs, pid=202, started=NOW)
    first.record(tool="a", file=None, result="ok", ms=1, client=None)
    second.record(tool="b", file=None, result="ok", ms=1, client=None)
    first.close()
    second.close()
    assert sorted(path.name for path in logs.glob("*.jsonl")) == [
        "20270115T080000-101.jsonl",
        "20270115T080000-202.jsonl",
    ]


def test_a_failed_write_never_fails_a_call(
    make_core: Callable[..., McpCore],
    logs: Path,
    copies: Callable[[int], list[Path]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(self: ActivityLog, line: str) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr(ActivityLog, "_append", broken)
    core = make_core()
    first, second = copies(2)
    with caplog.at_level(logging.WARNING):
        _run(core, "open_document", {"path": str(first)})
        _run(core, "open_document", {"path": str(second)})
    core.close()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "disk gone" not in caplog.text


def test_a_folder_that_cannot_be_made_turns_the_log_off(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        log = ActivityLog.start(blocker / "activity", clock=lambda: NOW)
    log.record(tool="a", file=None, result="ok", ms=1, client=None)  # no error
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    assert not (blocker / "activity").exists()


def test_no_log_is_written_without_one(
    folder: Path, tmp_path: Path, copies: Callable[[int], list[Path]]
) -> None:
    core = McpCore(ServerConfig(allowed_dirs=(folder,)), catalogue_module.TOOLS)
    _run(core, "open_document", {"path": str(copies(1)[0])})
    core.close()
    assert list(tmp_path.rglob("*.jsonl")) == []
