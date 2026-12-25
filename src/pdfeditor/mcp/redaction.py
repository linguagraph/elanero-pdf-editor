"""Redaction safety: the leak report of ``redaction_apply`` (design m1.md 2.11, M1.7).

The apply runs the existing redaction action (``actions/redaction.py``), which burns the marks and
re-reads the text under them. This module adds what an agent needs to act on that: the report in
``structuredContent``, a tool error when text is still readable, and the command that a later save
must not go past (``save.py``'s ``_guard_leak``).
"""

from __future__ import annotations

from pdfeditor.mcp.core import CallContext, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.save import _guard_signed
from pdfeditor.mcp.tools import run_action


def apply(ctx: CallContext) -> ToolOutcome:
    """Apply the marks, then report what is left under them.

    A signed document is refused before anything changes: an apply always needs a full rewrite,
    which would drop the signatures (M1.5 review). A leak keeps the change, so it can be undone,
    and the error carries the report.
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    _guard_signed(entry, rewrite=True)
    outcome = run_action(ctx)  # decode, run under the engine lock, plain result (M1.4c)
    value = dict(outcome.structured["value"])
    # A page whose text was too large to read is not verified, so the apply is not ok either:
    # nothing under its marks was checked, and "no text is left" would be false (issue #1026).
    report = {**value, "ok": not value["leaks"] and not value["text_unchecked"]}
    session = entry.session
    with session.lock:
        # The apply is the command on top of the stack: it was just executed (session.lock).
        entry.leak_command = None if report["ok"] else session.undo_stack.top
    if not report["ok"] and not value["leaks"]:
        # Nothing readable was found, only unchecked pages: say so, not "text left behind".
        raise ToolError("FILE_TOO_LARGE", "page_text_too_large", data={"leak_report": report})
    if not report["ok"]:
        raise ToolError("LEAK_DETECTED", data={"leak_report": report})
    return ToolOutcome(
        {
            "label": outcome.structured["label"],
            "executed": outcome.structured["executed"],
            "leak_report": report,
        },
        text=f"{outcome.structured['label']}. No text is left under the marks.",
    )
