"""The window's end of live document mode, Qt-free (design m4.md 4.2, 4.3, 4.5; D94).

:class:`LiveServe` shares one :class:`~pdfeditor.mcp.live.host.LiveHost` over a named pipe. An
accept thread waits for the agent; the hello is answered with the document's facts and the host's
handle; then a frame loop runs each call on the host and sends its answer back. Stop lets a call
already running finish, then sends ``ended`` and closes the pipe (D80). The window (M4.3d2) only
calls :meth:`LiveServe.start` and :meth:`LiveServe.stop`, and receives the end through ``on_end``.

Nothing here waits on the GUI thread or holds the engine lock itself: the lock is taken by the
host's worker, and the document facts are read on the serve thread.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import queue
import threading
from collections.abc import Callable
from typing import Any, Protocol

from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp.activity import clean_client
from pdfeditor.mcp.core import ClientInfo, ToolOutcome
from pdfeditor.mcp.errors import ProtocolFault, ToolError
from pdfeditor.mcp.live.host import LiveHost
from pdfeditor.mcp.live.pipe import (
    FrameError,
    LivePipeServer,
    PeerCheck,
    PipeClosed,
    PipeError,
)

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1  # the same number the relay checks in the hello answer (relay.py)


class _Conn(Protocol):
    """The connection the serve thread uses; :class:`~pdfeditor.mcp.live.pipe.PipeConnection`
    has these, and so does a test's fake."""

    def send(self, frame: dict[str, Any]) -> None: ...

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]: ...

    def close(self) -> None: ...


class _Server(Protocol):
    """The pipe the window creates. :class:`LivePipeServer` has these; tests inject a fake."""

    def create(self) -> None: ...

    def accept(self) -> _Conn: ...

    def close(self) -> None: ...


def session_info(session: DocumentSession) -> dict[str, Any]:
    """The fields of the hello answer, as open_document reports them (the window's side)."""
    assert session.path is not None
    with session.lock:
        info = session.document.info()
        title = session.document.metadata().title
    return {
        "v": PROTOCOL_VERSION,
        "file_name": session.path.name,
        "pages": info.page_count,
        "title": title,
        "has_forms": info.has_forms,
        "has_signatures": info.has_signatures,
    }


def _malformed(frame: dict[str, Any]) -> dict[str, Any] | None:
    """The error frame for a frame that is not a well-formed call, or None. Fixed text only:
    nothing from the frame is echoed back, and the share goes on after it."""
    call_id = frame.get("id")
    if isinstance(call_id, bool) or not isinstance(call_id, int):
        call_id = None
    if (
        frame.get("op") == "call"
        and call_id is not None
        and isinstance(frame.get("tool"), str)
        and isinstance(frame.get("args"), dict)
    ):
        return None
    return {"id": call_id, "error": {"code": "INVALID_ARGS", "reason": "frame", "data": {}}}


def answer(
    host: LiveHost, info: dict[str, Any], frame: dict[str, Any], client: ClientInfo | None = None
) -> dict[str, Any]:
    """The window's answer to one frame: the hello answer, or the result of one call."""
    if frame.get("op") == "hello":
        return {**info, "doc": host.handle}
    if (malformed := _malformed(frame)) is not None:
        return malformed
    try:
        # No timeout: a call may run a long action, and Stop lets it finish (design 4.5).
        outcome: ToolOutcome = host.call(frame["tool"], frame["args"], client, frame["id"]).result()
    except ProtocolFault as fault:
        return {
            "id": frame["id"],
            "fault": {"code": fault.code, "message": fault.message, "data": fault.data},
        }
    except ToolError as error:  # LiveEnded is a ToolError too
        return {
            "id": frame["id"],
            "error": {"code": error.code, "reason": error.reason, "data": error.data},
        }
    ok: dict[str, Any] = {"structured": dict(outcome.structured), "text": outcome.text}
    if outcome.image is not None:
        data, media_type = outcome.image
        ok["image"] = {"data": base64.b64encode(data).decode("ascii"), "media_type": media_type}
    return {"id": frame["id"], "ok": ok}


class LiveServe:
    """One shared document, served over one pipe until Stop or until the agent leaves."""

    def __init__(
        self,
        host: LiveHost,
        session: DocumentSession,
        *,
        pipe_name: str,
        peer_check: PeerCheck | None = None,
        server: _Server | None = None,
        on_end: Callable[[str], None] | None = None,
    ) -> None:
        self._host = host
        self._session = session
        self._server: _Server = (
            server if server is not None else LivePipeServer(pipe_name, peer_check=peer_check)
        )
        self._on_end = on_end  # called once, with "stopped" or "closed", on the serve thread
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Create the pipe (it fails if another window shares) and start the accept thread."""
        self._server.create()
        self._thread = threading.Thread(target=self._run, name="live-serve", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop sharing (D80). Queued and later calls get ``LIVE_ENDED``; a call running now
        finishes and is answered; then the agent gets ``ended`` and the pipe closes. Never blocks,
        so the GUI can call it. A second call does nothing."""
        if self._stopping.is_set():
            return
        self._stopping.set()
        self._host.stop()
        self._server.close()  # stops listening; an agent already connected is closed by the loop

    def join(self, timeout: float | None = None) -> None:
        """Wait for the serve thread to finish (tests, and shutdown)."""
        if self._thread is not None:
            self._thread.join(timeout)

    # -- serve thread -----------------------------------------------------------------------
    def _run(self) -> None:
        conn: _Conn | None = None
        try:
            while not self._stopping.is_set():
                conn = self._server.accept()
                hello = self._hello(conn)
                if hello is not None:
                    self._frames(conn, *hello)
                    break
                # A refused hello: the agent was told, and the window waits for the next agent.
                conn.close()
                conn = None
                try:
                    self._server.create()  # the pipe instance is spent once its connection closes
                except PipeError as exc:
                    log.warning(
                        "live serve: the pipe could not listen again (%s)", type(exc).__name__
                    )
                    raise
        except PipeError:  # Stop closed the pipe, or the agent went away: the share is over
            pass
        except Exception as exc:  # a bug or a frame the host cannot take: end, with no detail
            log.warning("live serve: the frame loop ended (%s)", type(exc).__name__)
        finally:
            self._end(conn)

    def _hello(self, conn: _Conn) -> tuple[dict[str, Any], ClientInfo] | None:
        """The hello answer and the agent's client name, or None when the hello is refused."""
        try:
            frame = conn.recv(stop=self._stopping.is_set)
        except FrameError:
            # Not a JSON object. The pipe has already closed this connection, so the agent sees
            # the close, not a refusal frame; the window still listens for the next agent.
            log.warning("live serve: the agent's first frame is not a JSON object")
            return None
        except PipeClosed:
            if self._stopping.is_set():  # Stop closed the wait: the share is over
                raise
            # The agent connected and left before its hello: the window keeps listening.
            log.warning("live serve: the agent left before its hello")
            return None
        version = frame.get("v")
        # ``True == 1`` in Python, so a boolean version is refused explicitly.
        is_int = isinstance(version, int) and not isinstance(version, bool)
        if frame.get("op") != "hello" or not is_int or version != PROTOCOL_VERSION:
            log.warning("live serve: the agent's hello is not valid")
            with contextlib.suppress(PipeError):
                conn.send({"error": "LIVE_UNAVAILABLE", "reason": "refused"})
            return None
        info = session_info(self._session)  # on this thread: the GUI never reads the document
        conn.send(answer(self._host, info, {"op": "hello"}))
        client = frame.get("client")  # a name that is not a string is dropped, not an error
        name = client if isinstance(client, str) else None
        return info, ClientInfo(client_name=clean_client(name))

    def _frames(self, conn: _Conn, info: dict[str, Any], client: ClientInfo) -> None:
        # A reader thread takes the frames, so a cancel frame reaches the host while a call waits
        # for the user; the loop answers the calls in order.
        inbox: queue.Queue[dict[str, Any] | Exception] = queue.Queue()
        threading.Thread(
            target=self._read, args=(conn, inbox), name="live-read", daemon=True
        ).start()
        while True:
            frame = inbox.get()
            if isinstance(frame, Exception):  # Stop, or the agent left: the share is over
                raise frame
            reply = answer(self._host, info, frame, client)
            if reply.get("error", {}).get("code") == "NEEDS_CONFIRMATION":
                conn.send({"op": "confirm", "id": frame.get("id")})  # the window is asking
            conn.send(reply)

    def _read(self, conn: _Conn, inbox: queue.Queue[dict[str, Any] | Exception]) -> None:
        while True:
            try:
                frame = conn.recv(stop=self._stopping.is_set)  # Stop cancels the wait
            except Exception as exc:  # PipeError, FrameError: the loop above ends with it
                self._host.cancel_all_waits()  # a wait for a pipe that is gone ends with it
                inbox.put(exc)
                return
            if frame.get("op") == "cancel" and "ticket" in frame:  # the agent declined (M4.4b)
                self._host.cancel_ticket(frame.get("ticket"))
            elif frame.get("op") == "cancel":  # the agent gave up that call's wait (D99)
                self._host.cancel_pending(frame.get("id"))
            else:
                inbox.put(frame)

    def _end(self, conn: _Conn | None) -> None:
        stopped = self._stopping.is_set()
        if conn is not None:
            if stopped:  # Stop: the agent hears why before the pipe closes (design 4.5)
                with contextlib.suppress(PipeError):
                    conn.send({"op": "ended", "reason": "stopped"})
            conn.close()
        self._host.stop()  # the share is over for any reason: queued calls get LIVE_ENDED
        self._server.close()
        if self._on_end is not None:
            try:
                self._on_end("stopped" if stopped else "closed")
            except Exception:  # the window's callback must not stop the thread's cleanup
                log.warning("live serve: the end callback failed")
