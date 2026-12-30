"""The whole-list cache behind get_outline and list_attachments (design 1025 D10, rule 3).

A cursor walk reads the whole list from the engine once per document version and slices the rest
from the cache. The engine calls are counted with a spy, never timed. The rows, their order and the
cursors must match what the engine returns, and an edit or a stale cursor must behave as before.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core import engine_lock
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp import ServerConfig, handles
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import McpCore
from pdfeditor.mcp.errors import ToolError
from pdfeditor.model.outline import Destination, OutlineItem
from tests.mcp.test_read_tools import _call, _Nothing

pytestmark = pytest.mark.desktop_only

MAX_WALK_CALLS = 1_000  # a walk of these fixtures takes a handful of calls


class _Counts:
    """Whole-list reads per engine method, and whether the engine lock was held at each read."""

    def __init__(self) -> None:
        self.reads: dict[str, int] = {}
        self.held: list[bool] = []

    def note(self, name: str) -> None:
        self.reads[name] = self.reads.get(name, 0) + 1
        self.held.append(engine_lock.ENGINE_LOCK._is_owned())


class _CountingDocument:
    """Forwards to the engine document and counts the two whole-list reads."""

    def __init__(self, inner: Any, counts: _Counts) -> None:
        self._inner = inner
        self._counts = counts

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def outline(self) -> Any:
        self._counts.note("outline")
        return self._inner.outline()

    def embedded_files(self) -> Any:
        self._counts.note("embedded_files")
        return self._inner.embedded_files()


class _CountingEngine:
    def __init__(self, inner: Any, counts: _Counts) -> None:
        self._inner = inner
        self._counts = counts

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def open(self, source: Any, password: Any = None) -> Any:
        return _CountingDocument(self._inner.open(source, password), self._counts)


def _spy(monkeypatch: pytest.MonkeyPatch) -> _Counts:
    """Route every document the server opens through the counting wrapper. Install it before
    the open, so the counts start from zero."""
    counts = _Counts()
    real = get_engine(DEFAULT_ENGINE)
    monkeypatch.setattr(handles, "get_engine", lambda _name: _CountingEngine(real, counts))
    return counts


def _deep_outline(tmp_path: Path, fixture_pdf: Callable[[str], Path]) -> Path:
    """1,000 outline entries, level n titled ``Level n`` on page 1: a walk of five calls."""
    folder = tmp_path / "outline" / "allowed"
    folder.mkdir(parents=True)
    target = folder / "deep.pdf"
    shutil.copyfile(fixture_pdf("adversarial_deep_outline"), target)
    return target


# The attachments fixture holds two embedded files; the test adds these many more.
ADDED_ATTACHMENTS = 210
ATTACHMENTS = 212


def _many_attachments(tmp_path: Path, fixture_pdf: Callable[[str], Path], count: int) -> Path:
    """The attachments fixture with ``count`` more embedded files: a list call carries 200."""
    folder = tmp_path / "attachments" / "allowed"
    folder.mkdir(parents=True)
    target = folder / "many.pdf"
    shutil.copyfile(fixture_pdf("attachments"), target)
    document = get_engine(DEFAULT_ENGINE).open(target, None)
    for number in range(count):
        document.add_embedded_file(
            f"att{number:03d}", f"data {number}\n".encode(), f"att{number:03d}.txt", "x"
        )
    document.save(target)
    document.close()
    return target


# The tool, its row key and the engine method that reads the whole list.
TOOLS = {
    "get_outline": ("outline", "outline"),
    "list_attachments": ("attachments", "embedded_files"),
}


def _target(tool: str, tmp_path: Path, fixture_pdf: Callable[[str], Path]) -> Path:
    if tool == "get_outline":
        return _deep_outline(tmp_path, fixture_pdf)
    return _many_attachments(tmp_path, fixture_pdf, ADDED_ATTACHMENTS)


def _small_target(tool: str, tmp_path: Path, fixture_pdf: Callable[[str], Path]) -> Path:
    """A list small enough to edit: set_outline recurses through the 1,000-level tree (PyMuPDF
    raises RecursionError there), so the edit test uses the six-page outline."""
    if tool == "get_outline":
        folder = tmp_path / "outline" / "allowed"
        folder.mkdir(parents=True)
        target = folder / "outline.pdf"
        shutil.copyfile(fixture_pdf("outline"), target)
        return target
    return _target(tool, tmp_path, fixture_pdf)


def _open(core: McpCore, target: Path) -> str:
    return str(_call(core, "open_document", {"path": str(target)})["doc"])


def _walk(core: McpCore, tool: str, doc: str) -> tuple[list[dict[str, Any]], list[dict]]:
    """Every row of one list tool, following nextCursor, and the structured result of each call."""
    row_key = TOOLS[tool][0]
    rows: list[dict[str, Any]] = []
    calls: list[dict] = []
    args: dict[str, Any] = {"doc": doc}
    for _ in range(MAX_WALK_CALLS):
        result = _call(core, tool, args)
        calls.append(result)
        rows.extend(result[row_key])
        token = result.get("nextCursor")
        if token is None:
            return rows, calls
        args = {"doc": doc, "cursor": token}
    raise AssertionError(f"{tool}: no end to the walk after {MAX_WALK_CALLS} calls")


def _bump_version(core: McpCore, doc: str) -> None:
    """Move the document's undo version, as an edit does, without changing the document."""
    entry = core.handles.get(doc)
    entry.session.undo_stack.push(_Nothing(), entry.session.document)


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_a_walk_reads_the_whole_list_once(
    tool: str,
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target(tool, tmp_path, fixture_pdf)
    counts = _spy(monkeypatch)
    core = McpCore(ServerConfig(allowed_dirs=(target.parent,)), catalogue_module.TOOLS)
    try:
        doc = _open(core, target)
        rows, calls = _walk(core, tool, doc)
        assert len(calls) > 1  # the walk really pages
        assert counts.reads == {TOOLS[tool][1]: 1}  # one whole-list read for every page
        assert len(rows) == (1000 if tool == "get_outline" else ATTACHMENTS)

        # A second walk at the same version reads nothing from the engine.
        again, _ = _walk(core, tool, doc)
        assert again == rows
        assert counts.reads == {TOOLS[tool][1]: 1}
    finally:
        core.close()


def _rows_from_engine(tool: str, document: Any) -> list[dict[str, Any]]:
    """The rows the tool gave before the cache, built from the engine's own list."""
    if tool == "get_outline":
        flat = [pair for top in document.outline() for pair in top.walk()]
        return [
            {
                "index": index,
                "level": level,
                "page": item.dest.page_index if item.dest is not None else None,
                "title": item.title,
            }
            for index, (level, item) in enumerate(flat)
        ]
    return [
        {"size": f.size, "name": f.name, "file_name": f.filename} for f in document.embedded_files()
    ]


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_rows_order_and_cursors_are_the_same_as_the_engine_list(
    tool: str,
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target(tool, tmp_path, fixture_pdf)
    core = McpCore(ServerConfig(allowed_dirs=(target.parent,)), catalogue_module.TOOLS)
    try:
        doc = _open(core, target)
        rows, calls = _walk(core, tool, doc)
        engine_document = core.handles.get(doc).session.document
        assert rows == _rows_from_engine(tool, engine_document)
        assert [len(call[TOOLS[tool][0]]) for call in calls] == (
            [200] * 5 if tool == "get_outline" else [200, ATTACHMENTS - 200]
        )
        assert all("nextCursor" in call for call in calls[:-1])
        assert "nextCursor" not in calls[-1]
        if tool == "get_outline":
            assert [row["index"] for row in rows] == list(range(1000))
    finally:
        core.close()


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_an_edit_refreshes_the_list_and_the_new_list_is_returned(
    tool: str,
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _small_target(tool, tmp_path, fixture_pdf)
    counts = _spy(monkeypatch)
    core = McpCore(ServerConfig(allowed_dirs=(target.parent,)), catalogue_module.TOOLS)
    try:
        doc = _open(core, target)
        before, _ = _walk(core, tool, doc)
        engine_document = core.handles.get(doc).session.document
        _bump_version(core, doc)
        with engine_lock.ENGINE_LOCK:  # the edit itself, which the server would make as a command
            if tool == "get_outline":
                engine_document.set_outline([OutlineItem(title="Only", dest=Destination(0))])
            else:
                engine_document.add_embedded_file("late", b"late\n", "late.txt", "late")

        after, calls = _walk(core, tool, doc)

        assert counts.reads == {TOOLS[tool][1]: 2}  # one more read, for the new version
        if tool == "get_outline":
            assert [row["title"] for row in after] == ["Only"]
        else:
            assert len(after) == len(before) + 1
            assert after[-1]["name"] == "late"
        assert after == _rows_from_engine(tool, engine_document)
        assert calls[-1].get("nextCursor") is None
    finally:
        core.close()


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_a_cursor_from_before_an_edit_is_stale_and_one_after_it_resumes(
    tool: str,
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target(tool, tmp_path, fixture_pdf)
    _spy(monkeypatch)
    core = McpCore(ServerConfig(allowed_dirs=(target.parent,)), catalogue_module.TOOLS)
    try:
        doc = _open(core, target)
        token = _call(core, tool, {"doc": doc})["nextCursor"]
        _bump_version(core, doc)
        with pytest.raises(ToolError) as caught:
            _call(core, tool, {"doc": doc, "cursor": token})
        assert caught.value.code == "STALE_CURSOR"

        fresh = _call(core, tool, {"doc": doc})  # a first call at the new version is fine
        resumed = _call(core, tool, {"doc": doc, "cursor": fresh["nextCursor"]})
        assert resumed[TOOLS[tool][0]]
    finally:
        core.close()
