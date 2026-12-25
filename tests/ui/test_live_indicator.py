"""The window's side of live document mode (design m4.md 4.5, 8; M4.3d2): Share shows the chip,
a relayed call shows "Agent is editing", Stop ends the share and the agent hears it, and closing
the tab stops it. The agent is a real pipe client (Windows only; skipped elsewhere)."""

from __future__ import annotations

import shutil
import sys
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor import mcp_settings
from pdfeditor.app import live_factory
from pdfeditor.mcp.live.host import LiveHost
from pdfeditor.mcp.live.pipe import PIPE_PREFIX, PipeClosed, PipeConnection, connect_pipe
from pdfeditor.ui.live_share import CONNECTED, EDITING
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


def ask(conn: PipeConnection, frame: dict[str, Any]) -> dict[str, Any]:
    conn.send(frame)
    return recv(conn)


@pytest.fixture
def shared_window(
    qtbot, tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[MainWindow, str]]:
    """A window with a document open and agent access on for one folder; yields the window and
    the pipe name this test's share uses (no other process uses it)."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    settings = tmp_path / "settings.json"
    enabled = mcp_settings.McpSettings(
        enabled=True, folders=(mcp_settings.Folder(path=str(folder)),)
    )
    mcp_settings.save(enabled, settings)
    monkeypatch.setattr(mcp_settings, "settings_path", lambda: settings)
    name = f"{PIPE_PREFIX}ui-{uuid.uuid4().hex}"
    window = MainWindow(live_factory=live_factory(pipe_name=name))
    window.resize(1280, 720)
    window.show()
    qtbot.waitExposed(window)
    doc = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), doc)
    window.open_path(doc)
    yield window, name
    # Closed here, not by qtbot: a rotated document is unsaved, and the close prompt must not
    # open in the teardown. Stop first, then the tabs without asking, then the window.
    window.live.stop()
    while window.tabs.count():
        window.close_tab(0, ask=False)
    window.close()


def agent_hello(name: str) -> tuple[PipeConnection, str]:
    """Connect as the agent and say hello: the connection and the live handle."""
    agent = connect_pipe(name)
    agent.send({"op": "hello", "v": 1, "client": "Test host"})
    answer = recv(agent)
    assert "doc" in answer, answer
    return agent, answer["doc"]


def test_share_shows_the_chip_and_stop_hides_it_and_the_agent_hears_it(
    shared_window: tuple[MainWindow, str],
) -> None:
    window, name = shared_window
    window.act_share_agent.trigger()
    assert window.live.active
    assert window.live.chip.isVisible()
    assert window.live.chip.text() == CONNECTED
    assert window.act_stop_sharing.isVisible()

    agent, _handle = agent_hello(name)
    try:
        window.live.chip.stop_button.click()  # the chip's Stop
        assert not window.live.active
        assert not window.live.chip.isVisible()
        assert recv(agent) == {"op": "ended", "reason": "stopped"}
    finally:
        agent.close()


def test_a_relayed_call_shows_agent_is_editing_while_it_runs(
    qtbot, shared_window: tuple[MainWindow, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    window, name = shared_window
    window.act_share_agent.trigger()
    # Hold the call inside the host's worker until the chip has been checked (the GUI thread
    # keeps running; the worker waits on the gate, not on the window).
    gate = threading.Event()
    original = LiveHost._locked

    def held(
        self: LiveHost,
        tool: str,
        arguments: dict[str, Any],
        client: Any,
        version: Any,
        answer: Any = None,
    ) -> Any:
        gate.wait(10)
        return original(self, tool, arguments, client, version, answer)

    monkeypatch.setattr(LiveHost, "_locked", held)
    agent, handle = agent_hello(name)
    answers: list[dict[str, Any]] = []
    call = {
        "id": 1,
        "op": "call",
        "tool": "pages_rotate",
        "args": {"doc": handle, "pages": [0], "delta": 90},
    }
    worker = threading.Thread(target=lambda: answers.append(ask(agent, call)))
    try:
        worker.start()
        qtbot.waitUntil(lambda: window.live.chip.text() == EDITING, timeout=10_000)
        gate.set()
        worker.join(10)
        assert answers and "ok" in answers[0], answers
        qtbot.waitUntil(lambda: window.live.chip.text() == CONNECTED, timeout=10_000)
    finally:
        gate.set()
        worker.join(10)
        agent.close()


def test_closing_the_tab_stops_the_share(shared_window: tuple[MainWindow, str]) -> None:
    window, name = shared_window
    window.act_share_agent.trigger()
    agent, _handle = agent_hello(name)
    try:
        window.close_tab(window.tabs.currentIndex(), ask=False)
        assert not window.live.active
        assert recv(agent) == {"op": "ended", "reason": "stopped"}
    finally:
        agent.close()


def test_the_share_is_not_offered_when_the_switch_is_off(
    shared_window: tuple[MainWindow, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _name = shared_window
    off = tmp_path / "off.json"
    mcp_settings.save(mcp_settings.McpSettings(enabled=False), off)
    monkeypatch.setattr(mcp_settings, "settings_path", lambda: off)
    window.live.refresh_offer()
    window._sync_live_actions()
    assert not window.act_share_agent.isVisible()
    assert not window.act_share_agent.isEnabled()
