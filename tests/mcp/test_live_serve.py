"""The window's end without Qt (design m4.md 4.4, 4.5, 12; M4.3d1): the D92 gate, the D93
mapping of a question to the same refusal, the three served tools with undo, and Stop.

The gate tests run through :func:`answer`, the function the frame loop uses, so the reply is
the wire shape the agent sees. The Windows pipe itself is exercised by the round trip in
``test_live_relay.py``; here the pipe is a fake that records what the serve thread sends."""

from __future__ import annotations

import shutil
import struct
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp.core import ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.live.host import LiveEnded, LiveHost
from pdfeditor.mcp.live.pipe import (
    PIPE_PREFIX,
    PipeClosed,
    PipeConnection,
    PipeUnavailable,
    connect_pipe,
)
from pdfeditor.mcp.live.serve import LiveServe, answer, session_info

pytestmark = pytest.mark.desktop_only
needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="named pipes are Windows only")


@pytest.fixture
def shared(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> Iterator[tuple[LiveHost, DocumentSession, Path]]:
    """A window sharing a copy of a fixture; the folder is an allowed (Preferences) folder."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    # An overwrite folder, so a save over the source or a replacing save_as reaches the gate.
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    host = LiveHost(session, config)
    try:
        yield host, session, folder
    finally:
        host.close()
        session.close()


def _run(host: LiveHost, name: str, arguments: dict[str, Any]) -> ToolOutcome:
    return host.call(name, arguments).result(timeout=60)


def _refusal(host: LiveHost, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The reply the window sends for a call that is refused: the wire shape, via ``answer``."""
    frame = {"id": 1, "op": "call", "tool": name, "args": arguments}
    reply = answer(host, {}, frame)
    assert "error" in reply, reply
    return reply["error"]


def _rotate(host: LiveHost) -> None:
    _run(host, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("redaction_apply", {"marks": []}),
        ("pages_delete", {"pages": [0]}),
        ("save", {}),
    ],
)
def test_a_gated_call_is_refused_and_changes_nothing(
    shared: tuple[LiveHost, DocumentSession, Path],
    name: str,
    arguments: dict[str, Any],
) -> None:
    host, session, _folder = shared
    _rotate(host)  # the agent's own edit, so the undo version is not zero
    version, path = session.undo_stack.version, session.path
    assert path is not None
    before = path.read_bytes()

    error = _refusal(host, name, {"doc": host.handle, **arguments})

    assert error["code"] == "NOT_SUPPORTED"
    # save is not asked in this slice, so its refusal says so (the window offers no question)
    expected = "save_not_in_this_slice" if name == "save" else "needs_confirmation"
    assert error["reason"] == expected
    assert session.undo_stack.version == version
    assert path.read_bytes() == before


def test_a_replacing_save_as_is_refused_and_the_file_is_unchanged(
    shared: tuple[LiveHost, DocumentSession, Path],
    fixture_pdf: Callable[[str], Path],
) -> None:
    host, session, folder = shared
    other = folder / "other.pdf"
    shutil.copyfile(fixture_pdf("images"), other)
    before = other.read_bytes()
    version = session.undo_stack.version

    # D93: the question is refused with the same reason as the gate, not MISSING_CLIENT_CAPABILITY.
    error = _refusal(host, "save_as", {"doc": host.handle, "path": str(other)})

    assert error["code"] == "NOT_SUPPORTED"
    assert error["reason"] == "needs_confirmation"
    assert other.read_bytes() == before
    assert session.undo_stack.version == version


def test_save_as_onto_the_shared_documents_own_file_is_refused(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    _rotate(host)  # an unsaved edit: a save over the source would overwrite it
    assert session.path is not None
    before = session.path.read_bytes()
    version = session.undo_stack.version

    error = _refusal(host, "save_as", {"doc": host.handle, "path": str(session.path)})

    assert error["code"] == "NOT_SUPPORTED"
    assert error["reason"] == "needs_confirmation"
    assert session.path.read_bytes() == before
    assert session.undo_stack.version == version


def test_save_as_to_a_new_file_still_works(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, _session, folder = shared
    target = folder / "copy.pdf"

    outcome = _run(host, "save_as", {"doc": host.handle, "path": str(target)})

    assert outcome.structured["file_name"] == "copy.pdf"
    assert target.exists()


def test_content_delete_runs_and_one_undo_restores_it(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    listed = _run(host, "list_page_objects", {"doc": host.handle, "page": 0})
    objects = listed.structured["objects"]
    assert objects, "the fixture page has objects to delete"
    # The listing has no revision; the window knows it, so the test reads it from the session.
    with session.lock:
        revision = session.document.page(0).revision
    ref = {"page": 0, "key": objects[0]["key"], "revision": revision}

    _run(host, "content_delete", {"doc": host.handle, "objects": [ref]})
    assert len(session.undo_stack) == 1
    with session.lock:
        assert session.undo()
    assert len(session.undo_stack) == 0
    restored = _run(host, "list_page_objects", {"doc": host.handle, "page": 0})
    assert len(restored.structured["objects"]) == len(objects)


def test_annotations_delete_runs_and_one_undo_restores_it(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "notes.pdf"
    shutil.copyfile(fixture_pdf("annotations"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)))
    try:
        listed = _run(host, "list_annotations", {"doc": host.handle})
        rows = listed.structured["annotations"]
        assert rows
        ref = {"page": rows[0]["page"], "name": rows[0]["name"]}

        _run(host, "annotations_delete", {"doc": host.handle, "refs": [ref]})
        assert len(session.undo_stack) == 1
        with session.lock:
            assert session.undo()
        again = _run(host, "list_annotations", {"doc": host.handle})
        assert len(again.structured["annotations"]) == len(rows)
    finally:
        host.close()
        session.close()


def test_pages_replace_runs_and_one_undo_restores_the_page(
    shared: tuple[LiveHost, DocumentSession, Path],
    fixture_pdf: Callable[[str], Path],
) -> None:
    host, session, folder = shared
    source = folder / "source.pdf"
    shutil.copyfile(fixture_pdf("images"), source)
    text_before = _run(host, "get_text", {"doc": host.handle, "pages": [0]}).text

    _run(
        host,
        "pages_replace",
        {"doc": host.handle, "pages": [0], "data_path": str(source), "source_pages": [0]},
    )
    assert len(session.undo_stack) == 1
    with session.lock:
        assert session.undo()
    assert _run(host, "get_text", {"doc": host.handle, "pages": [0]}).text == text_before


# -- Stop and the frame loop, over a fake pipe ----------------------------------------------


class FakeConn:
    """A pipe whose agent side is the test: frames are pushed in, and what the serve thread
    sends is recorded. ``recv`` waits like the real pipe: it gives up when ``stop`` says so."""

    def __init__(self) -> None:
        self._incoming: list[dict[str, Any]] = []
        self._gone = False
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    def push(self, frame: dict[str, Any]) -> None:
        self._incoming.append(frame)

    def leave(self) -> None:
        self._gone = True  # the agent went away: the next recv fails

    def send(self, frame: dict[str, Any]) -> None:
        self.sent.append(frame)

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]:
        while True:
            if self._gone:
                raise PipeClosed("pipe closed")
            if self._incoming:
                return self._incoming.pop(0)
            if stop is not None and stop():
                raise PipeClosed("pipe closed")
            time.sleep(0.005)

    def close(self) -> None:
        self.closed = True


class FakeServer:
    def __init__(self, conn: FakeConn) -> None:
        self._conn = conn

    def create(self) -> None:
        return None

    def accept(self) -> FakeConn:
        return self._conn

    def close(self) -> None:
        return None


class QueueServer:
    """Hands out the given connections one after another, like agents arriving in turn."""

    def __init__(self, conns: list[FakeConn]) -> None:
        self._conns = list(conns)

    def create(self) -> None:
        return None

    def accept(self) -> FakeConn:
        return self._conns.pop(0)

    def close(self) -> None:
        return None


def _wait_until(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, "the serve thread did not answer in time"
        time.sleep(0.005)


def test_stop_lets_the_running_call_answer_then_sends_ended_and_closes(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    conn = FakeConn()
    ends: list[str] = []
    serve = LiveServe(
        host, session, pipe_name="unused", server=FakeServer(conn), on_end=ends.append
    )
    serve.start()
    conn.push({"op": "hello", "v": 1, "client": "Test host"})
    _wait_until(lambda: len(conn.sent) == 1)
    hello = conn.sent[0]
    assert hello["v"] == 1 and hello["doc"] == host.handle
    assert hello["file_name"] == "a.pdf" and hello["pages"] > 0
    conn.push(
        {
            "id": 1,
            "op": "call",
            "tool": "pages_rotate",
            "args": {"doc": host.handle, "pages": [0], "delta": 90},
        }
    )
    _wait_until(lambda: len(conn.sent) == 2)
    assert "ok" in conn.sent[1]

    serve.stop()
    serve.join(10)

    assert conn.sent[-1] == {"op": "ended", "reason": "stopped"}
    assert conn.closed
    assert ends == ["stopped"]
    with pytest.raises(LiveEnded):
        host.call("get_metadata", {"doc": host.handle}).result(timeout=10)


def test_an_agent_that_leaves_before_its_hello_does_not_end_the_share(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    silent = FakeConn()
    silent.leave()  # connects, then goes away before sending any frame
    agent = FakeConn()
    ends: list[str] = []
    serve = LiveServe(
        host, session, pipe_name="unused", server=QueueServer([silent, agent]), on_end=ends.append
    )
    serve.start()
    agent.push({"op": "hello", "v": 1, "client": "Test host"})
    _wait_until(lambda: len(agent.sent) == 1)
    assert agent.sent[0]["doc"] == host.handle  # the next agent is served
    assert ends == []  # the share has not ended
    serve.stop()
    serve.join(10)
    assert agent.sent[-1] == {"op": "ended", "reason": "stopped"}
    assert ends == ["stopped"]


def test_the_gate_applies_inside_the_frame_loop(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    conn = FakeConn()
    serve = LiveServe(host, session, pipe_name="unused", server=FakeServer(conn))
    serve.start()
    conn.push({"op": "hello", "v": 1, "client": "Test host"})
    conn.push(
        {"id": 7, "op": "call", "tool": "pages_delete", "args": {"doc": host.handle, "pages": [0]}}
    )
    _wait_until(lambda: len(conn.sent) == 2)
    assert conn.sent[1]["id"] == 7
    assert conn.sent[1]["error"]["code"] == "NOT_SUPPORTED"
    assert conn.sent[1]["error"]["reason"] == "needs_confirmation"
    serve.stop()
    serve.join(10)


def test_an_agent_that_leaves_ends_the_share_without_ended(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    conn = FakeConn()
    ends: list[str] = []
    serve = LiveServe(
        host, session, pipe_name="unused", server=FakeServer(conn), on_end=ends.append
    )
    serve.start()
    conn.push({"op": "hello", "v": 1, "client": "Test host"})
    _wait_until(lambda: len(conn.sent) == 1)
    conn.leave()
    serve.join(10)

    assert all(frame.get("op") != "ended" for frame in conn.sent)
    assert conn.closed
    assert ends == ["closed"]


@pytest.fixture
def real_pipe() -> str:
    """A pipe name no other process uses, so parallel tests never share one."""
    return f"{PIPE_PREFIX}serve-{uuid.uuid4().hex}"


def _recv(conn: PipeConnection) -> dict[str, Any]:
    """One frame from the window, or a failure after 10 s: a regression must not hang CI.
    ``stop`` is polled while the read waits, so the read is cancelled at the deadline."""
    deadline = time.monotonic() + 10
    try:
        return conn.recv(stop=lambda: time.monotonic() > deadline)
    except PipeClosed as exc:
        raise AssertionError("no frame from the window within 10 s, or the pipe closed") from exc


def _ask(conn: PipeConnection, frame: dict[str, Any]) -> dict[str, Any]:
    conn.send(frame)
    return _recv(conn)


def _connect_when_listening(name: str) -> PipeConnection:
    """Connect, retrying while the window is between two pipe instances (a refused hello)."""
    deadline = time.monotonic() + 10
    while True:
        try:
            return connect_pipe(name)
        except PipeUnavailable:
            assert time.monotonic() < deadline, "the window did not listen again"
            time.sleep(0.01)


@needs_windows
def test_a_share_over_a_real_pipe_reads_survives_a_bad_frame_refuses_a_gate_and_stops(
    shared: tuple[LiveHost, DocumentSession, Path], real_pipe: str
) -> None:
    host, session, _folder = shared
    ends: list[str] = []
    serve = LiveServe(host, session, pipe_name=real_pipe, on_end=ends.append)
    serve.start()
    agent = connect_pipe(real_pipe)
    try:
        agent.send({"op": "hello", "v": 1, "client": "Test host"})
        assert _recv(agent)["doc"] == host.handle
        read = {"doc": host.handle}
        ok = _ask(agent, {"id": 1, "op": "call", "tool": "get_metadata", "args": read})
        assert ok["id"] == 1 and "ok" in ok
        bad = _ask(agent, {"id": 2, "op": "call", "tool": 5, "args": {}})
        assert bad == {"id": 2, "error": {"code": "INVALID_ARGS", "reason": "frame", "data": {}}}
        again = _ask(agent, {"id": 3, "op": "call", "tool": "get_metadata", "args": read})
        assert "ok" in again, "the share survives a malformed frame"
        gated = _ask(
            agent,
            {"id": 4, "op": "call", "tool": "redaction_apply", "args": {**read, "marks": []}},
        )
        assert gated["error"]["code"] == "NOT_SUPPORTED"
        assert gated["error"]["reason"] == "needs_confirmation"
        serve.stop()
        assert _recv(agent) == {"op": "ended", "reason": "stopped"}
    finally:
        agent.close()
        serve.join(10)
    assert ends == ["stopped"]


@needs_windows
def test_a_refused_hello_is_answered_and_the_window_listens_again(
    shared: tuple[LiveHost, DocumentSession, Path], real_pipe: str
) -> None:
    host, session, _folder = shared
    ends: list[str] = []
    serve = LiveServe(host, session, pipe_name=real_pipe, on_end=ends.append)
    serve.start()
    first = connect_pipe(real_pipe)
    first.send({"op": "hello", "v": 2, "client": "Test host"})
    assert _recv(first) == {"error": "LIVE_UNAVAILABLE", "reason": "refused"}
    first.close()
    second = _connect_when_listening(real_pipe)
    try:
        second.send({"op": "hello", "v": 1, "client": "Test host"})
        assert _recv(second)["doc"] == host.handle
        serve.stop()
        assert _recv(second) == {"op": "ended", "reason": "stopped"}
    finally:
        second.close()
        serve.join(10)
    assert ends == ["stopped"]


@needs_windows
def test_a_first_frame_that_is_not_an_object_does_not_end_the_share(
    shared: tuple[LiveHost, DocumentSession, Path], real_pipe: str
) -> None:
    host, session, _folder = shared
    ends: list[str] = []
    serve = LiveServe(host, session, pipe_name=real_pipe, on_end=ends.append)
    serve.start()
    first = connect_pipe(real_pipe)
    body = b"[1, 2, 3]"  # valid JSON, but an array: the framing closes the connection
    first.write_bytes(struct.pack(">I", len(body)) + body)
    # Not racy: the server still reads the buffered frame after the client has closed, so the
    # framing error is what the serve thread sees, whichever side closes first.
    first.close()
    second = _connect_when_listening(real_pipe)
    try:
        assert _ask(second, {"op": "hello", "v": 1, "client": "Test host"})["doc"] == host.handle
        serve.stop()
        assert _recv(second) == {"op": "ended", "reason": "stopped"}
    finally:
        second.close()
        serve.join(10)
    assert ends == ["stopped"]


def test_a_hello_with_a_boolean_version_is_refused(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    conn = FakeConn()
    serve = LiveServe(host, session, pipe_name="unused", server=FakeServer(conn))
    serve.start()
    conn.push({"op": "hello", "v": True, "client": "Test host"})  # True == 1 in Python
    _wait_until(lambda: len(conn.sent) == 1)
    assert conn.sent[0] == {"error": "LIVE_UNAVAILABLE", "reason": "refused"}
    serve.stop()
    serve.join(10)


def test_a_hello_with_a_non_string_client_is_answered_without_a_name(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, session, _folder = shared
    conn = FakeConn()
    ends: list[str] = []
    serve = LiveServe(
        host, session, pipe_name="unused", server=FakeServer(conn), on_end=ends.append
    )
    serve.start()
    conn.push({"op": "hello", "v": 1, "client": ["not", "a", "name"]})
    conn.push({"id": 1, "op": "call", "tool": "get_metadata", "args": {"doc": host.handle}})
    _wait_until(lambda: len(conn.sent) == 2)
    assert conn.sent[0]["doc"] == host.handle
    assert "ok" in conn.sent[1], "the share goes on after a hello with a non-string client"
    serve.stop()
    serve.join(10)
    assert ends == ["stopped"]


def test_session_info_is_the_hello_answer_fields(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    _host, session, _folder = shared
    info = session_info(session)
    assert info["v"] == 1 and info["file_name"] == "a.pdf"
    assert set(info) >= {"pages", "title", "has_forms", "has_signatures"}


def test_a_refused_call_raises_the_error_code_not_a_fault(
    shared: tuple[LiveHost, DocumentSession, Path],
) -> None:
    host, _session, _folder = shared
    with pytest.raises(ToolError) as refused:
        _run(host, "save", {"doc": host.handle})
    assert refused.value.code == "NOT_SUPPORTED"
    assert refused.value.reason == "save_not_in_this_slice"
