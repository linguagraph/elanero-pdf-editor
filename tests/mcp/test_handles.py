"""Handles: reuse, LRU, expiry, unsaved documents and the open-time refusals (design m1.md 2.7)."""

from __future__ import annotations

import logging
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core import engine_lock
from pdfeditor.core.jobs import CancelToken
from pdfeditor.mcp import ServerConfig, handles
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.mcp.tools import action_tools

pytestmark = pytest.mark.desktop_only


@pytest.fixture
def make_core(tmp_path: Path) -> Iterator[Callable[..., McpCore]]:
    """A core over ``tmp_path/allowed``. Every core is closed at the end of its test."""
    cores: list[McpCore] = []
    (tmp_path / "allowed").mkdir(exist_ok=True)

    def build(**overrides: Any) -> McpCore:
        config = ServerConfig(allowed_dirs=(tmp_path / "allowed",), **overrides)
        core = McpCore(config, catalogue_module.TOOLS)
        cores.append(core)
        return core

    yield build
    for core in cores:
        core.close()


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "allowed"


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


def _call(core: McpCore, name: str, **arguments: Any) -> dict[str, Any]:
    outcome = core.call_tool(name, arguments, ClientInfo(), NO_PROGRESS, CancelToken())
    return dict(outcome.structured)


def _open(core: McpCore, path: Path) -> str:
    return str(_call(core, "open_document", path=str(path))["doc"])


def _refused(core: McpCore, name: str, code: str, reason: str | None = None, **args: Any) -> None:
    with pytest.raises(ToolError) as info:
        _call(core, name, **args)
    assert info.value.code == code
    assert info.value.reason == reason


def test_open_returns_a_handle_and_the_page_count(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    (path,) = copies(1)

    result = _call(make_core(), "open_document", path=str(path))

    assert result["doc"].startswith("doc_") and len(result["doc"]) > 20
    assert result["file_name"] == "doc0.pdf"
    assert result["pages"] >= 1
    assert result["encrypted"] is False


def test_opening_the_same_file_twice_keeps_one_handle(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    (path,) = copies(1)

    assert _open(core, path) == _open(core, path)
    assert len(core.handles.entries()) == 1


def test_different_files_get_different_handles(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    first, second = copies(2)

    assert _open(core, first) != _open(core, second)


def test_list_reports_each_document_and_whether_it_is_unsaved(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    first, second = copies(2)
    handle = _open(core, first)
    _open(core, second)

    core.handles.get(handle).saved_version = -1  # an edit the saves (M1.5) will clear
    documents = _call(core, "list_documents")["documents"]

    assert sorted((d["file_name"], d["dirty"]) for d in documents) == [
        ("doc0.pdf", True),
        ("doc1.pdf", False),
    ]


def test_close_refuses_unsaved_changes_until_discard(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    (path,) = copies(1)
    handle = _open(core, path)
    core.handles.get(handle).saved_version = -1

    _refused(core, "close_document", "UNSAVED_CHANGES", doc=handle)
    assert _call(core, "close_document", doc=handle, discard=True) == {"closed": True}


def test_a_closed_handle_is_unknown_with_the_reason_closed(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core()
    (path,) = copies(1)
    handle = _open(core, path)
    _call(core, "close_document", doc=handle)

    _refused(core, "close_document", "UNKNOWN_HANDLE", "closed", doc=handle)


def test_an_unknown_handle_is_reported_as_unknown(make_core: Callable[..., McpCore]) -> None:
    core = make_core()

    _refused(core, "close_document", "UNKNOWN_HANDLE", "unknown", doc="doc_nothing_here")


def test_the_least_recently_used_clean_document_is_evicted_first(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core(max_docs=2)
    first, second, third = copies(3)
    handle_first = _open(core, first)
    handle_second = _open(core, second)
    core.handles.get(handle_first)  # touch: the first is now the most recently used

    _open(core, third)

    _refused(core, "close_document", "UNKNOWN_HANDLE", "expired", doc=handle_second)
    assert len(core.handles.entries()) == 2


def test_unsaved_documents_are_never_evicted(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    core = make_core(max_docs=2)
    first, second, third = copies(3)
    for path in (first, second):
        core.handles.get(_open(core, path)).saved_version = -1

    _refused(core, "open_document", "TOO_MANY_DOCUMENTS", path=str(third))
    assert len(core.handles.entries()) == 2


def test_idle_clean_documents_expire_and_unsaved_ones_do_not(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    now = [0.0]
    core = make_core(idle_seconds=60, clock=lambda: now[0])
    clean, unsaved = copies(2)
    clean_handle = _open(core, clean)
    unsaved_handle = _open(core, unsaved)
    core.handles.get(unsaved_handle).saved_version = -1

    now[0] = 61.0
    _call(core, "list_documents")  # every call sweeps first

    _refused(core, "close_document", "UNKNOWN_HANDLE", "expired", doc=clean_handle)
    assert core.handles.get(unsaved_handle).unsaved


def test_the_total_size_cap_evicts_by_bytes(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    first, second = copies(2)
    size = first.stat().st_size
    core = make_core(max_total_bytes=int(size * 1.5))
    handle_first = _open(core, first)

    _open(core, second)

    _refused(core, "close_document", "UNKNOWN_HANDLE", "expired", doc=handle_first)


@pytest.mark.parametrize("name", ["encrypted.pdf", "encrypted_owner_only.pdf"])
def test_encrypted_files_are_refused_even_with_owner_only_encryption(
    make_core: Callable[..., McpCore],
    folder: Path,
    fixture_pdf: Callable[[str], Path],
    name: str,
) -> None:
    shutil.copyfile(fixture_pdf(name.removesuffix(".pdf")), folder / name)

    _refused(make_core(), "open_document", "ENCRYPTED_NOT_SUPPORTED", path=str(folder / name))


def test_a_file_over_the_size_cap_is_refused_before_the_engine_sees_it(
    make_core: Callable[..., McpCore],
    copies: Callable[[int], list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (path,) = copies(1)
    monkeypatch.setattr(handles, "MAX_FILE_BYTES", 10)

    _refused(make_core(), "open_document", "FILE_TOO_LARGE", path=str(path))


def test_a_document_over_the_page_cap_is_refused_and_closed(
    make_core: Callable[..., McpCore],
    copies: Callable[[int], list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (path,) = copies(1)
    monkeypatch.setattr(handles, "MAX_PAGES", 1)
    core = make_core()

    _refused(core, "open_document", "TOO_MANY_PAGES", path=str(path))
    assert core.handles.entries() == []


@pytest.mark.skipif(sys.platform != "win32", reason="the swap uses a Windows junction")
def test_a_junction_that_appears_after_the_check_is_refused_and_closed(
    tmp_path: Path,
    folder: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A swap between the path check and the engine open (design m1.md 2.8, post-open recheck)."""
    import _winapi

    folder.mkdir(exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    sub = folder / "sub"
    sub.mkdir()
    source = fixture_pdf("text_multipage")
    shutil.copyfile(source, sub / "a.pdf")
    shutil.copyfile(source, outside / "a.pdf")
    real_engine = handles.get_engine(handles.DEFAULT_ENGINE)
    documents: list[SpyDocument] = []

    class SpyDocument:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.closed = False

        def close(self) -> None:
            self.closed = True
            self._inner.close()

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    class SwapEngine:
        def open(self, path: Path, password: object) -> SpyDocument:
            # The race: after the check, the folder is replaced by a junction to outside.
            os.rename(sub, folder / "sub_moved")
            _winapi.CreateJunction(str(outside), str(sub))
            document = SpyDocument(real_engine.open(path, password))
            documents.append(document)
            return document

    swap = SwapEngine()
    monkeypatch.setattr(handles, "get_engine", lambda _name=None: swap)
    table = handles.HandleTable(ServerConfig(allowed_dirs=(folder,)), FilePolicy([folder], []))
    try:
        with pytest.raises(ToolError) as info:
            table.open(str(sub / "a.pdf"))
        assert info.value.code == "PATH_NOT_ALLOWED"
        assert info.value.reason == "link"
        assert table.entries() == []  # no handle left behind
        assert documents
        assert documents[0].closed
    finally:
        if os.path.isjunction(sub):
            os.rmdir(sub)  # removes the junction only, not what it points to


def test_a_failed_open_evicts_nothing(
    make_core: Callable[..., McpCore],
    folder: Path,
    copies: Callable[[int], list[Path]],
    fixture_pdf: Callable[[str], Path],
) -> None:
    """The victims are dropped only after the open passes (design 908-pr903, 2.3)."""
    core = make_core(max_docs=1)
    (clean,) = copies(1)
    handle = _open(core, clean)
    shutil.copyfile(fixture_pdf("encrypted"), folder / "encrypted.pdf")

    _refused(core, "open_document", "ENCRYPTED_NOT_SUPPORTED", path=str(folder / "encrypted.pdf"))

    assert core.handles.get(handle)  # still open: nothing was evicted
    assert [d["doc"] for d in _call(core, "list_documents")["documents"]] == [handle]


def test_a_page_cap_refusal_after_eviction_keeps_the_open_document(
    make_core: Callable[..., McpCore],
    copies: Callable[[int], list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = copies(2)
    core = make_core(max_docs=1)
    handle = _open(core, first)
    monkeypatch.setattr(handles, "MAX_PAGES", 1)

    _refused(core, "open_document", "TOO_MANY_PAGES", path=str(second))

    assert _call(core, "list_documents")["documents"][0]["doc"] == handle


def test_close_all_closes_every_document_past_a_failing_close(
    make_core: Callable[..., McpCore],
    copies: Callable[[int], list[Path]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    core = make_core()
    for path in copies(3):
        _open(core, path)
    first, second, third = core.handles.entries()
    leaked = RuntimeError("C:/secret/a.pdf")  # its text must not reach the log

    def failing_close() -> None:
        raise leaked

    monkeypatch.setattr(first.session, "close", failing_close)
    closed = []
    for entry in (second, third):
        real_close = entry.session.close
        monkeypatch.setattr(entry.session, "close", lambda real=real_close: closed.append(real()))
    caplog.set_level(logging.WARNING, logger="pdfeditor.mcp.handles")

    core.handles.close_all()

    assert core.handles.entries() == []
    assert len(closed) == 2  # the two after the failing one were still closed
    (record,) = (r for r in caplog.records if r.levelno == logging.WARNING)
    assert first.handle in record.getMessage()
    assert "RuntimeError" in record.getMessage()
    assert "C:/secret" not in caplog.text


def test_mcp_core_close_still_collects_after_a_failing_close(
    make_core: Callable[..., McpCore],
    copies: Callable[[int], list[Path]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core = make_core()
    _open(core, copies(1)[0])
    (entry,) = core.handles.entries()

    def failing_close() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(entry.session, "close", failing_close)
    collected: list[bool] = []
    monkeypatch.setattr(engine_lock, "collect", lambda: collected.append(True))

    core.close()

    assert collected == [True]


def test_a_page_edit_shows_in_the_list_and_in_a_reopen(
    folder: Path, copies: Callable[[int], list[Path]]
) -> None:
    folder.mkdir(exist_ok=True)
    core = McpCore(
        ServerConfig(allowed_dirs=(folder,)),
        (*catalogue_module.TOOLS, *action_tools()),
    )
    try:
        (path,) = copies(1)
        handle = _open(core, path)
        pages_before = _call(core, "list_documents")["documents"][0]["pages"]

        _call(core, "pages_duplicate", doc=handle, pages=[0])

        assert _call(core, "list_documents")["documents"][0]["pages"] == pages_before + 1
        assert _call(core, "open_document", path=str(path))["pages"] == pages_before + 1
    finally:
        core.close()


def test_a_handle_text_cache_uses_the_mcp_character_budget(
    make_core: Callable[..., McpCore], copies: Callable[[int], list[Path]]
) -> None:
    (path,) = copies(1)
    core = make_core()
    handle = _open(core, path)
    assert core.handles.get(handle).text_cache.max_chars == handles.MCP_TEXT_CACHE_CHARS
