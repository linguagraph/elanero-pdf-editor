"""The app-side tickets of live mode (design m4.md section 5, D98, D99; M4.4a). Headless: a fake
``LiveConfirm`` stands for the window, and no pipe or Qt is used."""

from __future__ import annotations

import queue
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest

from pdfeditor.core import engine_lock
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import ClientInfo, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.live import host as host_module
from pdfeditor.mcp.live.host import _CONFIRM, _LONG_AFTER_CONFIRM, LiveEnded, LiveHost, live_tool
from pdfeditor.mcp.live.pipe import PipeClosed
from pdfeditor.mcp.live.serve import LiveServe
from pdfeditor.mcp.tools import action_tools

pytestmark = pytest.mark.desktop_only

SECRET = "jane.example@example.com"
EMAIL_RECT = {"x0": 70.0, "y0": 116.0, "x1": 330.0, "y1": 132.0}
TABLE = (*catalogue_module.TOOLS, *action_tools())


class _FakeConfirm:
    """The window's dialog. ``auto`` answers at once; None leaves the question open for the test
    to answer through ``callback``."""

    def __init__(self, auto: bool | None = True) -> None:
        self.auto = auto
        self.asks: list[str] = []
        self.callback: Callable[[bool], None] | None = None
        self.answers: list[tuple[Any, Callable[[bool], None]]] = []  # (arguments, answer)
        self.closed = 0
        self.asked = threading.Event()

    def ask(self, tool: str, arguments: Any, answer: Callable[[bool], None]) -> Callable[[], None]:
        self.asks.append(tool)
        self.callback = answer
        self.answers.append((arguments, answer))
        self.asked.set()
        if self.auto is not None:
            answer(self.auto)

        def close() -> None:
            self.closed += 1

        return close


@pytest.fixture
def make_host(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> Iterator[Callable[..., tuple[LiveHost, DocumentSession, Path]]]:
    """A host over a copy of a fixture; ``confirm`` and the hold and round limits are per test."""
    opened: list[tuple[LiveHost, DocumentSession]] = []

    def make(
        name: str = "text_multipage", confirm: Any = None, **limits: Any
    ) -> tuple[LiveHost, DocumentSession, Path]:
        folder = tmp_path / "allowed"
        folder.mkdir(exist_ok=True)
        path = folder / f"{name}-{len(opened)}.pdf"
        shutil.copyfile(fixture_pdf(name), path)
        session = DocumentSession.open(path)
        host = LiveHost(
            session,
            ServerConfig(allowed_dirs=(folder,)),
            tools=TABLE,
            confirm=confirm,
            hold=limits.pop("hold", 0.05),
            **limits,
        )
        opened.append((host, session))
        return host, session, path

    yield make
    for host, session in opened:
        host.close()
        session.close()


class _Clock:
    """A time source the test moves by hand, so a TTL passes without a sleep."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _call(host: LiveHost, name: str, arguments: dict[str, Any]) -> ToolOutcome:
    return host.call(name, arguments).result(timeout=60)


def _delete(host: LiveHost, page: int = 1) -> dict[str, Any]:
    return {"doc": host.handle, "pages": [page]}


def _refused(host: LiveHost, name: str, arguments: dict[str, Any]) -> ToolError:
    with pytest.raises(ToolError) as refused:
        _call(host, name, arguments)
    return refused.value


def _future_error(future: Any) -> ToolError:
    with pytest.raises(ToolError) as refused:
        future.result(timeout=10)
    return refused.value


def _answer_for(confirm: _FakeConfirm, page: int) -> Callable[[bool], None]:
    """The window's answer to the question about ``page`` (the asks race, so match by arguments)."""
    return next(answer for args, answer in confirm.answers if args["pages"] == [page])


def _content_stream(path: Path) -> bytes:
    """The page's content streams joined and decompressed, as pikepdf reads them."""
    with pikepdf.open(path) as pdf:
        page = pikepdf.Page(pdf.pages[0])
        page.contents_coalesce()
        return bytes(page.obj.Contents.read_bytes())


def _shown_text(path: Path) -> bytes:
    """The text the page's show operators draw, decoded from the string operands of the content
    stream (hex strings and TJ pieces joined). The raw stream stores most text as hex, so only
    this decoded form says whether the secret is still drawn."""
    with pikepdf.open(path) as pdf:
        shown: list[bytes] = []
        for operands, _operator in pikepdf.parse_content_stream(pdf.pages[0]):
            for operand in operands:
                if isinstance(operand, pikepdf.String):
                    shown.append(bytes(operand))
                elif isinstance(operand, pikepdf.Array):
                    shown.extend(
                        bytes(item) for item in operand if isinstance(item, pikepdf.String)
                    )
        return b"".join(shown)


def _page_count_of(path: Path) -> int:
    with pdfium.PdfDocument(str(path)) as pdf:
        return len(pdf)


def _page_count(session: DocumentSession) -> int:
    with session.lock:
        return int(session.document.info().page_count)


def test_yes_runs_the_call_and_the_undo_version_moves(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=True)
    host, session, _path = make_host(confirm=confirm)
    before, pages = session.undo_stack.version, _page_count(session)
    _call(host, "pages_delete", _delete(host))
    assert confirm.asks == ["pages_delete"]
    assert session.undo_stack.version != before
    assert _page_count(session) == pages - 1


def test_no_gives_declined_and_changes_nothing(make_host: Any) -> None:
    host, session, _path = make_host(confirm=_FakeConfirm(auto=False))
    before, pages = session.undo_stack.version, _page_count(session)
    error = _refused(host, "pages_delete", _delete(host))
    assert (error.code, error.reason) == ("DECLINED", "declined")
    assert session.undo_stack.version == before
    assert _page_count(session) == pages


def test_no_answer_in_the_hold_gives_the_question_and_the_retry_uses_the_answer(
    make_host: Any,
) -> None:
    confirm = _FakeConfirm(auto=None)
    host, session, _path = make_host(confirm=confirm)
    error = _refused(host, "pages_delete", _delete(host))
    assert error.code == "NEEDS_CONFIRMATION" and error.retryable
    assert error.data["waiting_for"] == "user_in_elanero"  # and the ticket key (M4.4b)
    before = session.undo_stack.version
    assert confirm.callback is not None
    confirm.callback(True)  # the user clicks Yes in the window
    _call(host, "pages_delete", _delete(host))  # the retry, with the same arguments
    assert confirm.asks == ["pages_delete"]  # asked once: the retry found the ticket
    assert session.undo_stack.version != before


def test_a_stale_undo_version_gives_stale_cursor_and_runs_nothing(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, session, _path = make_host(confirm=confirm)
    _refused(host, "pages_delete", _delete(host))
    _call(host, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})  # moves on
    moved, pages = session.undo_stack.version, _page_count(session)
    assert confirm.callback is not None
    confirm.callback(True)
    error = _refused(host, "pages_delete", _delete(host))
    assert error.code == "STALE_CURSOR"
    assert session.undo_stack.version == moved
    assert _page_count(session) == pages


def test_cancel_closes_only_its_ticket_and_a_later_yes_runs_nothing(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, session, _path = make_host(confirm=confirm, hold=30.0)
    future = host.call("pages_delete", _delete(host), call_id=7)
    assert confirm.asked.wait(10)
    before, pages = session.undo_stack.version, _page_count(session)
    host.cancel_pending(7)  # the agent gave up that call's wait (D99)
    error = _future_error(future)
    assert (error.code, error.reason) == ("DECLINED", "cancelled")
    assert confirm.closed == 1
    assert confirm.callback is not None
    confirm.callback(True)  # a Yes after the cancel
    assert session.undo_stack.version == before
    assert _page_count(session) == pages
    # The share is still open: a call that needs no ticket runs.
    _call(host, "pages_rotate", {"doc": host.handle, "pages": [0], "delta": 90})
    assert session.undo_stack.version != before
    assert not host.ended


def test_cancel_closes_only_its_own_ticket_and_the_other_still_runs(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, session, _path = make_host(confirm=confirm, hold=30.0)
    first = host.call("pages_delete", _delete(host, page=1), call_id=1)
    second = host.call("pages_delete", _delete(host, page=2), call_id=2)
    _wait_for(lambda: len(confirm.answers) == 2)
    pages = _page_count(session)
    host.cancel_pending(99)  # an unknown call: nothing closes, no dialog hides
    assert confirm.closed == 0
    host.cancel_pending(1)
    assert (_future_error(first).code, _future_error(first).reason) == ("DECLINED", "cancelled")
    assert confirm.closed == 1
    _answer_for(confirm, 2)(True)  # the other ticket is still open: its Yes runs
    second.result(timeout=10)
    assert _page_count(session) == pages - 1


def test_a_yes_kept_past_the_ttl_is_declined_on_retry_and_runs_nothing(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    clock = _Clock()
    host, session, _path = make_host(confirm=confirm, ttl=0.2, clock=clock)
    assert _refused(host, "pages_delete", _delete(host)).code == "NEEDS_CONFIRMATION"
    before = session.undo_stack.version
    _answer_for(confirm, 1)(True)  # Yes at once; the agent's retry comes after the TTL
    clock.now += 0.3
    error = _refused(host, "pages_delete", _delete(host))
    assert (error.code, error.reason) == ("DECLINED", "timeout")
    assert session.undo_stack.version == before


def test_the_ticket_table_empties_after_an_answered_call(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    clock = _Clock()
    host, _session, _path = make_host(confirm=confirm, ttl=0.2, clock=clock)
    _refused(host, "pages_delete", _delete(host))
    _answer_for(confirm, 1)(True)
    _call(host, "pages_delete", _delete(host))  # the retry runs and closes its ticket
    assert host._tickets == {}
    # An answer no retry came back for is dropped by the next ask once past the TTL.
    _refused(host, "pages_delete", _delete(host, page=2))
    _answer_for(confirm, 2)(False)
    clock.now += 0.3
    _refused(host, "pages_delete", _delete(host, page=3))
    assert len(host._tickets) == 1  # only the new question is left


def test_a_claimed_call_whose_ticket_closed_before_the_worker_runs_nothing(make_host: Any) -> None:
    host, session, _path = make_host(confirm=_FakeConfirm(auto=None))
    ticket = host_module._Ticket("key", 0.0, state="closed", reason="cancelled")
    before = session.undo_stack.version
    with pytest.raises(ToolError) as refused:
        host._run_claimed(
            ticket, "pages_delete", _delete(host), ClientInfo(), session.undo_stack.version
        )
    assert (refused.value.code, refused.value.reason) == ("DECLINED", "cancelled")
    assert session.undo_stack.version == before


def test_the_round_cap_gives_declined_with_reason_timeout(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, session, _path = make_host(confirm=confirm, rounds=3)
    before = session.undo_stack.version
    assert _refused(host, "pages_delete", _delete(host)).code == "NEEDS_CONFIRMATION"
    assert _refused(host, "pages_delete", _delete(host)).code == "NEEDS_CONFIRMATION"
    error = _refused(host, "pages_delete", _delete(host))
    assert (error.code, error.reason) == ("DECLINED", "timeout")
    assert confirm.closed == 1
    assert session.undo_stack.version == before


def test_stop_ends_a_waiting_ticket_at_once(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, _session, _path = make_host(confirm=confirm, hold=30.0)
    future = host.call("pages_delete", _delete(host))
    assert confirm.asked.wait(10)
    host.stop()
    with pytest.raises(LiveEnded):
        future.result(timeout=10)
    assert confirm.closed == 1


def test_the_engine_lock_is_free_while_the_user_is_asked(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, _session, _path = make_host(confirm=confirm, hold=30.0)
    future = host.call("pages_delete", _delete(host))
    assert confirm.asked.wait(10)
    got: list[bool] = []

    def probe() -> None:
        free = engine_lock.ENGINE_LOCK.acquire(timeout=5)
        got.append(free)
        if free:
            engine_lock.ENGINE_LOCK.release()

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(timeout=10)
    assert got == [True]  # the wait holds no engine lock
    assert confirm.callback is not None
    confirm.callback(False)
    with pytest.raises(ToolError):
        future.result(timeout=10)


def test_redaction_apply_is_the_one_long_tool_served_and_only_through_a_ticket() -> None:
    assert _LONG_AFTER_CONFIRM <= _CONFIRM  # D98: no long tool is served without a click
    tools = {tool.name: tool for tool in TABLE}
    assert live_tool(tools["redaction_apply"])
    for tool in TABLE:
        if tool.long and tool.name != "redaction_apply":
            assert not live_tool(tool), tool.name


def test_with_no_live_confirm_the_refusal_stays(make_host: Any) -> None:
    host, session, _path = make_host(confirm=None)
    before = session.undo_stack.version
    for name, args in (
        ("pages_delete", _delete(host)),
        ("redaction_apply", {"doc": host.handle}),
    ):
        error = _refused(host, name, args)
        assert (error.code, error.reason) == ("NOT_SUPPORTED", "needs_confirmation")
    error = _refused(host, "save", {"doc": host.handle})  # save is not asked in this slice
    assert (error.code, error.reason) == ("NOT_SUPPORTED", "save_not_in_this_slice")
    assert session.undo_stack.version == before


def test_save_stays_refused_even_with_a_live_confirm(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=True)
    host, _session, _path = make_host(confirm=confirm)
    error = _refused(host, "save", {"doc": host.handle})
    assert (error.code, error.reason) == ("NOT_SUPPORTED", "save_not_in_this_slice")
    assert confirm.asks == []


def test_redaction_leaves_no_text_under_the_marks_after_yes(make_host: Any, tmp_path: Path) -> None:
    """D98: the one long tool served live. After Yes the text under the marks is gone from the
    engine's re-read, from the saved file as pikepdf reads it, and from what pypdfium2 renders."""
    confirm = _FakeConfirm(auto=True)
    host, session, _path = make_host("sensitive", confirm=confirm)
    marked = _call(
        host,
        "redaction_mark",
        {"doc": host.handle, "areas": [{"page": 0, "rect": EMAIL_RECT}]},
    )
    assert not marked.is_error if hasattr(marked, "is_error") else marked is not None
    before = _call(host, "get_text", {"doc": host.handle, "pages": [0]})
    assert SECRET in str(before.structured["document_text"])  # the test is not vacuous
    before_copy = tmp_path / "before-redaction.pdf"
    with session.lock:
        session.save(before_copy)
    applied = _call(host, "redaction_apply", {"doc": host.handle})
    assert confirm.asks == ["redaction_apply"]
    assert applied.structured["leak_report"] is not None
    after = _call(host, "get_text", {"doc": host.handle, "pages": [0]})
    assert SECRET not in str(after.structured["document_text"])
    copy = tmp_path / "redacted-copy.pdf"
    with session.lock:
        session.save(copy)
    # The checks are not vacuous: the secret is drawn before the redaction, and not after.
    assert SECRET.encode() in _shown_text(before_copy)
    assert SECRET.encode() not in _shown_text(copy)
    assert SECRET.encode() not in _content_stream(copy)  # the raw stream bytes, decompressed
    with pikepdf.open(copy) as pdf:  # the second library reads the saved file
        assert len(pdf.pages) == _page_count_of(copy)
    reopened = DocumentSession.open(copy)  # the engine re-reads the saved file (as get_text does)
    try:
        with reopened.lock:
            text = reopened.document.page(0).text_page().text
    finally:
        reopened.close()
    assert SECRET not in text
    with pdfium.PdfDocument(str(copy)) as pdf:
        assert SECRET not in str(pdf[0].get_textpage().get_text_range())


def test_a_closed_ticket_hides_its_dialog_once(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=False)
    host, _session, _path = make_host(confirm=confirm)
    _refused(host, "pages_delete", _delete(host))
    assert confirm.closed == 1
    host.cancel_pending(99)  # nothing waits on call 99: the closer is not called again
    assert confirm.closed == 1


def test_the_ticket_key_binds_the_tool_and_the_arguments() -> None:
    first = host_module._ticket_key("pages_delete", {"doc": "live_x", "pages": [1]})
    assert first == host_module._ticket_key("pages_delete", {"pages": [1], "doc": "live_x"})
    assert first != host_module._ticket_key("pages_delete", {"doc": "live_x", "pages": [2]})
    assert first != host_module._ticket_key("redaction_apply", {"doc": "live_x", "pages": [1]})


class _Conn:
    """The agent side of one pipe: frames pushed in, what the window sends recorded."""

    def __init__(self) -> None:
        self._incoming: queue.Queue[dict[str, Any]] = queue.Queue()
        self.sent: list[dict[str, Any]] = []

    def push(self, frame: dict[str, Any]) -> None:
        self._incoming.put(frame)

    def send(self, frame: dict[str, Any]) -> None:
        self.sent.append(frame)

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]:
        while True:
            try:
                return self._incoming.get(timeout=0.01)
            except queue.Empty:
                if stop is not None and stop():
                    raise PipeClosed("pipe closed") from None

    def close(self) -> None:
        return None


class _Server:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    def create(self) -> None:
        return None

    def accept(self) -> _Conn:
        return self._conn

    def close(self) -> None:
        return None


def _wait_for(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, "the window did not answer in time"
        time.sleep(0.005)


def test_the_serve_layer_sends_a_confirm_frame_then_the_question(make_host: Any) -> None:
    host, session, _path = make_host(confirm=_FakeConfirm(auto=None), hold=0.05)
    conn = _Conn()
    serve = LiveServe(host, session, pipe_name="unused", server=_Server(conn))
    serve.start()
    conn.push({"v": 1, "op": "hello", "client": "Test host"})
    conn.push({"id": 3, "op": "call", "tool": "pages_delete", "args": _delete(host)})
    _wait_for(lambda: len(conn.sent) == 3)  # hello, then the confirm frame and the question
    assert conn.sent[1] == {"op": "confirm", "id": 3}
    assert conn.sent[2]["id"] == 3
    assert conn.sent[2]["error"]["code"] == "NEEDS_CONFIRMATION"
    serve.stop()
    serve.join(10)


def test_a_cancel_frame_sent_during_a_wait_closes_the_ticket(make_host: Any) -> None:
    confirm = _FakeConfirm(auto=None)
    host, session, _path = make_host(confirm=confirm, hold=30.0)
    conn = _Conn()
    serve = LiveServe(host, session, pipe_name="unused", server=_Server(conn))
    serve.start()
    conn.push({"v": 1, "op": "hello", "client": "Test host"})
    conn.push({"id": 3, "op": "call", "tool": "pages_delete", "args": _delete(host)})
    assert confirm.asked.wait(10)  # the question is up and the call is holding
    conn.push({"op": "cancel", "id": 3})  # read by the reader thread, not the held loop
    _wait_for(lambda: len(conn.sent) == 2)
    assert conn.sent[1]["id"] == 3
    assert conn.sent[1]["error"] == {"code": "DECLINED", "reason": "cancelled", "data": {}}
    assert confirm.closed == 1
    serve.stop()
    serve.join(10)
