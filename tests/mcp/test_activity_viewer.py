"""The activity log reader behind the viewer (M4.2b, design m4.md 3.3): empty log, rows newest
first across files, no document text ever returned, retention, and malformed lines skipped."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pdfeditor import mcp_settings
from pdfeditor.mcp.activity import ActivityLog

# The MCP package imports the SDK, which Pyodide cannot load, so this is desktop-only.
pytestmark = pytest.mark.desktop_only

NOW = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{moment.microsecond // 1000:03d}Z"


def _line(moment: datetime, tool: str, file: str | None = "report.pdf", **extra: object) -> str:
    entry: dict[str, object] = {
        "t": _stamp(moment),
        "tool": tool,
        "file": file,
        "result": "ok",
        "ms": 5,
        "live": False,
        "client": "claude-desktop",
    }
    entry.update(extra)
    return json.dumps(entry) + "\n"


def test_an_empty_or_missing_folder_gives_no_records(tmp_path: Path) -> None:
    assert mcp_settings.read_activity(tmp_path / "missing", now=NOW) == []
    tmp_path.mkdir(exist_ok=True)
    assert mcp_settings.read_activity(tmp_path, now=NOW) == []


def test_calls_written_by_two_processes_are_listed_newest_first(tmp_path: Path) -> None:
    # Two server processes, each with its own file, as the writer makes them (D70).
    earlier = NOW - timedelta(hours=2)
    later = NOW - timedelta(hours=1)
    first = ActivityLog(
        tmp_path, pid=10, started=earlier.timestamp(), clock=lambda: earlier.timestamp()
    )
    second = ActivityLog(
        tmp_path, pid=20, started=later.timestamp(), clock=lambda: later.timestamp()
    )
    first.record(tool="pages_rotate", file="a.pdf", result="ok", ms=1, client="one", live=False)
    second.record(tool="search", file="b.pdf", result="DECLINED", ms=2, client="two")
    first.close()
    second.close()
    records = mcp_settings.read_activity(tmp_path, now=NOW)
    assert [record.tool for record in records] == ["search", "pages_rotate"]
    assert [record.file for record in records] == ["b.pdf", "a.pdf"]
    assert [record.result for record in records] == ["DECLINED", "ok"]
    assert [record.client for record in records] == ["two", "one"]


def test_rows_are_ordered_by_time_across_hand_written_files(tmp_path: Path) -> None:
    # Explicit times make the order exact, whatever order the files are read in.
    (tmp_path / "20260101T000000-1.jsonl").write_text(
        _line(NOW - timedelta(minutes=5), "old_file_tool"), encoding="utf-8"
    )
    (tmp_path / "20261212T110000-2.jsonl").write_text(
        _line(NOW - timedelta(minutes=30), "middle", file="m.pdf")
        + _line(NOW - timedelta(minutes=1), "newest", file="n.pdf"),
        encoding="utf-8",
    )
    records = mcp_settings.read_activity(tmp_path, now=NOW)
    assert [record.tool for record in records] == ["newest", "old_file_tool", "middle"]
    newest = records[0]
    assert newest.file == "n.pdf"
    assert newest.result == "ok"
    assert newest.client == "claude-desktop"
    assert newest.time == NOW - timedelta(minutes=1)


def test_a_record_with_document_text_is_never_shown(tmp_path: Path) -> None:
    secret = "CONFIDENTIAL PARAGRAPH 4711"
    (tmp_path / "20261212T100000-3.jsonl").write_text(
        _line(
            NOW - timedelta(minutes=2),
            "search",
            file="contract.pdf",
            text=secret,
            args={"query": secret},
            path="C:/private/" + secret,
        ),
        encoding="utf-8",
    )
    records = mcp_settings.read_activity(tmp_path, now=NOW)
    assert len(records) == 1
    assert records[0].tool == "search"
    assert records[0].file == "contract.pdf"
    # Only the fields the viewer shows exist on the record, so the text cannot reach the table.
    assert set(vars(records[0])) == {"time", "tool", "file", "result", "client"}
    assert secret not in repr(records)


def test_retention_leaves_out_records_older_than_thirty_days(tmp_path: Path) -> None:
    (tmp_path / "20261101T000000-4.jsonl").write_text(
        _line(NOW - timedelta(days=31), "too_old") + _line(NOW - timedelta(days=29), "kept"),
        encoding="utf-8",
    )
    records = mcp_settings.read_activity(tmp_path, now=NOW)
    assert [record.tool for record in records] == ["kept"]


def test_malformed_lines_and_foreign_files_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "20261212T090000-5.jsonl").write_text(
        "not json at all\n"
        + '["a", "list"]\n'
        + json.dumps({"t": "not a time", "tool": "x", "result": "ok"})
        + "\n"
        + _line(NOW - timedelta(minutes=3), "good")
        + json.dumps({"t": _stamp(NOW), "result": "log_truncated"})
        + "\n"
        + '{"t": "2026-12-12T09:0',  # a crash left a partial last line
        encoding="utf-8",
    )
    (tmp_path / "notes.txt").write_text(_line(NOW, "foreign"), encoding="utf-8")
    records = mcp_settings.read_activity(tmp_path, now=NOW)
    assert [record.tool for record in records] == ["good"]


def test_at_most_the_newest_thousand_records_are_returned(tmp_path: Path) -> None:
    lines = "".join(_line(NOW - timedelta(seconds=count), f"tool_{count}") for count in range(1005))
    (tmp_path / "20261212T000000-6.jsonl").write_text(lines, encoding="utf-8")
    records = mcp_settings.read_activity(tmp_path, now=NOW)
    assert len(records) == mcp_settings.ACTIVITY_LIMIT == 1000
    assert records[0].tool == "tool_0"
    assert records[-1].tool == "tool_999"


def test_clear_deletes_only_the_log_files(tmp_path: Path) -> None:
    log_file = tmp_path / "20261212T100000-7.jsonl"
    log_file.write_text(_line(NOW, "search"), encoding="utf-8")
    other = tmp_path / "keep.jsonl"
    other.write_text("not ours", encoding="utf-8")
    assert mcp_settings.clear_activity(tmp_path) == 0
    assert not log_file.exists()
    assert other.exists()
