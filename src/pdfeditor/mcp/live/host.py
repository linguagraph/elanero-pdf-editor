"""The app-side host of live document mode (design m4.md 4.2, 4.4, 4.5; D72, D75 to D80). Qt-free.

The window shares one document with a :class:`LiveHost`. The host owns a :class:`McpCore` whose
handle table holds that session under one handle, and it runs each relayed call through the
same pipeline as a file call, on the core's worker thread. What the host adds is the live rules:
the tool filter, the seal around each agent call, undo and redo only of the agent's own commands,
and Stop.

The handle the agent sees is ``live_<random>``. The table and the schemas know handles as
``doc_<random>``, so the host swaps one for the other and refuses any other ``doc`` value.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from typing import Any

from pdfeditor.core.commands.base import Command
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.jobs import CancelToken
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp.catalogue import TOOLS, ToolDef, visible
from pdfeditor.mcp.core import (
    NO_PROGRESS,
    Answer,
    ClientInfo,
    LiveConfirm,
    McpCore,
    NeedConfirmation,
    ToolOutcome,
)
from pdfeditor.mcp.errors import ProtocolFault, ToolError, map_exception
from pdfeditor.mcp.save import CONFIRM_TTL
from pdfeditor.mcp.tools import action_tools

log = logging.getLogger(__name__)

_DETACH = "close_document"  # ends the agent's share instead of closing the window's document
_UNDOING = frozenset({"undo", "redo"})
# D82: the calls that need the user's click in the window.
_CONFIRM = frozenset({"redaction_apply", "pages_delete", "save"})
# D97, D92 and D100: the calls this host asks about. With no LiveConfirm installed, every _CONFIRM
# call is refused, and a save_as is refused only when it would replace a file (D93).
_ASKED = frozenset({"redaction_apply", "pages_delete", "save", "save_as"})
# D100: the calls whose replace gate raises NeedConfirmation. The host probes them once to get the
# token, which the ticket keeps; a save_as to a new file needs no question and simply runs.
_REPLACING = frozenset({"save", "save_as"})
# D98: the one long tool served live, and only through a ticket.
_LONG_AFTER_CONFIRM = frozenset({"redaction_apply"})
# D99 and section 5: the hold per round, the rounds before DECLINED, and the question's lifetime.
_HOLD = 20.0
_ROUNDS = 15
_TTL = 300.0


@dataclass(eq=False)
class _Ticket:
    """One question to the user (section 5): a tool and the digest of its arguments, asked once.
    ``state`` moves open, then yes or no, then running, or closed by any cancel (D99)."""

    key: str
    created: float
    done: threading.Event = field(default_factory=threading.Event)  # set once the state leaves open
    state: str = "open"
    reason: str = ""
    version: int = -1  # the undo version when the question was asked (STALE_CURSOR)
    rounds: int = 0
    closer: Callable[[], None] | None = None  # hides the dialog
    token: Any = None  # the replace gate's token, from the probe (D100); the Yes answers it


def _ticket_key(name: str, arguments: Mapping[str, Any]) -> str:
    body = json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str)
    return f"{name}:{hashlib.sha256(body.encode('utf-8')).hexdigest()}"


class LiveEnded(ToolError):
    """Stop was pressed (or the agent detached): the call is rejected with ``LIVE_ENDED``, a
    tool error the agent reads like any other (M4.3c)."""

    def __init__(self) -> None:
        super().__init__("LIVE_ENDED")


def live_tool(tool: ToolDef) -> bool:
    """Whether a live handle may use ``tool`` (design 4.4 step 2): a short tool that takes a
    ``doc``. ``close_document`` is allowed too, because the host turns it into a detach."""
    if tool.name == _DETACH:
        return True
    props = dict(tool.input_schema or {}).get("properties", {})
    return "doc" in props and (not tool.long or tool.name in _LONG_AFTER_CONFIRM)


def _engine_visible(tool: ToolDef) -> bool:
    """The same capability filter the file server uses (``mcp.build_core``, D8, D31)."""
    from pdfeditor.engine.registry import get_engine
    from pdfeditor.model import platform

    return visible(tool, get_engine().capabilities, platform.current())


class LiveHost:
    """One shared document, served to one agent until Stop. Build it on the GUI thread or any
    thread; :meth:`call` may come from any thread, and every engine call runs on the worker."""

    def __init__(
        self,
        session: DocumentSession,
        config: ServerConfig,
        *,
        tools: Sequence[ToolDef] | None = None,
        confirm: LiveConfirm | None = None,
        hold: float = _HOLD,
        rounds: int = _ROUNDS,
        ttl: float = _TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if session.path is None:
            raise ValueError("a live document must be a saved file")
        self._session = session
        table = tuple(tools) if tools is not None else (*TOOLS, *action_tools())
        base: Callable[[ToolDef], bool] = (
            (lambda _tool: True) if tools is not None else _engine_visible
        )
        self._tools = {tool.name: tool for tool in table}
        self._core = McpCore(config, table, lambda tool: base(tool) and live_tool(tool))
        self.handle = f"live_{secrets.token_urlsafe(16)}"  # what the agent sees
        self._table_handle = f"doc_{secrets.token_urlsafe(16)}"  # what the table keys by
        self._ended = False
        self._agent_commands: list[Command] = []  # the commands the agent pushed (D77)
        self._confirm = confirm  # None: every call in _CONFIRM is refused (D92)
        # A ticket never outlives the replace gate's nonce (D100): both are CONFIRM_TTL at most.
        self._hold, self._round_cap, self._ttl = hold, rounds, min(ttl, CONFIRM_TTL)
        # The TTL clock is injected, so a test moves time instead of sleeping: on a slow runner
        # the first ask alone can pass a short TTL.
        self._clock = clock
        self._tickets: dict[str, _Ticket] = {}
        self._waiting: dict[Any, _Ticket] = {}  # call id -> the ticket that call is holding (D99)
        self._ticket_lock = threading.Lock()  # guards every ticket's state and the table
        self._core.handles.adopt(session, session.path.resolve(), self._table_handle)

    @property
    def ended(self) -> bool:
        return self._ended

    def list_tools(self) -> list[dict[str, Any]]:
        """The tools a live handle may use, sorted by name."""
        return self._core.list_tools()

    def call(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        client: ClientInfo | None = None,
        call_id: Any = None,
    ) -> Future[ToolOutcome]:
        """Queue one relayed call on the worker. The future fails with :class:`LiveEnded` once
        Stop has been pressed, and with :class:`ToolError` as the pipeline would. ``call_id`` is
        the agent's id for the call, which a cancel frame names (D99)."""
        args = dict(arguments or {})
        info = client or ClientInfo()
        if name in _CONFIRM or (name == "save_as" and self._confirm is not None):
            return self._gate(name, args, info, call_id)
        return self._core.submit_work(lambda: self._run(name, args, info))

    def stop(self) -> None:
        """Stop sharing (D80). Later and queued calls get :class:`LiveEnded`; the handle is
        released on the worker after any call already running. Never blocks, so the GUI can
        call it. A second call does nothing."""
        if self._ended:
            return
        self._ended = True
        self._close_all("ended")
        self._core.submit_work(self._release)

    def cancel_pending(self, call_id: Any) -> None:
        """The agent cancelled a wait (D99): only the ticket that call holds closes, and its
        dialog hides. The share stays open, and a Yes that arrives later runs nothing. A cancel
        for a call that holds no open ticket (answered, unknown) does nothing."""
        if not isinstance(call_id, int | str):  # an unhashable id from the wire: nothing to match
            return
        with self._ticket_lock:
            ticket = self._waiting.get(call_id)
        if ticket is not None:
            self._close([ticket], "cancelled")

    def cancel_ticket(self, key: object) -> None:
        """The agent declined a question on its retry (section 5, M4.4b): the ticket named by its
        key closes and its dialog hides. An unknown or closed key does nothing."""
        if not isinstance(key, str):
            return
        with self._ticket_lock:
            ticket = self._tickets.get(key)
        if ticket is not None:
            self._close([ticket], "declined")

    def cancel_all_waits(self) -> None:
        """The agent's pipe is gone: every wait it holds ends with it (D99)."""
        with self._ticket_lock:
            held = list(self._waiting.values())
        self._close(held, "cancelled")

    def close(self) -> None:
        """Stop, then wait for the worker (the process is ending). The window's session stays
        open: the host never closes it."""
        self._ended = True
        self._close_all("ended")
        self._core.close()

    # -- tickets (section 5, D98, D99) ------------------------------------------------------
    # The wait runs on a thread of its own, never on the worker and never under ENGINE_LOCK, so
    # the window, Stop and every other call go on while the user is asked.
    def _gate(
        self, name: str, arguments: dict[str, Any], client: ClientInfo, call_id: Any
    ) -> Future[ToolOutcome]:
        out: Future[ToolOutcome] = Future()
        try:
            if self._ended:
                raise LiveEnded()
            if self._confirm is None or name not in _ASKED:  # D92: fail closed
                raise ToolError("NOT_SUPPORTED", "needs_confirmation")
            client = replace(client, elicitation_form=True)  # the window answers (D93)
            self._core.admit(
                name, arguments, client
            )  # the schema is checked before anyone is asked
            if arguments.get("doc") != self.handle:
                raise ToolError("UNKNOWN_HANDLE")
        except (ToolError, ProtocolFault) as exc:
            out.set_exception(exc)
            return out
        threading.Thread(
            target=self._ticketed,
            args=(out, name, arguments, client, call_id),
            name="live-ticket",
            daemon=True,
        ).start()
        return out

    def _ticketed(
        self,
        out: Future[ToolOutcome],
        name: str,
        arguments: dict[str, Any],
        client: ClientInfo,
        call_id: Any,
    ) -> None:
        try:
            out.set_result(self._ask_and_run(name, arguments, client, call_id))
        except ToolError as exc:
            out.set_exception(exc)
        except Exception as exc:  # the share must survive a dialog that failed: a tool error
            out.set_exception(map_exception(exc))

    def _ask_and_run(
        self, name: str, arguments: dict[str, Any], client: ClientInfo, call_id: Any = None
    ) -> ToolOutcome:
        key = _ticket_key(name, arguments)
        with self._ticket_lock:
            ticket = self._tickets.get(key)
            fresh = ticket is None
            if ticket is None:
                ticket = _Ticket(key, self._clock())
                self._tickets[key] = ticket
            self._waiting[call_id] = ticket
            stale = self._stale(keep=ticket)
        self._close(stale, "timeout")  # outside the lock: the closers hide dialogs
        try:
            confirm = self._confirm
            if fresh and confirm is not None:  # _gate only admits a call when a LiveConfirm is set
                if name in _REPLACING:  # D100: the gate's token is needed before anyone is asked
                    try:
                        probed = self._core.submit_work(
                            lambda: self._probe(name, arguments, client)
                        ).result()
                    except Exception:  # a refusal (LEAK_UNRESOLVED, SAVE_FAILED): nobody is asked
                        self._close([ticket], "failed")
                        raise
                    if not isinstance(probed, NeedConfirmation):  # nothing to ask: it ran
                        self._close([ticket], "done")
                        return probed
                    ticket.token = probed.token
                self._ask(confirm, ticket, name, arguments)
            self._hold_round(ticket)
        finally:
            with self._ticket_lock:
                if self._waiting.get(call_id) is ticket:
                    del self._waiting[call_id]
        with self._ticket_lock:
            state = ticket.state
            if state == "yes":
                if self._clock() >= ticket.created + self._ttl:
                    state = "expired"  # a Yes kept past the TTL does not run on a retry (D99)
                else:
                    ticket.state = "running"  # claimed: a cancel before the worker finds it
        if state == "expired":
            self._close([ticket], "timeout")
            raise ToolError("DECLINED", "timeout")
        if state == "open":  # no answer in the hold: the dialog stays, the caller retries (D97)
            if self._clock() >= ticket.created + self._ttl:
                self._close([ticket], "timeout")
                raise ToolError("DECLINED", "timeout")
            ticket.rounds += 1
            if ticket.rounds >= self._round_cap:
                self._close([ticket], "timeout")
                raise ToolError("DECLINED", "timeout")
            # The ticket key lets the relay carry the question in the signed state (M4.4b).
            raise ToolError(
                "NEEDS_CONFIRMATION", None, {"waiting_for": "user_in_elanero", "ticket": ticket.key}
            )
        if state == "yes":
            try:
                version = ticket.version
                return self._core.submit_work(
                    lambda: self._run_claimed(ticket, name, arguments, client, version)
                ).result()
            finally:
                self._close([ticket], "done")
        if state == "no":
            self._close([ticket], "declined")
            raise ToolError("DECLINED", "declined")
        if state == "closed":  # a cancel, Stop, the TTL or the round cap: a Yes later runs nothing
            if ticket.reason == "ended":
                raise LiveEnded()
            raise ToolError("DECLINED", ticket.reason)
        raise ToolError("BUSY")  # another call is running this same question

    def _run_claimed(
        self,
        ticket: _Ticket,
        name: str,
        arguments: dict[str, Any],
        client: ClientInfo,
        version: int,
    ) -> ToolOutcome:
        """On the worker: run a claimed call unless its ticket closed before the worker got to it
        (a cancel, Stop or the TTL in between; D99). Once started, a cancel does not stop it."""
        with self._ticket_lock:
            ran = ticket.state == "running"
            if ran:
                ticket.state = "started"
            reason = ticket.reason
        if not ran:
            if reason == "ended":
                raise LiveEnded()
            raise ToolError("DECLINED", reason)
        # The Yes answers the gate's token (D100); the gate still checks tool, handle, target,
        # version and the nonce, so a token from another question is refused there.
        answer = Answer(ticket.token, True) if ticket.token is not None else None
        return self._run(name, arguments, client, version, answer)

    def _stale(self, keep: _Ticket) -> list[_Ticket]:
        """Tickets past the TTL that no call is holding: an answer no retry came back for, or a
        question nobody answered (item 3). Caller holds the lock; ``keep`` is the caller's own."""
        now = self._clock()
        held = set(self._waiting.values())
        return [
            t
            for t in self._tickets.values()
            if t is not keep
            and t not in held
            and t.state in ("open", "yes", "no")
            and now >= t.created + self._ttl
        ]

    def _ask(
        self, confirm: LiveConfirm, ticket: _Ticket, name: str, arguments: dict[str, Any]
    ) -> None:
        ticket.version = self._core.submit_work(self._version).result()
        log.info("live confirm: %s asked", name)
        try:
            closer = confirm.ask(name, arguments, lambda accepted: self._answer(ticket, accepted))
        except Exception:
            self._close([ticket], "failed")
            raise
        with self._ticket_lock:
            ticket.closer = closer
            closed = ticket.state == "closed"
        if closed:  # a cancel arrived while the dialog opened: hide it now
            self._close([ticket], ticket.reason)

    def _hold_round(self, ticket: _Ticket) -> None:
        left = ticket.created + self._ttl - self._clock()
        ticket.done.wait(max(0.0, min(self._hold, left)))

    def _answer(self, ticket: _Ticket, accepted: bool) -> None:
        """The window's answer (GUI thread, never blocks). Written only while the ticket is open,
        checked and set in one step under the table's lock (D99)."""
        with self._ticket_lock:
            if ticket.state == "open":
                ticket.state = "yes" if accepted else "no"
                ticket.done.set()

    def _close_all(self, reason: str) -> None:
        with self._ticket_lock:
            tickets = list(self._tickets.values())
        self._close(tickets, reason)

    def _close(self, tickets: Sequence[_Ticket], reason: str) -> None:
        """Close tickets for any cancel, decline, STALE_CURSOR, cap, TTL or Stop (D99): a closed
        ticket ends its wait at once, drops late answers, and hides its dialog. A ticket whose
        call already started on the worker is left to finish."""
        closers: list[Callable[[], None]] = []
        with self._ticket_lock:
            for ticket in tickets:
                if ticket.state == "started" and reason != "done":
                    continue
                if ticket.state in ("open", "yes", "no", "running", "started"):
                    ticket.state = "closed"
                    ticket.reason = reason
                    ticket.done.set()
                if self._tickets.get(ticket.key) is ticket:
                    del self._tickets[ticket.key]
                if ticket.closer is not None:
                    closers.append(ticket.closer)
                    ticket.closer = None
        for closer in closers:  # outside the lock: the dialog hides on the GUI thread
            closer()

    def _version(self) -> int:
        with ENGINE_LOCK:
            return self._session.undo_stack.version

    # -- worker -----------------------------------------------------------------------------
    def _release(self) -> None:
        self._core.handles.release(self._table_handle)

    def _probe(
        self, name: str, arguments: dict[str, Any], client: ClientInfo
    ) -> ToolOutcome | NeedConfirmation:
        """On the worker (D100): run a replacing call once with no answer. Its gate raises
        NeedConfirmation before anything is written, and that token goes to the ticket. A call
        that needs no question (a save_as to a new file) runs, and its outcome comes back."""
        try:
            return self._run(name, arguments, client, probe=True)
        except NeedConfirmation as need:
            return need

    def _run(
        self,
        name: str,
        arguments: dict[str, Any],
        client: ClientInfo,
        version: int | None = None,
        answer: Answer | None = None,
        probe: bool = False,
    ) -> ToolOutcome:
        """Run one call on the worker. ``version`` and ``answer`` are set only for a call that was
        answered in the window: the undo version the question was asked at (STALE_CURSOR if it
        moved), and the Yes to the gate's token (D100). ``probe`` is the first run of a replacing
        call, which reports its NeedConfirmation to the ticket instead of refusing it."""
        if self._ended:
            raise LiveEnded()
        if name in _CONFIRM and version is None and not probe:  # never without a ticket (D92)
            raise ToolError("NOT_SUPPORTED", "needs_confirmation")
        tool = self._tools.get(name)
        if tool is not None and not live_tool(tool):
            raise ToolError("NOT_SUPPORTED", "live")
        arguments = dict(arguments)  # a probe and its Yes run both see the agent's handle
        if "doc" in arguments:
            if arguments["doc"] != self.handle:
                raise ToolError("UNKNOWN_HANDLE")
            arguments["doc"] = self._table_handle
        if name == _DETACH:
            self._ended = True
            self._release()
            return ToolOutcome({"closed": True}, text="Detached. The document stays open.")
        # D93: a replacing save_as or export can ask for form elicitation; the window cannot
        # answer yet, so the question below is refused, not reported as a missing capability.
        client = replace(client, elicitation_form=True)
        with ENGINE_LOCK:  # the engine lock covers the check and the call: no interleaving
            try:
                return self._locked(name, arguments, client, version, answer)
            except NeedConfirmation:
                if probe:  # the ticket asks with this token (D100)
                    raise
                raise ToolError("NOT_SUPPORTED", "needs_confirmation") from None  # D93

    def _locked(
        self,
        name: str,
        arguments: dict[str, Any],
        client: ClientInfo,
        version: int | None,
        answer: Answer | None = None,
    ) -> ToolOutcome:
        stack = self._session.undo_stack
        if version is not None and stack.version != version:
            raise ToolError("STALE_CURSOR")  # the document moved since the question (section 5)
        if name in _UNDOING:
            command = stack.top if name == "undo" else stack.next_redo
            if command is not None and not self._is_agent(command):
                raise ToolError("REFUSED", "not_agent_change")
            return self._core.call_tool(name, arguments, client, NO_PROGRESS, CancelToken())
        before = stack.top
        stack.seal()  # the agent's command never merges into the user's (D77)
        try:
            return self._core.call_tool(name, arguments, client, NO_PROGRESS, CancelToken(), answer)
        finally:
            stack.seal()  # and the user's next command never merges into it
            self._remember(before)

    def _is_agent(self, command: Command) -> bool:
        return any(item is command for item in self._agent_commands)

    def _remember(self, before: Command | None) -> None:
        """Record the command this call pushed, if it pushed one. A merge into the agent's own
        command leaves the top unchanged, so it needs no record."""
        stack = self._session.undo_stack
        top = stack.top
        if top is None or top is before or self._is_agent(top):
            return
        self._agent_commands = [c for c in self._agent_commands if stack.holds(c)]
        self._agent_commands.append(top)
