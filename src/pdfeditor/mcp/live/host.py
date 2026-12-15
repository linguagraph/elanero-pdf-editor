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

import logging
import secrets
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import replace
from typing import Any

from pdfeditor.core.commands.base import Command
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.jobs import CancelToken
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp.catalogue import TOOLS, ToolDef, visible
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore, NeedConfirmation, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.tools import action_tools

log = logging.getLogger(__name__)

_DETACH = "close_document"  # ends the agent's share instead of closing the window's document
_UNDOING = frozenset({"undo", "redo"})
# D92: the calls that need the user's click (D82). Until M4.4 asks in the window, a live handle
# is refused them before the engine lock, so nothing changes. M4.4 deletes this set and the
# NeedConfirmation mapping in _run, and asks instead.
_NEEDS_CONFIRM = frozenset({"redaction_apply", "pages_delete", "save"})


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
    return not tool.long and "doc" in props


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
        self._core.handles.adopt(session, session.path.resolve(), self._table_handle)

    @property
    def ended(self) -> bool:
        return self._ended

    def list_tools(self) -> list[dict[str, Any]]:
        """The tools a live handle may use, sorted by name."""
        return self._core.list_tools()

    def call(
        self, name: str, arguments: Mapping[str, Any] | None, client: ClientInfo | None = None
    ) -> Future[ToolOutcome]:
        """Queue one relayed call on the worker. The future fails with :class:`LiveEnded` once
        Stop has been pressed, and with :class:`ToolError` as the pipeline would."""
        args = dict(arguments or {})
        info = client or ClientInfo()
        return self._core.submit_work(lambda: self._run(name, args, info))

    def stop(self) -> None:
        """Stop sharing (D80). Later and queued calls get :class:`LiveEnded`; the handle is
        released on the worker after any call already running. Never blocks, so the GUI can
        call it. A second call does nothing."""
        if self._ended:
            return
        self._ended = True
        self._core.submit_work(self._release)

    def close(self) -> None:
        """Stop, then wait for the worker (the process is ending). The window's session stays
        open: the host never closes it."""
        self._ended = True
        self._core.close()

    # -- worker -----------------------------------------------------------------------------
    def _release(self) -> None:
        self._core.handles.release(self._table_handle)

    def _run(self, name: str, arguments: dict[str, Any], client: ClientInfo) -> ToolOutcome:
        if self._ended:
            raise LiveEnded()
        if name in _NEEDS_CONFIRM:  # D92: refused before the lock, nothing is read or changed
            raise ToolError("NOT_SUPPORTED", "needs_confirmation")  # before the filter: a long tool
        tool = self._tools.get(name)
        if tool is not None and not live_tool(tool):
            raise ToolError("NOT_SUPPORTED", "live")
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
                return self._locked(name, arguments, client)
            except NeedConfirmation:  # D92: the same refusal as the gate, with nothing written
                raise ToolError("NOT_SUPPORTED", "needs_confirmation") from None

    def _locked(self, name: str, arguments: dict[str, Any], client: ClientInfo) -> ToolOutcome:
        stack = self._session.undo_stack
        if name in _UNDOING:
            command = stack.top if name == "undo" else stack.next_redo
            if command is not None and not self._is_agent(command):
                raise ToolError("REFUSED", "not_agent_change")
            return self._core.call_tool(name, arguments, client, NO_PROGRESS, CancelToken())
        before = stack.top
        stack.seal()  # the agent's command never merges into the user's (D77)
        try:
            return self._core.call_tool(name, arguments, client, NO_PROGRESS, CancelToken())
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
