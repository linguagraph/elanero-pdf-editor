"""The server end of live document mode: routing, LIVE_* errors, the open handshake, activity and
the real pipe (design m4.md 4.2 to 4.4, M4.3c). Headless except the Windows round trip, which
runs on Windows CI's desktop pytest."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sys
import threading
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pdfeditor.core import engine_lock
from pdfeditor.core.jobs import CancelToken
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig, build_core
from pdfeditor.mcp import core as core_module
from pdfeditor.mcp.activity import ActivityLog
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore, ToolOutcome
from pdfeditor.mcp.errors import ProtocolFault, ToolError
from pdfeditor.mcp.live import relay
from pdfeditor.mcp.live.host import LiveHost
from pdfeditor.mcp.live.pipe import (
    PIPE_PREFIX,
    LivePipeServer,
    PipeBusy,
    PipeConnection,
    PipeError,
    PipeRefused,
    PipeUnavailable,
)
from pdfeditor.mcp.live.relay import LiveRelay
from pdfeditor.mcp.live.serve import answer, session_info
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="named pipes are Windows only")


class Scripted:
    """A connection whose far end is ``respond``. It records every frame the relay sends, and
    the thread that sent it, so a test can see where a call ran."""

    def __init__(self, respond: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        self._respond = respond
        self._last: dict[str, Any] | None = None
        self.sent: list[dict[str, Any]] = []
        self.threads: list[str] = []
        self.closed = False
        self.dead = False  # the window stopped sharing: the pipe is gone, no call has noticed

    def send(self, frame: dict[str, Any]) -> None:
        if self.closed:
            raise PipeError("pipe closed")
        self.sent.append(frame)
        self.threads.append(threading.current_thread().name)
        self._last = frame

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]:
        if self.closed or self._last is None:
            raise PipeError("pipe closed")
        frame, self._last = self._last, None
        return self._respond(frame)

    def alive(self) -> bool:
        return not (self.closed or self.dead)

    def close(self) -> None:
        self.closed = True


def _submit(core: McpCore, name: str, arguments: dict[str, Any]) -> Any:
    return core.submit(name, arguments, ClientInfo(), NO_PROGRESS, CancelToken())


def _call(core: McpCore, name: str, arguments: dict[str, Any]) -> ToolOutcome:
    return _submit(core, name, arguments).result(timeout=60)


@pytest.fixture
def unique_pipe(monkeypatch: pytest.MonkeyPatch) -> str:
    """A pipe name no other process uses: the real per-user name could collide with a running
    Elanero that shares a document, and parallel tests (pytest -n) must not share one name."""
    name = f"{PIPE_PREFIX}test-{uuid.uuid4().hex}"
    monkeypatch.setattr(relay, "local_pipe_name", lambda: name)
    return name


def _window(server: LivePipeServer, serve: Callable[[PipeConnection], None]) -> threading.Thread:
    """A window end on its own thread: accept one agent, run ``serve``, then close the pipe."""

    def run() -> None:
        try:
            conn = server.accept()
        except PipeError:  # the test closed the server before any agent came
            return
        try:
            serve(conn)
        except PipeError:
            pass
        finally:
            conn.close()

    thread = threading.Thread(target=run, name="window-pipe", daemon=True)
    thread.start()
    return thread


def _serve_live(host: LiveHost, info: dict[str, Any]) -> Callable[[PipeConnection], None]:
    def serve(conn: PipeConnection) -> None:
        while True:
            conn.send(answer(host, info, conn.recv()))

    return serve


@pytest.fixture
def live(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> Iterator[tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted]]:
    """A window sharing a copy of a fixture, and an MCP core whose live handle is relayed to it."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    config = ServerConfig(allowed_dirs=(folder,), activity=ActivityLog.start(tmp_path / "log"))
    host = LiveHost(session, config)
    info = session_info(session)
    conn = Scripted(lambda frame: answer(host, info, frame))
    core = build_core(config)
    live_relay = LiveRelay(conn, core, info={**info, "doc": host.handle})
    core.attach_live(live_relay)
    try:
        yield core, host, session, live_relay, conn
    finally:
        core.close()
        host.close()
        session.close()


def test_open_live_document_is_listed_and_the_live_handle_passes_the_schema() -> None:
    tools = {tool["name"]: tool for tool in build_core(ServerConfig()).list_tools()}
    assert tools["open_live_document"]["inputSchema"]["properties"] == {}
    pattern = tools["pages_rotate"]["inputSchema"]["properties"]["doc"]["pattern"]
    assert re.match(pattern, "live_abc123")
    assert re.match(pattern, "doc_abc123")
    assert not re.match(pattern, "other_abc123")


def test_a_live_call_is_answered_by_the_host_on_the_relay_thread(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
) -> None:
    core, host, session, _relay, conn = live
    _call(core, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})
    assert len(session.undo_stack) == 1  # the window's edit, on the window's stack
    assert conn.threads and all(
        name.startswith("mcp-live") for name in conn.threads
    )  # not the worker


def test_a_relayed_read_and_undo_act_on_the_window_document(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
) -> None:
    core, host, session, _relay, _conn = live
    info = _call(core, "get_page_info", {"doc": host.handle})
    assert info.structured["pages"][0]["index"] == 0
    _call(core, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})
    _call(core, "undo", {"doc": host.handle})
    assert len(session.undo_stack) == 0  # the agent's own edit is undone, nothing else


def test_the_engine_lock_is_held_while_a_relayed_call_runs(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    core, host, _session, _relay, _conn = live
    seen: list[bool] = []

    def probe(_context: object) -> ToolOutcome:
        seen.append(engine_lock.ENGINE_LOCK._is_owned())
        return ToolOutcome({}, text="probe")

    monkeypatch.setattr(core_module, "_resolve", lambda _dotted: probe)
    _call(core, "get_metadata", {"doc": host.handle})
    assert seen == [True]


def test_stop_in_the_window_is_live_ended_for_the_agent(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
) -> None:
    core, host, _session, live_relay, conn = live
    host.stop()
    with pytest.raises(ToolError) as ended:
        _call(core, "get_metadata", {"doc": host.handle})
    assert ended.value.code == "LIVE_ENDED"
    assert live_relay.ended
    sent = len(conn.sent)
    with pytest.raises(ToolError) as again:  # no further frame once the share has ended
        _call(core, "get_metadata", {"doc": host.handle})
    assert again.value.code == "LIVE_ENDED"
    assert len(conn.sent) == sent


def test_an_ended_frame_while_a_call_waits_is_live_ended(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    core = build_core(ServerConfig())
    conn = Scripted(lambda _frame: {"op": "ended", "reason": "stopped"})
    core.attach_live(LiveRelay(conn, core, info={"doc": "live_x", "file_name": "a.pdf"}))
    try:
        with pytest.raises(ToolError) as ended:
            _call(core, "get_metadata", {"doc": "live_x"})
        assert ended.value.code == "LIVE_ENDED"
        assert conn.closed
    finally:
        core.close()


def test_close_document_from_the_agent_detaches_the_share(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
) -> None:
    core, host, session, live_relay, conn = live
    outcome = _call(core, "close_document", {"doc": host.handle})
    assert outcome.structured["closed"] is True
    assert live_relay.ended and conn.closed
    assert not session.closed  # the window keeps its document


def test_unknown_tools_and_bad_arguments_never_reach_the_window(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
) -> None:
    core, host, _session, _relay, conn = live
    with pytest.raises(ProtocolFault) as unknown:
        _call(core, "no_such_tool", {"doc": host.handle})
    assert unknown.value.code == -32602
    with pytest.raises(ToolError) as bad:
        _call(core, "pages_rotate", {"doc": host.handle, "pages": "zero"})
    assert bad.value.code == "INVALID_ARGS"
    assert conn.sent == []


def test_a_window_fault_is_a_protocol_fault() -> None:
    core = build_core(ServerConfig())
    fault = {"code": -32602, "message": "Unknown tool: get_metadata", "data": None}
    conn = Scripted(lambda frame: {"id": frame["id"], "fault": fault})
    core.attach_live(LiveRelay(conn, core, info={"doc": "live_x", "file_name": "a.pdf"}))
    try:
        with pytest.raises(ProtocolFault) as raised:
            _call(core, "get_metadata", {"doc": "live_x"})
        assert raised.value.code == -32602
        assert not conn.closed  # a fault is an answer, not the end of the share
    finally:
        core.close()


@pytest.mark.parametrize(
    "respond",
    [
        # an answer for another call: the stream is out of step
        lambda frame: {"id": frame["id"] + 1, "ok": {"structured": {}, "text": ""}},
        # an error code the server does not know
        lambda frame: {"id": frame["id"], "error": {"code": "NOT_A_CODE"}},
        # a code that is not even a string
        lambda frame: {"id": frame["id"], "error": {"code": ["NOT_A_CODE"]}},
        # not a frame at all
        lambda frame: {"id": frame["id"], "ok": "yes"},
    ],
)
def test_a_frame_out_of_protocol_is_internal_and_ends_the_share(
    respond: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    core = build_core(ServerConfig())
    conn = Scripted(respond)
    core.attach_live(LiveRelay(conn, core, info={"doc": "live_x", "file_name": "a.pdf"}))
    try:
        with pytest.raises(ToolError) as broken:
            _call(core, "get_metadata", {"doc": "live_x"})
        assert broken.value.code == "INTERNAL"
        with pytest.raises(ToolError) as after:
            _call(core, "get_metadata", {"doc": "live_x"})
        assert after.value.code == "LIVE_ENDED"
    finally:
        core.close()


def test_the_activity_log_records_each_live_call_with_live_set(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
) -> None:
    core, host, _session, _relay, _conn = live
    _call(core, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})
    activity = core.config.activity
    assert activity is not None
    lines = [json.loads(line) for line in activity.path.read_text(encoding="utf-8").splitlines()]
    entry = lines[-1]
    assert (entry["tool"], entry["file"], entry["result"], entry["live"]) == (
        "pages_rotate",
        "a.pdf",
        "ok",
        True,
    )
    assert "delta" not in json.dumps(entry)  # no argument value is ever logged


def test_an_error_names_no_path_and_no_document_text(
    live: tuple[McpCore, LiveHost, DocumentSession, LiveRelay, Scripted],
    tmp_path: Path,
) -> None:
    core, host, _session, _relay, _conn = live
    with pytest.raises(ToolError) as refused:
        _call(core, "pages_rotate", {"doc": host.handle, "pages": [999], "delta": 90})
    dumped = json.dumps(refused.value.structured()) + refused.value.message
    assert str(tmp_path) not in dumped
    assert "a.pdf" not in dumped


def _open(core: McpCore) -> ToolOutcome:
    return _call(core, "open_live_document", {})


@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (PipeBusy("busy"), "busy"),
        (PipeUnavailable("none"), "not_shared"),
        (PipeRefused("foreign"), "refused"),
        (PipeError("broken"), "refused"),
    ],
)
def test_open_maps_each_pipe_failure_to_a_reason(
    raised: Exception, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_name: str) -> PipeConnection:
        raise raised

    monkeypatch.setattr(relay, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(relay, "local_pipe_name", lambda: "name")
    monkeypatch.setattr(relay, "connect_pipe", refuse)
    core = build_core(ServerConfig())
    try:
        with pytest.raises(ToolError) as failed:
            _open(core)
        assert (failed.value.code, failed.value.reason) == ("LIVE_UNAVAILABLE", reason)
        assert core.live is None
    finally:
        core.close()


def test_open_off_windows_is_unavailable_for_the_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(relay, "sys", SimpleNamespace(platform="linux"))
    core = build_core(ServerConfig())
    try:
        with pytest.raises(ToolError) as failed:
            _open(core)
        assert (failed.value.code, failed.value.reason) == ("LIVE_UNAVAILABLE", "platform")
    finally:
        core.close()


def test_the_window_refusing_the_hello_gives_its_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(relay, "local_pipe_name", lambda: "name")
    conn = Scripted(lambda _frame: {"error": "LIVE_UNAVAILABLE", "reason": "busy"})
    monkeypatch.setattr(relay, "connect_pipe", lambda _name: conn)
    core = build_core(ServerConfig())
    try:
        with pytest.raises(ToolError) as failed:
            _open(core)
        assert (failed.value.code, failed.value.reason) == ("LIVE_UNAVAILABLE", "busy")
        assert conn.closed
    finally:
        core.close()


def test_open_hands_the_window_to_the_relay_and_a_repeat_open_reuses_it(
    fixture_pdf: Callable[[str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    info = session_info(session)
    dialled: list[str] = []

    def connect(name: str) -> Scripted:
        dialled.append(name)
        return Scripted(lambda frame: answer(host, info, frame))

    monkeypatch.setattr(relay, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(relay, "local_pipe_name", lambda: "name")
    monkeypatch.setattr(relay, "connect_pipe", connect)
    core = build_core(ServerConfig(allowed_dirs=(folder,)))
    try:
        opened = _open(core)
        handle = opened.structured["doc"]
        assert handle.startswith("live_") and opened.structured["file_name"] == "a.pdf"
        assert core.live is not None and core.live.handle == handle
        again = _open(core)
        assert again.structured["doc"] == handle
        assert dialled == ["name"]  # the repeat did not connect again
        _call(core, "pages_rotate", {"doc": handle, "pages": [0], "delta": 90})
        assert len(session.undo_stack) == 1
    finally:
        core.close()
        host.close()
        session.close()


@needs_windows
def test_open_live_document_without_a_share_says_not_shared(unique_pipe: str) -> None:
    """No window has the pipe open, so the reason is not_shared (the real pipe, on Windows)."""

    async def main() -> Any:
        async with mcp_client(None, config=ServerConfig()) as client:
            return await client.call_tool("open_live_document", {})

    result = asyncio.run(main())
    assert result.is_error
    assert result.structured_content is not None
    assert result.structured_content["code"] == "LIVE_UNAVAILABLE"
    assert result.structured_content["reason"] == "not_shared"


@needs_windows
def test_real_pipe_round_trip_edit_save_as_reopen(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], unique_pipe: str
) -> None:
    pikepdf = pytest.importorskip("pikepdf")
    pdfium = pytest.importorskip("pypdfium2")
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    copy = folder / "edited.pdf"
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    info = session_info(session)
    server = LivePipeServer(unique_pipe)
    server.create()

    def window() -> None:
        conn = server.accept()
        try:
            while True:
                conn.send(answer(host, info, conn.recv()))
        except PipeError:
            pass
        finally:
            conn.close()

    thread = threading.Thread(target=window, name="window-pipe", daemon=True)
    thread.start()

    async def scenario(client: Any) -> dict[str, Any]:
        opened = await client.call_tool("open_live_document", {})
        handle = opened.structured_content["doc"]
        rotated = await client.call_tool("pages_rotate", {"doc": handle, "pages": [0], "delta": 90})
        saved = await client.call_tool("save_as", {"doc": handle, "path": str(copy)})
        closed = await client.call_tool("close_document", {"doc": handle})
        reopened = await client.call_tool("open_document", {"path": str(copy)})
        return {
            "rotated": rotated.is_error,
            "saved": saved.is_error,
            "closed": closed.structured_content,
            "reopened_pages": reopened.structured_content["pages"],
        }

    async def main() -> dict[str, Any]:
        async with mcp_client(None, config=ServerConfig(allowed_dirs=(folder,))) as client:
            return await scenario(client)

    try:
        result = asyncio.run(main())
    finally:
        thread.join(timeout=10)
        server.close()
        host.close()
        session.close()
    assert result["rotated"] is False and result["saved"] is False
    assert result["closed"] == {"closed": True}
    assert result["reopened_pages"] == info["pages"]
    with pikepdf.open(copy) as edited:
        assert int(edited.pages[0].obj.get("/Rotate", 0)) == 90
    rendered = pdfium.PdfDocument(str(copy))
    try:
        assert rendered[0].render(scale=0.5).to_pil().width > 0
    finally:
        rendered.close()


def test_a_stopped_share_is_reconnected_on_the_next_open_not_answered_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop and re-share with no call in between: the open must dial again, not hand back the
    dead handle (M4.3c review). The fake's ``dead`` flag is the window having stopped."""
    made: list[Scripted] = []

    def connect(_name: str) -> Scripted:
        handle = f"live_{len(made) + 1}"
        made.append(Scripted(lambda _frame: {"v": 1, "doc": handle, "file_name": "a.pdf"}))
        return made[-1]

    monkeypatch.setattr(relay, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(relay, "local_pipe_name", lambda: "name")
    monkeypatch.setattr(relay, "connect_pipe", connect)
    core = build_core(ServerConfig())
    try:
        assert _open(core).structured["doc"] == "live_1"
        made[0].dead = True  # Stop in the window; no live call has run since
        reopened = _open(core)
        assert reopened.structured["doc"] == "live_2"
        assert len(made) == 2 and made[0].closed
        assert core.live is not None and core.live.handle == "live_2"
    finally:
        core.close()


@needs_windows
def test_a_window_that_never_answers_the_hello_is_refused_in_bounded_time(
    unique_pipe: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handshake runs on the engine worker, so a silent window must not hold it: the hello
    gives up at the deadline, the share is refused, and file tools still run (M4.3c review)."""
    monkeypatch.setattr(relay, "HELLO_TIMEOUT_S", 1.0)
    release = threading.Event()
    server = LivePipeServer(unique_pipe)
    server.create()

    def silent(_conn: PipeConnection) -> None:
        release.wait(30)  # accepted and the hello read, but never answered

    thread = _window(server, silent)
    core = build_core(ServerConfig())
    try:
        with pytest.raises(ToolError) as refused:
            _submit(core, "open_live_document", {}).result(timeout=15)
        assert (refused.value.code, refused.value.reason) == ("LIVE_UNAVAILABLE", "refused")
        assert core.live is None
        _call(core, "list_documents", {})  # the engine worker is free
    finally:
        release.set()
        server.close()
        thread.join(10)
        core.close()


@needs_windows
def test_cancel_unblocks_a_call_the_window_never_answers_and_drops_the_share(
    unique_pipe: str,
) -> None:
    """A hung window must not leave the agent queued behind a call for good: a cancel ends the
    wait and drops the cached share, so the next open reconnects (M4.3c review)."""
    called, release = threading.Event(), threading.Event()
    server = LivePipeServer(unique_pipe)
    server.create()

    def hung(conn: PipeConnection) -> None:
        conn.recv()  # the hello
        conn.send({"v": 1, "doc": "live_hung", "file_name": "a.pdf"})
        conn.recv()  # the call, which is never answered
        called.set()
        release.wait(30)

    thread = _window(server, hung)
    core = build_core(ServerConfig())
    try:
        _call(core, "open_live_document", {})
        token = CancelToken()
        future = core.submit("get_metadata", {"doc": "live_hung"}, ClientInfo(), NO_PROGRESS, token)
        assert called.wait(10)
        token.cancel()
        with pytest.raises(ToolError) as cancelled:
            future.result(timeout=15)
        assert cancelled.value.code == "CANCELLED"
        assert core.live is not None and core.live.ended
    finally:
        release.set()
        server.close()
        thread.join(10)
        core.close()


@needs_windows
def test_read_undo_and_stop_run_over_the_real_pipe(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], unique_pipe: str
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    info = session_info(session)
    server = LivePipeServer(unique_pipe)
    server.create()
    thread = _window(server, _serve_live(host, info))
    core = build_core(ServerConfig(allowed_dirs=(folder,)))
    try:
        handle = _call(core, "open_live_document", {}).structured["doc"]
        pages = _call(core, "get_page_info", {"doc": handle}).structured["pages"]
        assert pages[0]["index"] == 0
        _call(core, "pages_rotate", {"doc": handle, "pages": [0], "delta": 90})
        assert len(session.undo_stack) == 1
        _call(core, "undo", {"doc": handle})
        assert len(session.undo_stack) == 0
        host.stop()
        with pytest.raises(ToolError) as ended:
            _call(core, "get_metadata", {"doc": handle})
        assert ended.value.code == "LIVE_ENDED"
        assert core.live is not None and core.live.ended
    finally:
        core.close()
        server.close()
        thread.join(10)
        host.close()
        session.close()


@needs_windows
def test_a_window_that_closes_the_pipe_mid_call_ends_the_share(unique_pipe: str) -> None:
    def closes_on_call(conn: PipeConnection) -> None:
        conn.recv()  # the hello
        conn.send({"v": 1, "doc": "live_gone", "file_name": "a.pdf"})
        conn.recv()  # the call; the window closes without answering it

    server = LivePipeServer(unique_pipe)
    server.create()
    thread = _window(server, closes_on_call)
    core = build_core(ServerConfig())
    try:
        handle = _call(core, "open_live_document", {}).structured["doc"]
        with pytest.raises(ToolError) as ended:
            _call(core, "get_metadata", {"doc": handle})
        assert ended.value.code == "LIVE_ENDED"
        assert core.live is not None and core.live.ended
    finally:
        core.close()
        server.close()
        thread.join(10)


@needs_windows
@pytest.mark.parametrize("bad_hello", [{"v": 2, "doc": "live_x"}, {"v": 1, "doc": "doc_x"}])
def test_a_bad_hello_answer_is_refused(unique_pipe: str, bad_hello: dict[str, Any]) -> None:
    release = threading.Event()
    server = LivePipeServer(unique_pipe)
    server.create()

    def serve(conn: PipeConnection) -> None:
        conn.recv()  # the hello
        conn.send(bad_hello)
        release.wait(10)  # stay open until the agent has read the answer

    thread = _window(server, serve)
    core = build_core(ServerConfig())
    try:
        with pytest.raises(ToolError) as refused:
            _call(core, "open_live_document", {})
        assert (refused.value.code, refused.value.reason) == ("LIVE_UNAVAILABLE", "refused")
        assert core.live is None
    finally:
        release.set()
        server.close()
        thread.join(10)
        core.close()


@needs_windows
def test_an_ended_frame_then_close_is_a_dead_share_on_the_next_open(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], unique_pipe: str
) -> None:
    """Design 4.5: Stop sends ``ended`` and then closes the pipe. The unread frame keeps
    PeekNamedPipe succeeding, so the open must treat unread data as a dead share (M4.3c review)."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    info = session_info(session)

    def stop_frame(conn: PipeConnection) -> None:
        conn.recv()  # the hello
        conn.send({"v": 1, "doc": "live_old", "file_name": "a.pdf"})
        conn.send({"op": "ended", "reason": "stopped"})  # Stop: the frame, then the close

    server = LivePipeServer(unique_pipe)
    server.create()
    first = _window(server, stop_frame)
    core = build_core(ServerConfig(allowed_dirs=(folder,)))
    second: threading.Thread | None = None
    try:
        assert _call(core, "open_live_document", {}).structured["doc"] == "live_old"
        first.join(10)
        server.create()
        second = _window(server, _serve_live(host, info))
        reopened = _call(core, "open_live_document", {})
        assert reopened.structured["doc"] == host.handle  # not the dead "live_old"
    finally:
        core.close()
        server.close()
        if second is not None:
            second.join(10)
        host.close()
        session.close()


@needs_windows
def test_a_share_stopped_by_the_window_is_reopened_over_the_real_pipe(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], unique_pipe: str
) -> None:
    """Stop, then share again, with no call between: the second open must reach the new window."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    info = session_info(session)

    def stopped(conn: PipeConnection) -> None:
        conn.recv()  # the hello
        conn.send({"v": 1, "doc": "live_old", "file_name": "a.pdf"})  # then Stop: pipe closes

    server = LivePipeServer(unique_pipe)
    server.create()
    first = _window(server, stopped)
    core = build_core(ServerConfig(allowed_dirs=(folder,)))
    second: threading.Thread | None = None
    try:
        _call(core, "open_live_document", {})
        first.join(10)
        server.create()  # the window shares again
        second = _window(server, _serve_live(host, info))
        reopened = _call(core, "open_live_document", {})
        assert reopened.structured["doc"] == host.handle
        _call(core, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})
        assert len(session.undo_stack) == 1
    finally:
        core.close()
        server.close()
        if second is not None:
            second.join(10)
        host.close()
        session.close()
