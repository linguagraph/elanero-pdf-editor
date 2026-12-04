"""The long service tools: OCR of an open document, and an optimized copy written to a file
(design m1.md 2.13, M1.8a).

Both run as a :class:`~pdfeditor.mcp.jobs.JobRun`: progress is forwarded to the client, and a
cancel stops the work at its next step. A cancelled OCR leaves the document as it was (its result
is applied only at the end), and a cancelled optimize never reaches the write, so no temp file is
left behind.
"""

from __future__ import annotations

from pathlib import Path

from pdfeditor.core.commands import SnapshotCommand
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.safe_output import replaced_atomically
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp.core import CallContext, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.jobs import JobRun
from pdfeditor.mcp.save import _guard_signed, _replace_gate
from pdfeditor.services import ocr, optimize

OCR_LABEL = "Recognize Text"  # the same undo label the desktop uses


def ocr_document(ctx: CallContext) -> ToolOutcome:
    """Recognize text on pages that have none and add it as an undoable change (D18).

    Only languages whose data is already installed are used: nothing is downloaded. A signed
    document is refused, since the change would invalidate its signatures (as redaction does).
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    _guard_signed(entry, rewrite=True)
    installed = ocr.installed_languages()
    languages = tuple(ctx.arguments["languages"])
    if not languages or any(code not in installed for code in languages):
        raise ToolError("INVALID_ARGS", "language_not_installed")
    with session.lock:
        count = session.document.info().page_count
    pages = (
        list(range(count)) if ctx.arguments.get("pages") is None else list(ctx.arguments["pages"])
    )
    if any(index >= count for index in pages):
        raise ToolError("INVALID_ARGS", "page_out_of_range")

    run = JobRun(ctx.token, ctx.sink, OCR_LABEL)
    job = run.job
    with run.task(session, OCR_LABEL):
        # The lock is taken per page inside recognize, so other engine work can run between them.
        result = ocr.recognize(
            session.document,
            pages,
            ocr.OcrOptions(languages=languages),
            job.token,
            job.progress,
            session.lock,
            status=job.status,
        )
    job.token.check()  # a cancel that arrived while the last page ran: leave the document alone
    if result.changed_pages and not session.execute(
        SnapshotCommand(OCR_LABEL, lambda doc: ocr.apply(doc, result), session.snapshots)
    ):
        raise ToolError("BUSY")
    recognized = len(result.layers)
    structured = {
        "label": OCR_LABEL,
        "executed": bool(result.changed_pages),
        "pages_recognized": recognized,
        "pages_skipped": len(set(result.skipped) - set(result.plans)),
        "pages_made_editable": len(set(result.plans) - set(result.layers)),
        "changed_pages": result.changed_pages,
    }
    return ToolOutcome(structured, text=f"Recognized text on {recognized} page(s).")


def optimize_to_file(ctx: CallContext) -> ToolOutcome:
    """Write an optimized copy of the document (the open document is not changed).

    The bytes are reopened and checked for the same page count before the atomic swap (M1.2's
    policy for the target; a replace is confirmed through the host, D1). A signed input comes out
    without its signatures, and the result says so.
    """
    entry = ctx.core.handles.get(ctx.arguments["doc"])
    session = entry.session
    target = ctx.core.policy.resolve_write(ctx.arguments["out_path"], suffixes=(".pdf",))
    if target.exists:
        _replace_gate(ctx, entry, target.path)  # asks the user before any work (D1)
    preset = optimize.preset(ctx.arguments["preset"])
    run = JobRun(ctx.token, ctx.sink, "Optimize")
    job = run.job
    with session.lock:
        info = session.document.info()
        signed, pages = info.has_signatures, info.page_count
        result = optimize.reduce_size(
            session.document, preset.options, token=job.token, progress=job.progress
        )
        job.token.check()  # nothing is written once a cancel has arrived
        with replaced_atomically(target.path) as temp:
            temp.write_bytes(result.data)
            _verify_pages(temp, pages)
    structured = {
        "file_name": target.path.name,
        "preset": preset.key,
        "before": result.before,
        "after": result.after,
        "saved": result.saved,
        "signatures_kept": not signed,
        "notes": result.notes,
    }
    return ToolOutcome(structured, text=f"Wrote {target.path.name}.")


def _verify_pages(path: Path, pages: int) -> None:
    """Reopen the written bytes with the engine: a file that does not open, or has other pages,
    is never swapped in. The caller holds the engine lock."""
    with ENGINE_LOCK:
        document = get_engine(DEFAULT_ENGINE).open(path, None)
        try:
            written = document.info().page_count
        finally:
            document.close()
    if written != pages:
        raise ToolError("SAVE_FAILED")
