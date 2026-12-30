"""Error codes of the MCP server and how an exception becomes one (design m1.md 2.3).

A tool failure is a normal result with ``isError: true``: a fixed English message and
``structuredContent`` of ``{code, reason, retryable}``. The model can read that and correct itself
(D2), so the message never carries a path, document text or a stack trace, and ``reason`` is a
fixed token. A JSON-RPC error is reserved for protocol faults, which :class:`ProtocolFault` carries.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from pdfeditor.actions.base import ActionError
from pdfeditor.core.jobs import Cancelled
from pdfeditor.engine.base import (
    OpenError,
    OutlineSetTooDeep,
    OutlineTooDeep,
    PasswordRequired,
    SaveError,
    TextTooLarge,
    UnsupportedFeature,
)
from pdfeditor.services.assembly import SourceKindError

log = logging.getLogger(__name__)

INVALID_PARAMS = -32602  # JSON-RPC: unknown tool name, malformed request params
MISSING_CLIENT_CAPABILITY = -32021  # the client did not declare a capability the request needs

_MESSAGES: dict[str, str] = {
    "ACTION_ERROR": "The action could not be applied.",
    "REFUSED": "The document refused the change.",
    "BUSY": "A background task is running. Try again shortly.",
    "NOT_SUPPORTED": "This feature is not available for this document.",
    "STALE_OBJECT": "The object changed since it was read. Read it again.",
    "INVALID_ARGS": "The arguments are not valid.",
    "STALE_CURSOR": "The document changed since the cursor was issued. Start again.",
    "UNKNOWN_HANDLE": "The document handle is not open.",
    "PATH_NOT_ALLOWED": "The path is not in an allowed folder.",
    "TARGET_EXISTS": "The target file already exists.",
    "OVERWRITE_NOT_ALLOWED": "Replacing files is not allowed in this folder.",
    "OPEN_FAILED": "The file could not be opened as a PDF.",
    "ENCRYPTED_NOT_SUPPORTED": "Encrypted PDFs are not supported.",
    "FILE_TOO_LARGE": "The file is too large.",
    "TOO_MANY_PAGES": "The document has too many pages for this call.",
    "TOO_MANY_DOCUMENTS": "Too many documents are open with unsaved changes.",
    "RENDER_TOO_LARGE": "The page is too large to render at this resolution.",
    "SAVE_FAILED": "The file could not be saved.",
    "UNSAVED_CHANGES": "The document has unsaved changes. Save it or close with discard.",
    "LEAK_UNRESOLVED": "A redaction left text behind. Undo it before saving.",
    "LEAK_DETECTED": "The redaction left text behind. The change is kept and can be undone.",
    "DECLINED": "The user declined the change.",
    "CANCELLED": "The call was cancelled.",
    "OUT_OF_MEMORY": "The server ran out of memory.",
    "INTERNAL": "The server failed. Details are in the server log.",
    "LIVE_UNAVAILABLE": "No Elanero window is sharing a document with agents.",
    "LIVE_ENDED": "The user stopped sharing the document.",
    "NEEDS_CONFIRMATION": (
        "Confirm in the Elanero window, then call the tool again with the same arguments."
    ),
}

# Codes that tell the model it may succeed later, unchanged.
_RETRYABLE = frozenset({"BUSY", "STALE_OBJECT", "STALE_CURSOR", "CANCELLED", "NEEDS_CONFIRMATION"})

ALL_CODES: frozenset[str] = frozenset(_MESSAGES)

# Codes M1.2 to M1.8 and M4.3c raise. With M1.1's codes they make ALL_CODES (a test checks the
# split).
RESERVED: frozenset[str] = frozenset(
    {
        "STALE_CURSOR",
        "OVERWRITE_NOT_ALLOWED",
        "RENDER_TOO_LARGE",
        "LEAK_UNRESOLVED",
        "LEAK_DETECTED",
        "DECLINED",
        "LIVE_UNAVAILABLE",
        "LIVE_ENDED",
    }
)


class ToolError(Exception):
    """A failure the model can read and act on. It is sent as a tool result, never as JSON-RPC."""

    def __init__(
        self, code: str, reason: str | None = None, data: Mapping[str, Any] | None = None
    ) -> None:
        if code not in ALL_CODES:
            raise ValueError(f"unknown error code: {code}")  # a programming error, not input
        super().__init__(code)
        self.code = code
        self.reason = reason
        self.retryable = code in _RETRYABLE
        # Extra structured fields the model needs, such as the leak report (design 2.11).
        self.data: dict[str, Any] = dict(data or {})

    @property
    def message(self) -> str:
        return _MESSAGES[self.code]

    def structured(self) -> dict[str, Any]:
        return {**self.data, "code": self.code, "reason": self.reason, "retryable": self.retryable}


class ProtocolFault(Exception):
    """A JSON-RPC error (-32602, -32021): the request itself is wrong, not the tool's answer."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def map_exception(exc: BaseException) -> ToolError:
    """The tool error for an exception raised while a tool ran.

    Unknown exceptions become ``INTERNAL``. Their text can name a path or hold document content, so
    it goes to the log at DEBUG and never to the client.
    """
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, ActionError):
        code = type(exc).code
        return ToolError(code if code in ALL_CODES else "INTERNAL", exc.reason)
    if isinstance(exc, UnsupportedFeature):
        return ToolError("NOT_SUPPORTED")
    # A source whose content is not what its name says (#1054): the file cannot be opened as named.
    if isinstance(exc, SourceKindError):
        return ToolError("OPEN_FAILED", "content_mismatch", {"index": exc.index})
    # SourceLockedError is a PasswordRequired too, so this check comes before OpenError (D21).
    if isinstance(exc, PasswordRequired):
        return ToolError("ENCRYPTED_NOT_SUPPORTED")
    # Refused before MuPDF loads the outline (design m6-followups 2.1). A retry or a copy gets the
    # same refusal, so the reason says so, and the code is not retryable.
    if isinstance(exc, OutlineTooDeep):
        return ToolError("OPEN_FAILED", "outline_too_deep")
    # set_outline refuses an outline the caller sent too deep: bad input, so INVALID_ARGS.
    if isinstance(exc, OutlineSetTooDeep):
        return ToolError("INVALID_ARGS", "outline_too_deep")
    # A page whose text is over the engine's limit (issue #1026): the file is too large for the
    # one page, and a retry gets the same refusal, so the code is not retryable.
    if isinstance(exc, TextTooLarge):
        return ToolError("FILE_TOO_LARGE", "page_text_too_large")
    if isinstance(exc, OpenError):
        return ToolError("OPEN_FAILED")
    if isinstance(exc, SaveError):
        return ToolError("SAVE_FAILED")
    # compile_query and services.pages.PageRangeError raise ValueError for bad user input.
    if isinstance(exc, ValueError):
        return ToolError("INVALID_ARGS")
    if isinstance(exc, Cancelled):
        return ToolError("CANCELLED")
    if isinstance(exc, MemoryError):
        return ToolError("OUT_OF_MEMORY")
    log.error("tool failed with an unexpected %s", type(exc).__name__)
    log.debug("unexpected tool failure", exc_info=exc)
    return ToolError("INTERNAL")
