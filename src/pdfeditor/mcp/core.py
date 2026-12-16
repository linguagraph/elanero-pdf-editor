"""The request pipeline of the MCP server, with no SDK types (design m1.md 2.2 to 2.4, 2.14).

:class:`McpCore` answers ``tools/list`` and runs the steps of ``tools/call`` in the order of design
2.3. Every call runs on one engine worker thread: MuPDF is not thread-safe, and a host may pipeline
calls. ``sdk.py`` is the only module that speaks the protocol; this one sees :class:`ClientInfo`.
"""

from __future__ import annotations

import importlib
import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

import jsonschema

from pdfeditor.core import engine_lock
from pdfeditor.core.jobs import CancelToken
from pdfeditor.mcp.activity import clean_client
from pdfeditor.mcp.catalogue import TOOLS, ClientNeed, ToolDef
from pdfeditor.mcp.errors import (
    INVALID_PARAMS,
    MISSING_CLIENT_CAPABILITY,
    ProtocolFault,
    ToolError,
    map_exception,
)
from pdfeditor.mcp.handles import HandleTable
from pdfeditor.mcp.paths import FilePolicy

if TYPE_CHECKING:
    from pdfeditor.mcp import ServerConfig
    from pdfeditor.mcp.live.relay import LiveRelay

log = logging.getLogger(__name__)

# Collecting garbage under the engine lock costs tens of milliseconds on a big document, so it
# runs at most once a second, not after every call (D16).
_GC_INTERVAL = 1.0
_NO_ARGUMENTS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class ClientInfo:
    """What core needs to know about the caller. The SDK adapter fills it from the session."""

    elicitation_form: bool = False
    protocol_version: str = ""
    client_name: str | None = None  # the host's clientInfo.name, cleaned before it is logged (D71)


class ProgressSink:
    """Receives progress for a long tool. M1.1 reports nothing; M1.8a forwards it to the client."""

    def progress(self, done: float, total: float | None) -> None:
        pass


NO_PROGRESS = ProgressSink()


@dataclass(frozen=True, slots=True)
class Answer:
    """The client's answer to a confirmation request, with the state the request carried (D1).

    ``state`` is the signed token the request was sent with, echoed back unchanged; None when the
    retry carried none. A request is answered at most once: the state binds it to one tool,
    handle, undo version and target (D23).
    """

    state: str | None
    accepted: bool


class NeedConfirmation(Exception):
    """A tool must ask the user before it runs (D1). The SDK adapter asks through the host and
    retries the call with an :class:`Answer`; nothing has changed when this is raised."""

    def __init__(self, message: str, token: str) -> None:
        super().__init__(message)
        self.message = message
        self.token = token


class LiveConfirm(Protocol):
    """The window's side of a live ticket (D82, D97): it shows the question and reports the answer.

    The host calls ``ask`` on a ticket thread of its own: never the GUI thread, never the engine
    worker, and never while it holds the ticket lock. ``ask`` returns at once and returns a closer.
    The window calls ``answer(True)`` or ``answer(False)`` from its GUI thread, or never. The host
    calls the closer, on whichever thread closes the ticket (a cancel frame's reader, Stop on the
    GUI thread, or the ticket thread), outside the ticket lock, so the window must marshal its own
    widget work onto its GUI thread. Neither call may block on the engine."""

    def ask(
        self, tool: str, arguments: Mapping[str, Any], answer: Callable[[bool], None]
    ) -> Callable[[], None]: ...


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    structured: Mapping[str, Any]
    text: str
    image: tuple[bytes, str] | None = None  # (data, media type), for render_page (M1.3a)


@dataclass(frozen=True, slots=True)
class CallContext:
    tool: ToolDef  # the definition the call was matched to (an action tool reads its action)
    arguments: Mapping[str, Any]
    client: ClientInfo
    sink: ProgressSink
    token: CancelToken
    core: McpCore  # the file policy and the handle table live here
    answer: Answer | None = None  # set on the retry of a confirmation (D1)


Handler = Callable[[CallContext], ToolOutcome]


@cache
def _resolve(dotted: str) -> Handler:
    """Import a handler named "package.module:function". Lazy, so an unused tool costs nothing."""
    module_name, _, attribute = dotted.partition(":")
    handler: Handler = getattr(importlib.import_module(module_name), attribute)
    return handler


def _pointer(path: Iterable[object]) -> str:
    """A JSON pointer (RFC 6901) to where the arguments failed the schema, for example ``/pages/3``.

    Only schema names and array indices reach here, never values the client chose.
    """
    return "/" + "/".join(str(part).replace("~", "~0").replace("/", "~1") for part in path)


def _describe(tool: ToolDef) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": tool.name,
        "title": tool.title,
        "description": tool.description,
        "inputSchema": dict(tool.input_schema) if tool.input_schema is not None else _NO_ARGUMENTS,
        "annotations": {
            "title": tool.title,
            "readOnlyHint": tool.annotations.read_only,
            "destructiveHint": tool.annotations.destructive,
            "idempotentHint": tool.annotations.idempotent,
            "openWorldHint": False,
        },
    }
    if tool.output_schema is not None:
        entry["outputSchema"] = dict(tool.output_schema)
    return entry


class McpCore:
    """The tool table, the capability gate, argument validation and the engine worker."""

    def __init__(
        self,
        config: ServerConfig,
        tools: Sequence[ToolDef] | None = None,
        visible: Callable[[ToolDef], bool] | None = None,
    ) -> None:
        self.config = config
        # A tool the engine or platform cannot run is hidden as if unknown (D8, D31).
        self._visible = visible or (lambda _tool: True)
        by_name: dict[str, ToolDef] = {}
        if tools is None:  # the real catalogue (D29, D30): lifecycle and read tools, then actions
            from pdfeditor.mcp.tools import action_tools  # tools.py imports this module (a cycle)

            tools = (*TOOLS, *action_tools())
        for tool in tools:
            if tool.name in by_name:
                raise ValueError(f"duplicate tool name: {tool.name}")
            by_name[tool.name] = tool
        self._tools = dict(sorted(by_name.items()))
        self.policy = FilePolicy(config.allowed_dirs, config.overwrite_dirs)
        self.handles = HandleTable(config, self.policy)
        self._validators: dict[str, Any] = {
            name: jsonschema.Draft202012Validator(
                dict(tool.input_schema) if tool.input_schema is not None else _NO_ARGUMENTS
            )
            for name, tool in self._tools.items()
        }
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-engine")
        self._last_collect = float("-inf")
        self._running: str | None = None
        self._relay: LiveRelay | None = None  # the agent's live document, if open (M4.3c)

    def running_tool(self) -> str | None:
        """The tool whose handler is running, or None. The shutdown deadline reads it (m3 2.3)."""
        return self._running

    @property
    def live(self) -> LiveRelay | None:
        return self._relay

    def attach_live(self, relay: LiveRelay) -> None:
        """Route the live handle's calls to ``relay`` (design 4.2). Set by open_live_document."""
        self._relay = relay

    def list_tools(self) -> list[dict[str, Any]]:
        """Every tool, sorted by name, so two servers built alike answer with identical bytes."""
        return [_describe(tool) for tool in self._tools.values() if self._visible(tool)]

    def submit(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        client: ClientInfo,
        sink: ProgressSink,
        token: CancelToken,
        answer: Answer | None = None,
    ) -> Future[ToolOutcome]:
        """Run :meth:`call_tool` on the engine worker. The SDK adapter awaits the future. A call on
        the live handle goes to the relay's own thread instead, so a wait on the user never blocks
        file tools (design 4.2)."""
        relay = self._relay
        if (
            relay is not None
            and isinstance(arguments, Mapping)
            and arguments.get("doc") == relay.handle
        ):
            return relay.submit(name, arguments, client, token)
        return self._worker.submit(self._run, name, arguments, client, sink, token, answer)

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        client: ClientInfo,
        sink: ProgressSink,
        token: CancelToken,
        answer: Answer | None = None,
    ) -> ToolOutcome:
        """The ``tools/call`` pipeline (design 2.3). Runs on the worker thread.

        Raises :class:`ProtocolFault` for steps 1 and 2 (JSON-RPC) and :class:`ToolError` for
        the rest (a tool error result). The handler runs only when every earlier step passed.
        :class:`NeedConfirmation` is raised by a handler that must ask first (step 6).
        """
        self.handles.sweep()  # idle clean documents expire before any call (design 2.7)
        try:
            tool, args = self.admit(name, arguments, client)  # steps 1 to 3
            # A call cancelled while it waited for the worker, or before its handler began, never
            # starts: an action would otherwise change the document with no response (design 2.13).
            token.check()
            context = CallContext(tool, args, client, sink, token, self, answer)
            self._running = tool.name
            try:
                outcome = _resolve(tool.handler)(context)  # step 7
            finally:
                self._running = None
        except (NeedConfirmation, ProtocolFault):
            raise  # answers for the SDK adapter, not tool errors (D1)
        except Exception as exc:
            error = map_exception(exc)  # a ToolError comes back unchanged
            log.info("tool %s: %s", name, error.code)
            if error is exc:
                raise
            raise error from exc
        log.info("tool %s: ok", name)
        return outcome

    def admit(
        self, name: str, arguments: Mapping[str, Any] | None, client: ClientInfo
    ) -> tuple[ToolDef, dict[str, Any]]:
        """Steps 1 to 3 of design 2.3: the tool exists, the client may use it, the arguments are
        valid. It touches no handle, so the live relay can run it off the engine worker."""
        tool = self._tools.get(name)
        if tool is None or not self._visible(tool):  # step 1: malformed params, not a tool error
            raise ProtocolFault(INVALID_PARAMS, f"Unknown tool: {name}")
        if ClientNeed.ELICITATION_FORM in tool.client_needs and not client.elicitation_form:
            raise ProtocolFault(  # step 2: refused before any argument is read (D1)
                MISSING_CLIENT_CAPABILITY,
                "The client must declare form elicitation for this tool.",
                {"requiredCapabilities": {"elicitation": {"form": {}}}},
            )
        args = dict(arguments or {})
        self._validate(tool, args)  # step 3
        return tool, args

    def close(self) -> None:
        """Stop the worker after the running call, then collect garbage under the lock."""
        if self._relay is not None:
            self._relay.close()
        self._worker.shutdown(wait=True, cancel_futures=True)
        self.handles.close_all()
        if self.config.activity is not None:
            self.config.activity.close()
        engine_lock.collect()

    def submit_work(self, work: Callable[[], _T]) -> Future[_T]:
        """Run ``work`` on the engine worker, with the same collection as a tool call. Resource
        reads (design 2.12) use it, so they never touch the engine from another thread."""
        return self._worker.submit(self._collected, work)

    def _run(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        client: ClientInfo,
        sink: ProgressSink,
        token: CancelToken,
        answer: Answer | None,
    ) -> ToolOutcome:
        started = time.monotonic()
        tool = self._tools.get(name)
        logged_tool = tool.name if tool is not None and self._visible(tool) else "unknown"
        file_name = self._doc_file(arguments)  # before the call: a close removes the handle
        result = "INTERNAL"
        outcome: ToolOutcome | None = None
        try:
            outcome = self._collected(
                lambda: self.call_tool(name, arguments, client, sink, token, answer)
            )
        except ProtocolFault as fault:
            result = f"protocol:{fault.code}"
            raise
        except NeedConfirmation:
            result = "input_required"
            raise
        except ToolError as error:
            result = "cancelled" if error.code == "CANCELLED" else error.code
            raise
        else:
            result = "ok"
            return outcome
        finally:
            if self.config.activity is not None:
                # open_document names its new handle only in its outcome.
                file_name = file_name or self._doc_file(outcome.structured if outcome else None)
                self.config.activity.record(
                    tool=logged_tool,
                    file=file_name,
                    result=result,
                    ms=int((time.monotonic() - started) * 1000),
                    client=clean_client(client.client_name),
                )

    def _doc_file(self, mapping: Mapping[str, Any] | None) -> str | None:
        """The file name (last segment only) of the open document a ``doc`` value names."""
        handle = mapping.get("doc") if mapping is not None else None
        for entry in self.handles.entries():
            if entry.handle == handle:
                return entry.source.name
        return None

    def _collected(self, work: Callable[[], _T]) -> _T:
        try:
            return work()
        finally:
            now = time.monotonic()
            if now - self._last_collect >= _GC_INTERVAL:
                engine_lock.collect()
                self._last_collect = now

    def _validate(self, tool: ToolDef, args: dict[str, Any]) -> None:
        failure = next(iter(self._validators[tool.name].iter_errors(args)), None)
        if failure is not None:
            raise ToolError("INVALID_ARGS", _pointer(failure.absolute_path))
