"""Undo, redo and saving (design m1.md 2.10, D1, D17, D24).

Undo and redo run the session's own undo stack, so they are the Commands the desktop runs and
nothing is changed outside one. Saving never flattens forms or signatures: a signed document saved
over its own file is updated incrementally, and a copy keeps the signatures when it can. Replacing
an existing file is asked of the user through the host first (D1), in :func:`_replace_gate`.
"""

from __future__ import annotations

import os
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
    target = ctx.core.policy.resolve_write(ctx.arguments["path"], suffixes=(".pdf",))
    if target.exists:
        _replace_gate(ctx, entry, target.path)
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
    if not ctx.core.policy.may_overwrite(entry.source):
        raise ToolError("OVERWRITE_NOT_ALLOWED")
    _replace_gate(ctx, entry, entry.source)
    incremental, kept = _save_source(entry)
    structured = {
        "file_name": entry.source.name,
        "incremental": incremental,
        "signatures_kept": kept,
    }
    return ToolOutcome(structured, text=f"Saved {entry.source.name}.")


def _replace_gate(ctx: CallContext, entry: Entry, target: Path) -> None:
    """Replacing an existing file needs the user's answer through the host (D1, design 2.4).

    The first call raises :class:`NeedConfirmation` with a signed state: the SDK adapter asks and
    retries with an answer. The retry must echo that state for this same tool, handle, undo
    version and target, or it is declined; a version that moved on since the question is stale.
    """
    if not ctx.client.elicitation_form:
        raise ProtocolFault(MISSING_CLIENT_CAPABILITY, _NEEDS_ELICITATION, _REQUIRED_CAPABILITIES)
    state = {
        "t": ctx.tool.name,
        "h": entry.handle,
        "v": entry.session.undo_stack.version,
        "p": os.path.normcase(str(target)),
    }
    answer = ctx.answer
    if answer is None:
        message = f'Replace "{target.name}" with the edited document?'
        raise NeedConfirmation(message, cursor.sign(state))
    claimed = cursor.verify(answer.state) if answer.state is not None else None
    if claimed is None or any(claimed.get(key) != state[key] for key in ("t", "h", "p")):
        raise ToolError("DECLINED")  # forged, or for another request (D23)
    if claimed.get("v") != state["v"]:
        raise ToolError("STALE_CURSOR")  # the document changed since the user was asked
    if not answer.accepted:
        raise ToolError("DECLINED")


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
