"""Every engine call a handle makes holds the process-wide engine lock (design m1.md 2.14, M1.2)."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core import engine_lock
from pdfeditor.core.jobs import CancelToken
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp import ServerConfig, handles
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore
from pdfeditor.mcp.errors import ToolError

pytestmark = pytest.mark.desktop_only


class _SpyEngine:
    """Wraps the real engine and records, for each open, whether the lock was held."""

    def __init__(self, inner: Any, seen: list[bool]) -> None:
        self._inner = inner
        self._seen = seen

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def open(self, source: Any, password: Any = None) -> Any:
        self._seen.append(engine_lock.ENGINE_LOCK._is_owned())
        return self._inner.open(source, password)


def test_open_runs_the_engine_under_the_lock_and_list_makes_no_engine_call(
    tmp_path: Path, fixture_pdf: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "a.pdf")
    seen: list[bool] = []
    real = get_engine(DEFAULT_ENGINE)
    monkeypatch.setattr(handles, "get_engine", lambda _name: _SpyEngine(real, seen))
    core = McpCore(ServerConfig(allowed_dirs=(folder,)), catalogue_module.TOOLS)

    try:
        core.call_tool(
            "open_document",
            {"path": str(folder / "a.pdf")},
            ClientInfo(),
            NO_PROGRESS,
            CancelToken(),
        )
        assert seen == [True]

        core.call_tool("list_documents", {}, ClientInfo(), NO_PROGRESS, CancelToken())
        assert seen == [True]  # listing reads the table only
    finally:
        core.close()


class _Walk:
    """Stands in for the session lock during a search: counts the windows and runs a hook each time
    the walk gives the engine lock back (depth back to 0), so a test can act between pages."""

    def __init__(self, on_release: Any) -> None:
        self.depth = 0
        self.releases = 0
        self.on_release = on_release

    def __enter__(self) -> _Walk:
        engine_lock.ENGINE_LOCK.acquire()
        self.depth += 1
        return self

    def __exit__(self, *exc: object) -> None:
        self.depth -= 1
        engine_lock.ENGINE_LOCK.release()
        if self.depth == 0:
            self.releases += 1
            self.on_release(self.releases)


class _Bump:
    """A command that changes nothing but moves the undo version, as an edit would."""

    label = "Bump"

    def do(self, doc: Any) -> None:  # pragma: no cover - only the version matters here
        pass

    def undo(self, doc: Any) -> None:  # pragma: no cover
        pass

    def redo(self, doc: Any) -> None:  # pragma: no cover
        pass

    def merge_with(self, other: Any) -> bool:
        return False

    def discard(self) -> None:
        pass

    def changes(self) -> list[Any]:
        return []


def _open_walk_core(
    tmp_path: Path, fixture_pdf: Any, on_release: Any, name: str = "many_pages"
) -> tuple[McpCore, str, Any]:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf(name), folder / "many.pdf")
    core = McpCore(ServerConfig(allowed_dirs=(folder,)), catalogue_module.TOOLS)
    outcome = core.call_tool(
        "open_document",
        {"path": str(folder / "many.pdf")},
        ClientInfo(),
        NO_PROGRESS,
        CancelToken(),
    )
    doc = str(outcome.structured["doc"])
    entry = core.handles.get(doc)
    walk = _Walk(on_release)
    entry.session.lock = walk  # the search takes ``session.lock``; the text cache does too
    return core, doc, (entry, walk)


def _search(core: McpCore, arguments: dict[str, Any]) -> dict[str, Any]:
    outcome = core.call_tool("search", arguments, ClientInfo(), NO_PROGRESS, CancelToken())
    return dict(outcome.structured)


def test_a_long_search_gives_the_engine_lock_back_between_pages(
    tmp_path: Path, fixture_pdf: Any
) -> None:
    taken: list[bool] = []

    def other_thread_takes_the_lock(_release: int) -> None:
        got: list[bool] = []

        def take() -> None:
            got.append(engine_lock.ENGINE_LOCK.acquire(timeout=2))
            if got[-1]:
                engine_lock.ENGINE_LOCK.release()

        thread = threading.Thread(target=take)
        thread.start()
        thread.join()
        taken.append(got[0])

    core, doc, _ = _open_walk_core(tmp_path, fixture_pdf, other_thread_takes_the_lock)
    try:
        # A query with no hits walks all 25 pages in one call (200 hits would stop it early).
        result = _search(core, {"doc": doc, "query": "absent-from-the-document"})
        assert result["hits"] == [] and "nextCursor" not in result
        assert all(taken)
        assert len(taken) >= 24  # one window per page: the other thread got in between them
    finally:
        core.close()


def test_a_change_in_the_middle_of_a_search_is_stale_and_returns_no_hits(
    tmp_path: Path, fixture_pdf: Any
) -> None:
    def change_after_the_second_page(release: int) -> None:
        if release == 2:
            with engine_lock.ENGINE_LOCK:
                entry.session.undo_stack.push(_Bump(), entry.session.document)

    core, doc, (entry, _) = _open_walk_core(tmp_path, fixture_pdf, change_after_the_second_page)
    try:
        with pytest.raises(ToolError) as caught:
            _search(core, {"doc": doc, "query": "needle"})
        assert caught.value.code == "STALE_CURSOR"
    finally:
        core.close()


def test_a_search_cursor_carries_the_version_the_walk_started_with(
    tmp_path: Path, fixture_pdf: Any
) -> None:
    def change_after_the_walk_stops(release: int) -> None:
        # The first call stops at the hit limit on the fourth page: this change comes after its
        # last window, so the walk itself is not stale, but the cursor it returns is.
        if release == 4:
            with engine_lock.ENGINE_LOCK:
                entry.session.undo_stack.push(_Bump(), entry.session.document)

    core, doc, (entry, _) = _open_walk_core(tmp_path, fixture_pdf, change_after_the_walk_stops)
    try:
        first = _search(core, {"doc": doc, "query": "needle"})
        assert len(first["hits"]) == 200 and "nextCursor" in first
        with pytest.raises(ToolError) as caught:
            _search(core, {"doc": doc, "query": "needle", "cursor": first["nextCursor"]})
        assert caught.value.code == "STALE_CURSOR"
    finally:
        core.close()


def _call(
    core: McpCore, name: str, arguments: dict[str, Any], token: CancelToken
) -> dict[str, Any]:
    outcome = core.call_tool(name, arguments, ClientInfo(), NO_PROGRESS, token)
    return dict(outcome.structured)


# The whole-document walks of design 1003: each takes the lock once per page (1.2).
_WALKS = [
    ("list_annotations", {}),
    ("get_text", {}),
    ("get_page_info", {}),
    ("search", {"query": "absent-from-the-document"}),
]


@pytest.mark.parametrize(("name", "extra"), _WALKS)
def test_a_long_walk_gives_the_engine_lock_back_between_pages(
    tmp_path: Path, fixture_pdf: Any, name: str, extra: dict[str, Any]
) -> None:
    taken: list[bool] = []

    def other_thread_takes_the_lock(_release: int) -> None:
        got: list[bool] = []

        def take() -> None:
            got.append(engine_lock.ENGINE_LOCK.acquire(timeout=2))
            if got[-1]:
                engine_lock.ENGINE_LOCK.release()

        thread = threading.Thread(target=take)
        thread.start()
        thread.join()
        taken.append(got[0])

    core, doc, _ = _open_walk_core(tmp_path, fixture_pdf, other_thread_takes_the_lock)
    try:
        _call(core, name, {"doc": doc, **extra}, CancelToken())
        assert len(taken) >= 2 and all(taken)  # the other thread got in between the pages
    finally:
        core.close()


def test_list_form_fields_takes_the_engine_lock_once_per_page(
    tmp_path: Path, fixture_pdf: Any
) -> None:
    # The form fixture has fields on its two pages: one lock window per page, not one for all.
    core, doc, (_, walk) = _open_walk_core(tmp_path, fixture_pdf, lambda _r: None, "form_fields")
    try:
        structured = _call(core, "list_form_fields", {"doc": doc}, CancelToken())
        assert walk.releases == 2
        assert [f["name"] for f in structured["fields"]] == ["Name1", "Agree", "Id", "Rotated"]
    finally:
        core.close()


@pytest.mark.parametrize(("name", "extra"), _WALKS)
def test_a_cancel_between_pages_is_cancelled_and_reads_no_more_pages(
    tmp_path: Path, fixture_pdf: Any, name: str, extra: dict[str, Any]
) -> None:
    token = CancelToken()

    def cancel_after_the_first_page(release: int) -> None:
        if release == 1:
            token.cancel()

    core, doc, (_, walk) = _open_walk_core(tmp_path, fixture_pdf, cancel_after_the_first_page)
    try:
        with pytest.raises(ToolError) as caught:
            _call(core, name, {"doc": doc, **extra}, token)
        assert caught.value.code == "CANCELLED"
        assert walk.releases == 1  # page 2 was never fetched, and no rows came back
    finally:
        core.close()


@pytest.mark.parametrize(("name", "extra"), _WALKS)
def test_a_version_change_between_pages_is_stale_for_every_walk(
    tmp_path: Path, fixture_pdf: Any, name: str, extra: dict[str, Any]
) -> None:
    def change_after_the_first_page(release: int) -> None:
        if release == 1:
            with engine_lock.ENGINE_LOCK:
                entry.session.undo_stack.push(_Bump(), entry.session.document)

    core, doc, (entry, _) = _open_walk_core(tmp_path, fixture_pdf, change_after_the_first_page)
    try:
        with pytest.raises(ToolError) as caught:
            _call(core, name, {"doc": doc, **extra}, CancelToken())
        assert caught.value.code == "STALE_CURSOR"
    finally:
        core.close()


@pytest.mark.parametrize(
    ("module_name", "name"),
    [
        ("list_tools", "list_annotations"),
        ("list_tools", "list_redaction_marks"),
        ("read_tools", "get_text"),
        ("read_tools", "get_page_info"),
    ],
)
def test_a_version_change_while_the_page_list_is_read_is_stale(
    tmp_path: Path, fixture_pdf: Any, monkeypatch: pytest.MonkeyPatch, module_name: str, name: str
) -> None:
    """The walk reads its undo version before the page list (design 1003 D1). An edit that lands
    while the list is read must fail the first lock window with STALE_CURSOR, not walk pages under
    a version read after that edit."""
    from pdfeditor.mcp import list_tools, read_tools

    module = {"list_tools": list_tools, "read_tools": read_tools}[module_name]
    core, doc, (entry, _) = _open_walk_core(tmp_path, fixture_pdf, lambda _release: None)
    real_pages = module._pages

    def pages_after_an_edit(ctx: Any, handle: Any) -> list[int]:
        with engine_lock.ENGINE_LOCK:
            entry.session.undo_stack.push(_Bump(), entry.session.document)
        return real_pages(ctx, handle)

    monkeypatch.setattr(module, "_pages", pages_after_an_edit)
    try:
        with pytest.raises(ToolError) as caught:
            _call(core, name, {"doc": doc}, CancelToken())
        assert caught.value.code == "STALE_CURSOR"
    finally:
        core.close()
