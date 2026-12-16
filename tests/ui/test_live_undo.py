"""Undo in the window for a live edit (design m4.md 4.4 step 4 and 8; M4.3d2): an agent's edit
arrives over the pipe, lands on the window's undo stack, and Ctrl+Z in the window undoes it. The
session's listeners run on the GUI thread, not on the agent's worker (D78)."""

from __future__ import annotations

import shutil
import sys
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt

from pdfeditor import mcp_settings
from pdfeditor.app import live_factory
from pdfeditor.mcp.live.pipe import PIPE_PREFIX, PipeClosed, PipeConnection, connect_pipe
from pdfeditor.ui.main_window import MainWindow

pytestmark = [
    pytest.mark.gui,
    pytest.mark.desktop_only,
    pytest.mark.skipif(sys.platform != "win32", reason="named pipes are Windows only"),
]


def recv(conn: PipeConnection) -> dict[str, Any]:
    """One frame from the window, or a failure after 10 s: a regression must not hang CI."""
    deadline = threading.Event()
    timer = threading.Timer(10, deadline.set)
    timer.start()
    try:
        return conn.recv(stop=deadline.is_set)
    except PipeClosed as exc:
        raise AssertionError("no frame from the window within 10 s") from exc
    finally:
        timer.cancel()


@pytest.fixture
def window(
    qtbot, tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[MainWindow, str]]:
    folder = tmp_path / "allowed"
    folder.mkdir()
    settings = tmp_path / "settings.json"
    mcp_settings.save(
        mcp_settings.McpSettings(enabled=True, folders=(mcp_settings.Folder(path=str(folder)),)),
        settings,
    )
    monkeypatch.setattr(mcp_settings, "settings_path", lambda: settings)
    name = f"{PIPE_PREFIX}undo-{uuid.uuid4().hex}"
    win = MainWindow(live_factory=live_factory(pipe_name=name))
    win.resize(1280, 720)
    win.show()
    qtbot.waitExposed(win)
    doc = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), doc)
    win.open_path(doc)
    yield win, name
    # Closed here, not by qtbot: a rotated document is unsaved, and the close prompt must not
    # open in the teardown. Stop first, then the tabs without asking, then the window.
    win.live.stop()
    while win.tabs.count():
        win.close_tab(0, ask=False)
    win.close()


def test_a_live_edit_is_undone_by_ctrl_z_in_the_window(
    qtbot, window: tuple[MainWindow, str]
) -> None:
    win, name = window
    session = win.current_view().session
    listener_threads: list[int] = []
    session.subscribe(lambda _event: listener_threads.append(threading.get_ident()))
    win.act_share_agent.trigger()
    assert win.live.active

    agent = connect_pipe(name)
    try:
        agent.send({"op": "hello", "v": 1, "client": "Test host"})
        handle = recv(agent)["doc"]
        rotate = {"doc": handle, "pages": [0], "delta": 90}
        answer = None
        agent.send({"id": 1, "op": "call", "tool": "pages_rotate", "args": rotate})
        answer = recv(agent)
        assert answer["id"] == 1 and "ok" in answer, answer
        assert len(session.undo_stack) == 1  # the agent's edit is on the window's stack
        qtbot.waitUntil(lambda: bool(listener_threads), timeout=10_000)

        win.activateWindow()
        qtbot.keyClick(win, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert len(session.undo_stack) == 0  # one Ctrl+Z undid the agent's one edit
    finally:
        agent.close()

    main = threading.get_ident()
    assert listener_threads and all(thread == main for thread in listener_threads)
