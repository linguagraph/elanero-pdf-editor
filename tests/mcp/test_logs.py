"""Paths stay out of the server's log (design m1.md 2.15, D12, M1.2)."""

from __future__ import annotations

import logging
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core.jobs import CancelToken
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore
from pdfeditor.mcp.logs import AllowedPathFilter, install_logging
from pdfeditor.mcp.paths import FilePolicy

pytestmark = pytest.mark.desktop_only


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """install_logging adds filters to the root handlers and lowers a logger; undo both."""
    root = logging.getLogger()
    handlers = list(root.handlers)
    session_logger = logging.getLogger("pdfeditor.core.session")
    level = session_logger.level
    before = {handler: list(handler.filters) for handler in handlers}
    yield
    for handler in handlers:
        handler.filters[:] = before[handler]
    session_logger.setLevel(level)


def _record(message: str, *args: Any, exc_info: Any = None) -> logging.LogRecord:
    return logging.LogRecord(
        "pdfeditor.test", logging.WARNING, __file__, 1, message, args, exc_info
    )


def test_the_filter_replaces_an_allowed_folder_in_message_and_arguments(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path_filter = AllowedPathFilter(FilePolicy([folder], []))
    record = _record("opened %s (%s)", str(folder / "a.pdf"), 3)

    assert path_filter.filter(record)
    assert "opened <allowed-0>" in record.getMessage()
    assert str(folder) not in record.getMessage()


def test_the_filter_scrubs_the_text_of_an_exception(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path_filter = AllowedPathFilter(FilePolicy([folder], []))
    try:
        raise OSError(f"cannot read {folder / 'a.pdf'}")
    except OSError:
        record = _record("failed", exc_info=sys.exc_info())

    path_filter.filter(record)

    assert str(folder) not in record.getMessage()
    assert record.exc_info is None


def test_a_record_that_names_no_folder_passes_unchanged(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    record = _record("tool %s: ok", "open_document")

    assert AllowedPathFilter(FilePolicy([folder], [])).filter(record)
    assert record.getMessage() == "tool open_document: ok"


def test_open_and_close_leave_no_path_in_the_log(
    tmp_path: Path,
    fixture_pdf: Any,
    caplog: pytest.LogCaptureFixture,
    restore_logging: None,
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "a.pdf")
    config = ServerConfig(allowed_dirs=(folder,))
    core = McpCore(config, catalogue_module.TOOLS)
    install_logging(core.policy)
    caplog.set_level(logging.DEBUG)
    # A warning the engine could raise for a damaged file, naming the path as it does.
    logging.getLogger("pdfeditor.engine.mupdf.document").warning("repaired %s", folder / "a.pdf")

    try:
        opened = core.call_tool(
            "open_document",
            {"path": str(folder / "a.pdf")},
            ClientInfo(),
            NO_PROGRESS,
            CancelToken(),
        )
        core.call_tool(
            "close_document",
            {"doc": opened.structured["doc"]},
            ClientInfo(),
            NO_PROGRESS,
            CancelToken(),
        )
    finally:
        core.close()

    messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert messages  # the tool lines are logged
    assert all(str(folder) not in message for message in messages)
    assert any("<allowed-0>" in message for message in messages)


def test_the_session_logger_no_longer_logs_at_info(restore_logging: None) -> None:
    install_logging(FilePolicy([], []))

    assert not logging.getLogger("pdfeditor.core.session").isEnabledFor(logging.INFO)


def _folder_forms(folder: Path) -> tuple[str, ...]:
    """The allowed folder as it can appear in a record: plain, repr-doubled, forward slashes."""
    text = str(folder)
    return (text, text.replace("\\", "\\\\"), text.replace("\\", "/"))


def _leaks(text: str, folder: Path) -> bool:
    return any(form in text for form in _folder_forms(folder))


def test_a_real_oserror_with_exc_info_is_scrubbed(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path_filter = AllowedPathFilter(FilePolicy([folder], []))
    try:
        os.stat(folder / "nope.pdf")  # FileNotFoundError names the path, repr-doubled on Windows
    except OSError:
        record = _record("failed", exc_info=sys.exc_info())

    path_filter.filter(record)

    assert not _leaks(record.getMessage(), folder)
    assert record.exc_info is None


def test_an_oserror_passed_as_an_argument_is_scrubbed(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path_filter = AllowedPathFilter(FilePolicy([folder], []))
    try:
        os.stat(folder / "nope.pdf")
    except OSError as exc:
        record = _record("failed: %s", exc)

    path_filter.filter(record)

    assert not _leaks(record.getMessage(), folder)


def test_a_repr_of_a_path_is_scrubbed(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path_filter = AllowedPathFilter(FilePolicy([folder], []))
    record = _record("bad %r", str(folder / "a.pdf"))

    path_filter.filter(record)

    assert not _leaks(record.getMessage(), folder)
    assert "<allowed-0>" in record.getMessage()


def test_with_no_root_handler_a_filtered_stderr_handler_is_added(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    restore_logging: None,
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    root = logging.getLogger()
    # pytest's own handlers are on the root during the test body, so take them off here.
    saved = list(root.handlers)
    for handler in saved:
        root.removeHandler(handler)
    try:
        path_filter = install_logging(FilePolicy([folder], []))
        (installed,) = root.handlers
        logging.getLogger("pdfeditor.engine.mupdf.document").warning(
            "repaired %s", folder / "a.pdf"
        )
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved:
            root.addHandler(handler)

    captured = capsys.readouterr()
    assert isinstance(installed, logging.StreamHandler) and installed.stream is sys.stderr
    assert path_filter in installed.filters
    assert "WARNING pdfeditor.engine.mupdf.document: repaired <allowed-0>" in captured.err
    assert str(folder) not in captured.err
    assert captured.out == ""  # stdout carries JSON-RPC under the stdio transport


def test_with_a_root_handler_present_no_handler_is_added(restore_logging: None) -> None:
    root = logging.getLogger()
    before = list(root.handlers)
    assert before  # pytest's capture handler

    install_logging(FilePolicy([], []))

    assert root.handlers == before
