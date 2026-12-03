"""Every engine call a handle makes holds the process-wide engine lock (design m1.md 2.14, M1.2)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core import engine_lock
from pdfeditor.core.jobs import CancelToken
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp import ServerConfig, handles
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore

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
