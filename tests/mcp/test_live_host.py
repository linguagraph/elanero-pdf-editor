"""The app-side live host: adoption, the tool filter, seal, agent-only undo, Stop and the lock
(design m4.md 4.2, 4.4, 4.5, M4.3b). Headless: no pipe and no Qt."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core import engine_lock
from pdfeditor.core.commands.base import Command, UndoStack
from pdfeditor.core.session import DocumentSession, SessionEvent
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import core as core_module
from pdfeditor.mcp.core import ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.live.host import LiveEnded, LiveHost

pytestmark = pytest.mark.desktop_only


class _UserEdit(Command):
    """A command that changes nothing: it stands for an edit the user made in the window."""

    label = "User edit"

    def do(self, doc: Any) -> None:
        pass

    def undo(self, doc: Any) -> None:
        pass


class _Mergeable(Command):
    label = "Typing"

    def do(self, doc: Any) -> None:
        pass

    def undo(self, doc: Any) -> None:
        pass

    def merge_with(self, other: Command) -> bool:
        return True


@pytest.fixture
def shared(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> Iterator[tuple[LiveHost, DocumentSession]]:
    """A window's session over a copy of a fixture, shared through a host."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    try:
        yield host, session
    finally:
        host.close()
        session.close()


def _run(host: LiveHost, name: str, arguments: dict[str, Any]) -> ToolOutcome:
    return host.call(name, arguments).result(timeout=60)


def _rotate(host: LiveHost) -> ToolOutcome:
    return _run(host, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})


def test_adopt_serves_the_window_session_under_a_live_handle(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, session = shared
    assert host.handle.startswith("live_")
    outcome = _run(host, "get_metadata", {"doc": host.handle})
    assert outcome.structured is not None
    with pytest.raises(ToolError) as refused:
        _run(host, "get_metadata", {"doc": "doc_someone_else"})
    assert refused.value.code == "UNKNOWN_HANDLE"
    host.close()
    assert not session.closed  # the window keeps its session when the host goes


def test_the_tool_filter_hides_tools_that_are_not_live(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, _session = shared
    names = {tool["name"] for tool in host.list_tools()}
    assert {"pages_rotate", "get_metadata", "undo", "close_document"} <= names
    for hidden in ("open_document", "list_documents", "ocr_document"):
        assert hidden not in names
    for hidden in ("list_documents", "ocr_document"):
        with pytest.raises(ToolError) as refused:
            _run(host, hidden, {"doc": host.handle} if hidden != "list_documents" else {})
        assert (refused.value.code, refused.value.reason) == ("NOT_SUPPORTED", "live")


def test_seal_stops_the_next_push_from_merging_into_the_top() -> None:
    doc: Any = None
    stack = UndoStack()
    stack.push(_Mergeable(), doc)
    stack.push(_Mergeable(), doc)
    assert len(stack) == 1  # merged: no seal
    stack.seal()
    stack.push(_Mergeable(), doc)
    assert len(stack) == 2  # sealed: a new step
    stack.push(_Mergeable(), doc)
    assert len(stack) == 2  # the seal was used up by that push, so this one merges again


def test_the_seal_keeps_user_and_agent_commands_apart_in_the_host(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    """A mergeable user command on top must not absorb the agent's edit, and the user's next
    mergeable command must not absorb the agent's either: three steps, nothing merged."""
    host, session = shared
    session.execute(_Mergeable())  # the user's command; merges with anything after it
    _rotate(host)  # the agent's command: sealed off from the user's
    session.execute(_Mergeable())  # the user's again: must not merge into the agent's
    assert len(session.undo_stack) == 3


def test_an_agent_edit_lands_on_the_session_undo_stack(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, session = shared
    _rotate(host)
    assert len(session.undo_stack) == 1
    assert session.is_dirty


def test_agent_undo_undoes_only_the_agents_own_commands(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, session = shared
    _rotate(host)  # the agent's command
    session.execute(_UserEdit())  # the user's command, on top of it
    with pytest.raises(ToolError) as refused:
        _run(host, "undo", {"doc": host.handle})
    assert (refused.value.code, refused.value.reason) == ("REFUSED", "not_agent_change")
    assert session.undo_stack.undo_label == "User edit"
    assert session.undo()  # the user undoes their own edit
    assert _run(host, "undo", {"doc": host.handle}).structured["done"] is True
    assert len(session.undo_stack) == 0


def test_stop_rejects_calls_releases_the_handle_and_keeps_the_session(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, session = shared
    host.stop()
    with pytest.raises(LiveEnded) as ended:
        _run(host, "get_metadata", {"doc": host.handle})
    assert ended.value.code == "LIVE_ENDED"
    assert host.ended
    assert host._core.handles.entries() == []  # the handle is released
    assert not session.closed


def test_close_document_from_the_agent_detaches_and_later_calls_end(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, session = shared
    outcome = _run(host, "close_document", {"doc": host.handle})
    assert outcome.structured["closed"] is True
    with pytest.raises(LiveEnded):
        _run(host, "get_metadata", {"doc": host.handle})
    assert not session.closed


def test_a_call_runs_with_the_engine_lock_held(
    shared: tuple[LiveHost, DocumentSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    host, _session = shared
    seen: list[bool] = []

    def probe(_context: object) -> ToolOutcome:
        seen.append(engine_lock.ENGINE_LOCK._is_owned())
        return ToolOutcome({}, text="probe")

    monkeypatch.setattr(core_module, "_resolve", lambda _dotted: probe)
    _run(host, "get_metadata", {"doc": host.handle})
    assert seen == [True]


def test_events_reach_the_dispatcher_and_the_listener_only_when_it_delivers(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    host, session = shared
    queued: list[Callable[[], None]] = []
    session.set_dispatcher(queued.append)
    heard: list[SessionEvent] = []
    session.subscribe(heard.append)
    _rotate(host)
    assert heard == []  # the worker never calls the listener itself
    assert queued
    for deliver in queued:
        deliver()
    assert heard


def _lock_free_from_another_thread() -> bool:
    """Whether a thread other than the caller can take ENGINE_LOCK right now."""
    got: list[bool] = []

    def probe() -> None:
        free = engine_lock.ENGINE_LOCK.acquire(blocking=False)
        got.append(free)
        if free:
            engine_lock.ENGINE_LOCK.release()

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(timeout=10)
    return got == [True]


def test_stop_rejects_calls_queued_before_it_without_running_them(
    shared: tuple[LiveHost, DocumentSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    host, _session = shared
    ran: list[str] = []

    def probe(_context: object) -> ToolOutcome:
        ran.append("probe")
        return ToolOutcome({}, text="probe")

    monkeypatch.setattr(core_module, "_resolve", lambda _dotted: probe)
    gate = threading.Event()
    blocker = host._core.submit_work(gate.wait)  # holds the worker until released
    queued = host.call("get_metadata", {"doc": host.handle})  # waits behind the blocker
    host.stop()  # pressed while the call is still queued
    gate.set()
    blocker.result(timeout=10)
    with pytest.raises(LiveEnded):
        queued.result(timeout=60)
    assert ran == []  # the queued call never reached the pipeline


def test_the_worker_never_holds_engine_lock_while_idle_or_waiting(
    shared: tuple[LiveHost, DocumentSession],
) -> None:
    """Design 4.4 and R4: no wait for the GUI or a queue item happens under ENGINE_LOCK."""
    host, _session = shared
    # Idle, after a finished call: the worker thread does not own the lock.
    assert host._core.submit_work(engine_lock.ENGINE_LOCK._is_owned).result(timeout=10) is False
    assert _lock_free_from_another_thread()
    # Waiting inside a queued job (stands in for a wait on the GUI): the lock is free.
    gate = threading.Event()
    waiting = host._core.submit_work(gate.wait)
    try:
        assert _lock_free_from_another_thread()
    finally:
        gate.set()
    waiting.result(timeout=10)
    assert _lock_free_from_another_thread()


def test_an_agent_command_then_a_mergeable_user_command_make_two_undo_steps(
    shared: tuple[LiveHost, DocumentSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both seals matter here: the agent's command is mergeable, so without the seal after the
    agent call the user's next command would merge into it and leave one undo step."""
    host, session = shared

    def agent_edit(_context: object) -> ToolOutcome:
        session.execute(_Mergeable())  # a mergeable command pushed by the agent's call
        return ToolOutcome({}, text="agent edit")

    monkeypatch.setattr(core_module, "_resolve", lambda _dotted: agent_edit)
    _run(host, "get_metadata", {"doc": host.handle})
    assert len(session.undo_stack) == 1
    session.execute(_Mergeable())  # the user's, mergeable, right after the agent's
    assert len(session.undo_stack) == 2
