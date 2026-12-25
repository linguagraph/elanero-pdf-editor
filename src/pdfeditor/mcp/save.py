"""Undo, redo and saving (design m1.md 2.10, D1, D17, D24).

Undo and redo run the session's own undo stack, so they are the Commands the desktop runs and
nothing is changed outside one. Saving never flattens forms or signatures: a signed document saved
over its own file is updated incrementally, and a copy keeps the signatures when it can. Replacing
an existing file is asked of the user through the host first (D1), in :func:`_replace_gate`.
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Literal

from pdfeditor.core.safe_output import replaced_atomically
from pdfeditor.engine.base import SaveError
from pdfeditor.mcp import cursor
from pdfeditor.mcp.core import CallContext, NeedConfirmation, ToolOutcome
from pdfeditor.mcp.errors import MISSING_CLIENT_CAPABILITY, ProtocolFault, ToolError
from pdfeditor.mcp.handles import Entry

_NEEDS_ELICITATION = "The client must declare form elicitation for this tool."
_REQUIRED_CAPABILITIES: dict[str, Any] = {"requiredCapabilities": {"elicitation": {"form": {}}}}
# A question's nonce is good for one answer, within this many seconds (D23). The table is bounded.
CONFIRM_TTL = 300.0
_CONFIRM_MAX = 256
_pending: dict[str, float] = {}  # nonce -> monotonic deadline, for questions not yet answered
_pending_lock = threading.Lock()


def undo(ctx: CallContext) -> ToolOutcome:
    return _history(ctx, undo=True)


def redo(ctx: CallContext) -> ToolOutcome:
    return _history(ctx, undo=False)


def _history(ctx: CallContext, *, undo: bool) -> ToolOutcome:
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    with session.lock:
        if session.busy:  # a background task makes the document read-only (session.busy)
            raise ToolError("BUSY")
        done = session.undo() if undo else session.redo()
        stack = session.undo_stack
        labels = {"undo_label": stack.undo_label, "redo_label": stack.redo_label}
    if undo:
        text = "Undone." if done else "Nothing to undo."
    else:
        text = "Redone." if done else "Nothing to redo."
    return ToolOutcome({"done": done, **labels}, text=text)


def save_as(ctx: CallContext) -> ToolOutcome:
    """Save a copy (D24): the handle stays on its source. A new file needs no confirmation."""
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    _guard_leak(entry)
    target = ctx.core.policy.resolve_write(ctx.arguments["path"], suffixes=(".pdf",))
    if target.exists:
        _replace_gate(ctx, entry, target.path)
    _guard_signed(entry)
    if os.path.normcase(str(target.path)) == os.path.normcase(str(entry.source)):
        incremental, kept = _save_source(entry)
    else:
        incremental, kept = _write_copy(entry, target.path)
    structured = {
        "file_name": target.path.name,
        "incremental": incremental,
        "signatures_kept": kept,
    }
    return ToolOutcome(structured, text=f"Saved a copy as {target.path.name}.")


def save(ctx: CallContext) -> ToolOutcome:
    """Save over the source. Only in an overwrite folder, and only after the user's answer (D1)."""
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    # D81: the live host's own handle may save over its own source, which the window's click
    # answers. A path the agent names never skips the folder policy.
    if not entry.adopted and not ctx.core.policy.may_overwrite(entry.source):
        raise ToolError("OVERWRITE_NOT_ALLOWED")
    _guard_leak(entry)
    _guard_signed(entry)
    _replace_gate(ctx, entry, entry.source)
    incremental, kept = _save_source(entry)
    structured = {
        "file_name": entry.source.name,
        "incremental": incremental,
        "signatures_kept": kept,
    }
    return ToolOutcome(structured, text=f"Saved {entry.source.name}.")


def _replace_gate(
    ctx: CallContext, entry: Entry | None, target: Path, question: str | None = None
) -> None:
    """Replacing an existing file needs the user's answer through the host (D1, design 2.4).

    The first call raises :class:`NeedConfirmation` with a signed state: the SDK adapter asks and
    retries with an answer. The retry must echo that state for this same tool, handle, undo
    version and target, or it is declined; a version that moved on since the question is stale.
    A tool with no open document (merge_files writes a new file) passes None: its handle and
    version are empty, and the state still binds the tool and the target. ``question`` overrides
    the default text, which asks about the edited document; a tool that exports writes no edited
    document, so it passes its own wording.
    """
    if not ctx.client.elicitation_form:
        raise ProtocolFault(MISSING_CLIENT_CAPABILITY, _NEEDS_ELICITATION, _REQUIRED_CAPABILITIES)
    state = {
        "t": ctx.tool.name,
        "h": entry.handle if entry is not None else "",
        "v": entry.session.undo_stack.version if entry is not None else 0,
        "p": os.path.normcase(str(target)),
    }
    answer = ctx.answer
    if answer is None:
        message = question or f'Replace "{target.name}" with the edited document?'
        raise NeedConfirmation(message, cursor.sign({**state, "n": _issue()}))
    claimed = cursor.verify(answer.state) if answer.state is not None else None
    if claimed is None or any(claimed.get(key) != state[key] for key in ("t", "h", "p")):
        raise ToolError("DECLINED")  # forged, or for another request (D23)
    if not _consume(claimed.get("n")):
        raise ToolError("DECLINED")  # already answered, expired, or never issued: no replay
    if claimed.get("v") != state["v"]:
        raise ToolError("STALE_CURSOR")  # the document changed since the user was asked
    if not answer.accepted:
        raise ToolError("DECLINED")


def _issue() -> str:
    """A new nonce for one question. Expired and excess entries are dropped, oldest first."""
    nonce = secrets.token_hex(16)
    now = time.monotonic()
    with _pending_lock:
        for key in [key for key, due in _pending.items() if due < now]:
            del _pending[key]
        while len(_pending) >= _CONFIRM_MAX:
            del _pending[next(iter(_pending))]
        _pending[nonce] = now + CONFIRM_TTL
    return nonce


def _consume(nonce: object) -> bool:
    """True once for a question still pending; the nonce is spent whatever the answer."""
    if not isinstance(nonce, str):
        return False
    with _pending_lock:
        due = _pending.pop(nonce, None)
    return due is not None and time.monotonic() <= due


def _guard_signed(entry: Entry, *, rewrite: bool = False) -> None:
    """A signed document is never rewritten without its signatures (D17). When a full rewrite
    is needed (redaction, security), refuse before the user is asked, so nothing is replaced.

    ``rewrite`` asks before the change is made: a redaction apply passes it, since it always
    needs a full save (M1.5 review, M1.7). Without it, the check reads the session's own flag."""
    session = entry.session
    with session.lock:
        if (rewrite or session.require_full_save) and session.document.info().has_signatures:
            raise ToolError("SAVE_FAILED", "signature")


def _guard_leak(entry: Entry) -> None:
    """A save is refused while the last redaction apply left text behind (design 2.11). Undoing
    that apply takes its command off the undo stack, which lifts the refusal.

    The check lives here rather than in redaction.py, which imports this module."""
    command = entry.leak_command
    with entry.session.lock:
        if command is not None and entry.session.undo_stack.contains(command):
            raise ToolError("LEAK_UNRESOLVED")


def _write_copy(entry: Entry, target: Path) -> tuple[bool, bool]:
    """Write the document as a new file: verified bytes from the session, then an atomic swap.

    Returns (incremental, signatures kept). The session is not rebound (D24)."""
    session = entry.session
    with session.lock:
        signed = session.document.info().has_signatures
        mode: Literal["in_place", "copy"] = (
            "in_place" if signed and not session.require_full_save else "copy"
        )
        saved = session.save_bytes(mode)  # reopened and checked before it is returned
        try:
            with replaced_atomically(target) as temp:
                temp.write_bytes(saved.data)
        except OSError as exc:
            raise ToolError("SAVE_FAILED") from exc
        entry.saved_version = session.undo_stack.version
    return saved.incremental, saved.incremental


def _save_source(entry: Entry) -> tuple[bool, bool]:
    """Save over the source through the session's own save, which verifies and swaps the file.

    A signed document keeps its signatures only through an incremental update, so one that cannot
    take that update is refused rather than rewritten without its signatures."""
    session = entry.session
    document = session.document
    with session.lock:
        keeps = document.info().has_signatures and not session.require_full_save
        if keeps and not document.can_save_incrementally():
            raise SaveError("this signed document can't be saved in place; save as a copy")
        session.save(entry.source)
        entry.saved_version = session.undo_stack.version
    return keeps, keeps
