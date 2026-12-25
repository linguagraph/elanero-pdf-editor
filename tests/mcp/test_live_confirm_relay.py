"""The agent side of live confirmations (design m4.md section 5, D97; M4.4b): the relay skips the
window's ``confirm`` frames, a retry names its ticket in the signed state, and the SDK answers a
live question in its own form (modern: InputRequiredResult; handshake: NEEDS_CONFIRMATION). The
pipe tests use the real named pipe and run on Windows only; the rest is headless."""

from __future__ import annotations

import asyncio
import shutil
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest
from mcp import types

from pdfeditor.core.jobs import CancelToken
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig, build_core
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.live import relay
from pdfeditor.mcp.live.host import LiveHost
from pdfeditor.mcp.live.pipe import PIPE_PREFIX, PipeError
from pdfeditor.mcp.live.relay import LiveRelay
from pdfeditor.mcp.live.serve import LiveServe, answer, session_info
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

needs_windows = pytest.mark.skipif(sys.platform != "win32", reason="named pipes are Windows only")
EMAIL_RECT = {"x0": 70.0, "y0": 116.0, "x1": 330.0, "y1": 132.0}
SECRET = "jane.example@example.com"
IN_ELANERO = "confirm_in_elanero"


class _Confirm:
    """The window's dialog. ``auto`` answers at once; None leaves the question open."""

    def __init__(self, auto: bool | None) -> None:
        self.auto = auto
        self.asks: list[str] = []
        self.closed = 0
        self.lock = threading.Lock()

    def ask(
        self, tool: str, arguments: Any, answer_cb: Callable[[bool], None]
    ) -> Callable[[], None]:
        with self.lock:
            self.asks.append(tool)
        if self.auto is not None:
            answer_cb(self.auto)

        def close() -> None:
            with self.lock:
                self.closed += 1

        return close


class _Queued:
    """A connection whose far end answers each frame with a list of frames, read in order. It
    lets a test put a ``confirm`` frame ahead of the answer, as the window does."""

    def __init__(self, respond: Callable[[dict[str, Any]], list[dict[str, Any]]]) -> None:
        self._respond = respond
        self._queue: deque[dict[str, Any]] = deque()
        self.closed = False

    def send(self, frame: dict[str, Any]) -> None:
        if self.closed:
            raise PipeError("pipe closed")
        self._queue.extend(self._respond(frame))

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]:
        if self.closed or not self._queue:
            raise PipeError("pipe closed")
        return self._queue.popleft()

    def alive(self) -> bool:
        return not self.closed

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def unique_pipe(monkeypatch: pytest.MonkeyPatch) -> str:
    """A pipe name no other process uses, so parallel tests never share one."""
    name = f"{PIPE_PREFIX}confirm-{uuid.uuid4().hex}"
    monkeypatch.setattr(relay, "local_pipe_name", lambda: name)
    return name


@pytest.fixture
def window(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    unique_pipe: str,
) -> Iterator[tuple[LiveHost, DocumentSession, _Confirm, Path]]:
    """A window that shares a copy of a fixture (``text_multipage``, or the parameter) over the
    real pipe. Its dialog is ``_Confirm``: it leaves each question open, or answers at once."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf(getattr(request, "param", "text_multipage")), path)
    session = DocumentSession.open(path)
    confirm = _Confirm(auto=None)
    host = LiveHost(session, ServerConfig(allowed_dirs=(folder,)), confirm=confirm, hold=0.05)
    serve = LiveServe(host, session, pipe_name=unique_pipe)
    serve.start()
    try:
        yield host, session, confirm, folder
    finally:
        serve.stop()
        serve.join(10)
        host.close()
        session.close()


def _config(folder: Path) -> ServerConfig:
    return ServerConfig(allowed_dirs=(folder,))


def _wait_for(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline, "the window did not finish in time"
        time.sleep(0.01)


def _pages(session: DocumentSession) -> int:
    with session.lock:
        return int(session.document.info().page_count)


def _yes_or_no(accepted: bool) -> types.ElicitResult:
    """The agent's own form for a live question: ``continue`` true retries, false declines."""
    return types.ElicitResult(action="accept", content={"continue": accepted})


# -- headless: the relay ----------------------------------------------------------------------
def test_a_confirm_frame_is_skipped_and_never_read_as_the_answer(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = folder / "a.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), path)
    session = DocumentSession.open(path)
    host = LiveHost(session, _config(folder))
    info = session_info(session)

    def respond(frame: dict[str, Any]) -> list[dict[str, Any]]:
        # The window's order for a call that is asking: the confirm frame, then the answer.
        return [{"op": "confirm", "id": frame["id"]}, answer(host, info, frame)]

    conn = _Queued(respond)
    core = build_core(_config(folder))
    live = LiveRelay(conn, core, info={**info, "doc": host.handle})  # type: ignore[arg-type]
    core.attach_live(live)
    try:
        outcome = core.submit(
            "pages_rotate",
            {"doc": host.handle, "pages": [0], "delta": 90},
            ClientInfo(),
            NO_PROGRESS,
            CancelToken(),
        ).result(timeout=60)
        assert outcome.structured is not None
        assert live.alive()  # no protocol violation: the share is still open
    finally:
        core.close()
        host.close()
        session.close()


def test_the_signed_state_names_the_ticket_of_its_own_tool_and_handle(tmp_path: Path) -> None:
    core = build_core(ServerConfig())
    live = LiveRelay(_Queued(lambda _f: []), core, info={"doc": "live_one"})  # type: ignore[arg-type]
    other = LiveRelay(_Queued(lambda _f: []), core, info={"doc": "live_two"})  # type: ignore[arg-type]
    try:
        state = live.confirm_state("pages_delete", "pages_delete:abc")
        assert live.ticket_of("pages_delete", state) == "pages_delete:abc"
        for name, token, owner in (
            ("pages_rotate", state, live),  # another tool
            ("pages_delete", "forged", live),  # not a signed state
            ("pages_delete", state[:-2] + "xx", live),  # an edited state
            ("pages_delete", live.confirm_state("pages_delete", "t"), other),  # another handle
        ):
            with pytest.raises(ToolError) as refused:
                owner.ticket_of(name, token)
            assert refused.value.code == "INVALID_ARGS"
    finally:
        core.close()


# -- real pipe: the SDK's two paths -----------------------------------------------------------
@needs_windows
def test_on_the_modern_path_the_window_asks_and_the_agent_only_declines(
    window: tuple[LiveHost, DocumentSession, _Confirm, Path],
) -> None:
    _host, session, confirm, folder = window
    before = _pages(session)

    async def scenario(client: Any) -> dict[str, Any]:
        opened = await client.call_tool("open_live_document", {})
        args = {"doc": opened.structured_content["doc"], "pages": [0]}
        asked = await client.session.call_tool("pages_delete", args, allow_input_required=True)
        state = asked.request_state
        keys = sorted(asked.input_requests)
        # A "continue" from the agent only retries: the window's Yes is what runs the call.
        again = await client.session.call_tool(
            "pages_delete",
            args,
            input_responses={IN_ELANERO: _yes_or_no(True)},
            request_state=state,
            allow_input_required=True,
        )
        declined = await client.session.call_tool(
            "pages_delete",
            args,
            input_responses={IN_ELANERO: _yes_or_no(False)},
            request_state=state,
            allow_input_required=True,
        )
        return {"keys": keys, "again": again, "declined": declined}

    async def main() -> dict[str, Any]:
        async with mcp_client(None, mode="2026-07-28", config=_config(folder)) as client:
            return await scenario(client)

    result = asyncio.run(main())
    assert result["keys"] == [IN_ELANERO]
    assert isinstance(result["again"], types.InputRequiredResult)
    declined = result["declined"]
    assert declined.is_error is True
    assert declined.structured_content["code"] == "DECLINED"
    assert declined.structured_content["reason"] == "declined"
    _wait_for(lambda: confirm.closed == 1)  # the decline closed the ticket and its dialog
    assert confirm.asks == ["pages_delete"]  # one question, asked once, even on the retries
    assert _pages(session) == before


@needs_windows
def test_on_the_handshake_path_the_retry_finds_its_ticket_and_save_is_asked(
    window: tuple[LiveHost, DocumentSession, _Confirm, Path],
) -> None:
    _host, session, confirm, folder = window
    before = _pages(session)

    async def scenario(client: Any) -> dict[str, Any]:
        opened = await client.call_tool("open_live_document", {})
        args = {"doc": opened.structured_content["doc"], "pages": [0]}
        first = await client.call_tool("pages_delete", args)
        retry = await client.call_tool("pages_delete", args)
        saved = await client.call_tool("save", {"doc": args["doc"]})
        return {"first": first, "retry": retry, "saved": saved}

    async def main() -> dict[str, Any]:
        # save needs a client that declares form elicitation (D1), so this client does.
        async with mcp_client(
            None, mode="legacy", elicitation=True, config=_config(folder)
        ) as client:
            return await scenario(client)

    result = asyncio.run(main())
    for key in ("first", "retry"):
        assert result[key].is_error is True
        assert result[key].structured_content["code"] == "NEEDS_CONFIRMATION"
        assert result[key].structured_content["waiting_for"] == "user_in_elanero"
    assert confirm.asks[:1] == ["pages_delete"]  # the retry found the open question, not a new one
    # D100: save is asked in the window too; its question is open, so the handshake says so.
    assert result["saved"].structured_content["code"] == "NEEDS_CONFIRMATION"
    assert confirm.asks == ["pages_delete", "save"]
    assert _pages(session) == before


@needs_windows
@pytest.mark.parametrize("window", ["sensitive"], indirect=True)
def test_a_redaction_answered_yes_in_the_window_redacts_the_file_over_the_pipe(
    tmp_path: Path, window: tuple[LiveHost, DocumentSession, _Confirm, Path]
) -> None:
    """The round-trip rule (D98): the agent's redaction_apply is answered Yes in the window, and
    the saved file has no text under the mark, as pikepdf and pypdfium2 read it."""
    _host, session, confirm, folder = window
    confirm.auto = True  # the user clicks Yes at once
    before = tmp_path / "before.pdf"
    with session.lock:
        session.save(before)

    async def scenario(client: Any) -> Any:
        opened = await client.call_tool("open_live_document", {})
        doc = opened.structured_content["doc"]
        marked = await client.call_tool(
            "redaction_mark", {"doc": doc, "areas": [{"page": 0, "rect": EMAIL_RECT}]}
        )
        assert marked.is_error is False
        return await client.call_tool("redaction_apply", {"doc": doc})

    async def main() -> Any:
        async with mcp_client(None, mode="2026-07-28", config=_config(folder)) as client:
            return await scenario(client)

    applied = asyncio.run(main())
    assert applied.is_error is False
    assert confirm.asks == ["redaction_apply"]
    copy = tmp_path / "redacted.pdf"
    with session.lock:
        session.save(copy)
    shown_before = _shown_text(before)
    assert SECRET.encode() in shown_before  # the check is not vacuous
    assert SECRET.encode() not in _shown_text(copy)
    with pikepdf.open(copy) as pdf:
        assert len(pdf.pages) == _page_count(before)
    rendered = pdfium.PdfDocument(str(copy))
    try:
        assert SECRET not in str(rendered[0].get_textpage().get_text_range())
    finally:
        rendered.close()


def _shown_text(path: Path) -> bytes:
    """The text the page's show operators draw, from the decoded string operands."""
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


def _page_count(path: Path) -> int:
    with pikepdf.open(path) as pdf:
        return len(pdf.pages)
