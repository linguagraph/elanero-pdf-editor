"""The server end of live document mode (design m4.md 4.2, 4.3, 4.4; M4.3c), in the --mcp process.

``open_live_document`` connects to the window's pipe for this user and session and keeps the
connection in a :class:`LiveRelay`. A call on the live handle is checked here (the same steps 1 to 3
as a file call), sent as one frame, and answered on the relay's own thread, so a call that waits
for the user never holds the engine worker (design 4.2). The window runs the call in its
:class:`~pdfeditor.mcp.live.host.LiveHost`; this module turns the answer back into a tool result,
a :class:`ToolError` or a :class:`ProtocolFault`, and records it in the activity log with ``live``.

Nothing the window sends is trusted: a frame of the wrong shape ends the share with ``INTERNAL``
and a fixed log line, and no answer text reaches a log or an error message.
"""

from __future__ import annotations

import base64
import binascii
import logging
import sys
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, NoReturn, Protocol

from pdfeditor.core.jobs import Cancelled, CancelToken
from pdfeditor.mcp import cursor
from pdfeditor.mcp.activity import clean_client
from pdfeditor.mcp.core import CallContext, ClientInfo, ToolOutcome
from pdfeditor.mcp.errors import ALL_CODES, ProtocolFault, ToolError, map_exception
from pdfeditor.mcp.live.pipe import (
    FrameError,
    PipeBusy,
    PipeError,
    PipeUnavailable,
    connect_pipe,
    local_pipe_name,
)

if TYPE_CHECKING:
    from pdfeditor.mcp.core import McpCore

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
# A window that does not answer the hello in this time is refused: the handshake runs on the
# engine worker, so it must not wait without a bound (M4.3c review). Tests patch it.
HELLO_TIMEOUT_S = 5.0
_REASONS = frozenset({"not_shared", "busy", "refused", "platform"})
_UNKNOWN = "unknown"  # the tool name logged for a call that was not admitted (core does the same)
# The fields of the window's answer that open_live_document passes on, as open_document does (M1.1).
_INFO_KEYS = ("file_name", "pages", "title", "title_truncated", "has_forms", "has_signatures")


class Pipe(Protocol):
    """The connection the relay uses. :class:`~pdfeditor.mcp.live.pipe.PipeConnection` has these,
    and so does a test's in-memory fake."""

    def send(self, frame: dict[str, Any]) -> None: ...

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]: ...

    def alive(self) -> bool: ...

    def close(self) -> None: ...


class LiveRelay:
    """One agent's connection to the window's shared document, for this process's lifetime."""

    def __init__(self, conn: Pipe, core: McpCore, *, info: Mapping[str, Any]) -> None:
        self._conn = conn
        self._core = core
        self.info: dict[str, Any] = dict(
            info
        )  # the open_live_document result, shown again on a repeat
        self.handle = str(info["doc"])  # what the agent sends in ``doc``
        self._file_name = str(info.get("file_name") or "") or None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-live")
        self._next_id = 0
        self._ended = False

    @property
    def ended(self) -> bool:
        return self._ended

    def alive(self) -> bool:
        """False once the window has stopped sharing, even when no call has noticed yet."""
        return not self._ended and self._conn.alive()

    def submit(
        self, name: str, arguments: Mapping[str, Any] | None, client: ClientInfo, token: CancelToken
    ) -> Future[ToolOutcome]:
        """Run one call on the relay's thread. The SDK adapter awaits the future."""
        return self._pool.submit(self._run, name, dict(arguments or {}), client, token)

    def close(self) -> None:
        """Drop the connection and stop the thread. Closing the pipe first cancels a call that is
        waiting for an answer, so the thread finishes and the shutdown does not wait on the user."""
        self._ended = True
        self._conn.close()
        self._pool.shutdown(wait=True, cancel_futures=True)

    # -- one call -----------------------------------------------------------------------------
    def _run(
        self, name: str, arguments: dict[str, Any], client: ClientInfo, token: CancelToken
    ) -> ToolOutcome:
        started = time.monotonic()
        logged, result = _UNKNOWN, "INTERNAL"
        try:
            _tool, args = self._core.admit(name, arguments, client)  # steps 1 to 3 (design 2.3)
            logged = name
            token.check()
            outcome = self._exchange(name, args, token)
            result = "ok"
            return outcome
        except ProtocolFault as fault:
            result = f"protocol:{fault.code}"
            raise
        except Exception as exc:
            error = map_exception(exc)  # a ToolError comes back unchanged
            result = error.code
            if error is exc:
                raise
            raise error from exc
        finally:
            self._record(logged, result, started, client)

    def _exchange(self, name: str, args: dict[str, Any], token: CancelToken) -> ToolOutcome:
        if self._ended:
            raise ToolError("LIVE_ENDED")
        self._next_id += 1
        ident = self._next_id
        try:
            self._conn.send(
                {
                    "id": ident,
                    "op": "call",
                    "tool": name,
                    "args": args,
                    "ticket": None,
                    "cancel_ticket": None,
                }
            )
        except FrameError:  # an argument too large for one frame: the share itself is fine
            raise ToolError("INVALID_ARGS") from None
        except PipeError:
            self._lost()
        frame = self._await(token)
        while frame.get("op") == "confirm":  # the window is asking: not this call's answer (M4.4b)
            frame = self._await(token)
        if frame.get("op") == "ended":  # the window stopped the share while the call waited
            self._lost()
        if frame.get("id") != ident:  # an answer out of step: the stream cannot be trusted now
            raise self._violation()
        if "ok" in frame:
            return self._outcome(name, frame["ok"])
        if "error" in frame:
            raise self._error(frame["error"])
        if "fault" in frame:
            raise self._fault(frame["fault"])
        raise self._violation()

    def _await(self, token: CancelToken) -> dict[str, Any]:
        try:
            # A call may wait on the user, so it has no timeout; a cancel is what ends the wait.
            return self._conn.recv(stop=lambda: token.cancelled)
        except PipeError:
            if token.cancelled:  # the window never answered: drop the share, as Stop would
                self._close()
                raise Cancelled() from None
            self._lost()

    # -- the confirmation state (M4.4b, section 5) ----------------------------------------------
    def confirm_state(self, name: str, ticket: str) -> str:
        """The signed state an InputRequiredResult carries: the question's ticket, its tool and the
        handle. The retry must echo it back unchanged (D23), so a retry names the question it
        answers."""
        return cursor.sign({"ticket": ticket, "tool": name, "doc": self.handle})

    def ticket_of(self, name: str, state: str) -> str:
        """The ticket a retry's state names, for this tool and handle. Forged, edited or another
        call's state is ``INVALID_ARGS`` (cursor), so a retry cannot decline another question."""
        payload = cursor.verify(state)
        if payload is None or payload.get("tool") != name or payload.get("doc") != self.handle:
            raise ToolError("INVALID_ARGS", "cursor")
        ticket = payload.get("ticket")
        if not isinstance(ticket, str):
            raise ToolError("INVALID_ARGS", "cursor")
        return ticket

    def decline(self, ticket: str) -> Future[None]:
        """Tell the window the agent declined ``ticket``: its dialog closes and nothing runs.
        Queued on the relay's thread, behind any call in progress."""
        return self._pool.submit(self._cancel, ticket)

    def _cancel(self, ticket: str) -> None:
        if self._ended:
            return
        try:
            self._conn.send({"op": "cancel", "ticket": ticket})
        except PipeError:
            self._close()

    def _outcome(self, name: str, ok: object) -> ToolOutcome:
        if not isinstance(ok, dict):
            raise self._violation()
        structured, text, raw = ok.get("structured", {}), ok.get("text", ""), ok.get("image")
        if not isinstance(structured, dict) or not isinstance(text, str):
            raise self._violation()
        image: tuple[bytes, str] | None = None
        if raw is not None:
            if not isinstance(raw, dict) or not isinstance(raw.get("media_type"), str):
                raise self._violation()
            try:
                image = (base64.b64decode(str(raw.get("data", ""))), raw["media_type"])
            except (binascii.Error, ValueError):
                raise self._violation() from None
        if name == "close_document":  # the window detached the agent: this share is over
            self._close()
        return ToolOutcome(structured, text=text, image=image)

    def _error(self, error: object) -> ToolError:
        if not isinstance(error, dict) or not _known(error.get("code")):
            return self._violation()
        code = str(error["code"])
        if code == "LIVE_ENDED":
            self._close()
        reason = error.get("reason")
        data = error.get("data")
        return ToolError(
            code,
            reason if isinstance(reason, str) else None,
            data if isinstance(data, dict) else None,
        )

    def _fault(self, fault: object) -> ProtocolFault:
        if not isinstance(fault, dict) or type(fault.get("code")) is not int:
            raise self._violation()
        message = fault.get("message")
        if not isinstance(message, str):
            raise self._violation()
        return ProtocolFault(fault["code"], message, fault.get("data"))

    def _violation(self) -> ToolError:
        """A frame the protocol does not allow. The share ends; the log gets a fixed phrase only."""
        log.warning("live relay: the window sent a frame out of protocol")
        self._close()
        return ToolError("INTERNAL")

    def _lost(self) -> NoReturn:
        """The window stopped sharing, or its pipe closed: the agent learns ``LIVE_ENDED``."""
        self._close()
        raise ToolError("LIVE_ENDED")

    def _close(self) -> None:
        self._ended = True
        self._conn.close()

    def _record(self, tool: str, result: str, started: float, client: ClientInfo) -> None:
        activity = self._core.config.activity
        if activity is None:
            return
        activity.record(
            tool=tool,
            file=self._file_name,
            result=result,
            ms=int((time.monotonic() - started) * 1000),
            client=clean_client(client.client_name),
            live=True,
        )


def _known(code: object) -> bool:
    return isinstance(code, str) and code in ALL_CODES


def _known_reason(reason: object) -> bool:
    return isinstance(reason, str) and reason in _REASONS


def _opened(info: Mapping[str, Any]) -> ToolOutcome:
    return ToolOutcome(dict(info), text=f"Opened {info.get('file_name') or 'the shared document'}.")


def open_live_document(ctx: CallContext) -> ToolOutcome:
    """Connect to the window that shares a document with this user and session (design 4.1).

    A share that is already open is answered again, not reconnected. A new connection replaces
    an ended one. The failures are ``LIVE_UNAVAILABLE`` with a reason and no other detail.
    """
    core = ctx.core
    current = core.live
    if current is not None and not current.ended:
        if current.alive():
            return _opened(current.info)
        current.close()  # the window stopped sharing since the last call: reconnect below
    if sys.platform != "win32":  # the pipe is Windows only (design 4.3)
        raise ToolError("LIVE_UNAVAILABLE", "platform")
    try:
        conn = connect_pipe(local_pipe_name())
    except PipeBusy:
        raise ToolError("LIVE_UNAVAILABLE", "busy") from None
    except PipeUnavailable:
        raise ToolError("LIVE_UNAVAILABLE", "not_shared") from None
    except PipeError:
        raise ToolError("LIVE_UNAVAILABLE", "refused") from None
    deadline = time.monotonic() + HELLO_TIMEOUT_S
    try:
        conn.send(
            {
                "op": "hello",
                "v": PROTOCOL_VERSION,
                "client": clean_client(ctx.client.client_name) or "",
            }
        )
        answer = conn.recv(stop=lambda: time.monotonic() >= deadline)
    except PipeError:
        conn.close()
        # A window that stays silent past the deadline is refused, not absent (design 4.3).
        timed_out = time.monotonic() >= deadline
        raise ToolError("LIVE_UNAVAILABLE", "refused" if timed_out else "not_shared") from None
    if "error" in answer:  # the window refused, with its reason (design 4.3)
        conn.close()
        reason = answer.get("reason")
        raise ToolError("LIVE_UNAVAILABLE", reason if _known_reason(reason) else "refused")
    handle = answer.get("doc")
    if (
        answer.get("v") != PROTOCOL_VERSION
        or not isinstance(handle, str)
        or not handle.startswith("live_")
    ):
        log.warning("live relay: the window's hello answer is not valid")
        conn.close()
        raise ToolError("LIVE_UNAVAILABLE", "refused")
    info: dict[str, Any] = {"encrypted": False}
    info.update({key: answer[key] for key in _INFO_KEYS if key in answer})
    info["doc"] = handle
    relay = LiveRelay(conn, core, info=info)
    previous = core.live
    core.attach_live(relay)
    if previous is not None:
        previous.close()
    return _opened(info)
