"""The lifecycle tools: open, close and list documents (design m1.md 2.5, 2.7, 2.10).

Handlers are named by dotted path in the catalogue and resolved on the first call. Each receives the
:class:`~pdfeditor.mcp.core.CallContext`, whose ``core`` owns the handle table.
"""

from __future__ import annotations

from pdfeditor.mcp.core import CallContext, ToolOutcome

TITLE_LIMIT = 1024  # characters; a longer title is cut and title_truncated is set


def open_document(ctx: CallContext) -> ToolOutcome:
    entry = ctx.core.handles.open(ctx.arguments["path"])
    with entry.session.lock:  # live, so a reopen after edits reports the current state
        info = entry.session.document.info()
        title = entry.session.document.metadata().title
    structured = {
        "doc": entry.handle,
        "file_name": entry.source.name,
        "pages": info.page_count,
        "title": title[:TITLE_LIMIT],  # document content: labelled untrusted in M1.3a
        "title_truncated": len(title) > TITLE_LIMIT,
        "encrypted": False,
        "has_forms": info.has_forms,
        "has_signatures": info.has_signatures,
    }
    return ToolOutcome(structured, text=f"Opened {entry.source.name}.")


def close_document(ctx: CallContext) -> ToolOutcome:
    ctx.core.handles.close(ctx.arguments["doc"], discard=ctx.arguments.get("discard", False))
    return ToolOutcome({"closed": True}, text="Closed.")


def list_documents(ctx: CallContext) -> ToolOutcome:
    documents = []
    for entry in ctx.core.handles.entries():
        with entry.session.lock:  # the page count after any edit, not the count at open
            pages = entry.session.document.page_count
        documents.append(
            {
                "doc": entry.handle,
                "file_name": entry.source.name,
                "pages": pages,
                "dirty": entry.unsaved,
            }
        )
    return ToolOutcome({"documents": documents}, text=f"{len(documents)} open.")
