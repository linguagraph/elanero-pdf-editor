"""The lifecycle tools: open, close and list documents (design m1.md 2.5, 2.7, 2.10).

Handlers are named by dotted path in the catalogue and resolved on the first call. Each receives the
:class:`~pdfeditor.mcp.core.CallContext`, whose ``core`` owns the handle table.
"""

from __future__ import annotations

from pdfeditor.mcp.core import CallContext, ToolOutcome


def open_document(ctx: CallContext) -> ToolOutcome:
    entry = ctx.core.handles.open(ctx.arguments["path"])
    info = entry.info
    structured = {
        "doc": entry.handle,
        "file_name": entry.source.name,
        "pages": info.page_count,
        "title": entry.title,  # document content: labelled untrusted in M1.3a
        "encrypted": False,
        "has_forms": info.has_forms,
        "has_signatures": info.has_signatures,
    }
    return ToolOutcome(structured, text=f"Opened {entry.source.name}.")


def close_document(ctx: CallContext) -> ToolOutcome:
    ctx.core.handles.close(ctx.arguments["doc"], discard=ctx.arguments.get("discard", False))
    return ToolOutcome({"closed": True}, text="Closed.")


def list_documents(ctx: CallContext) -> ToolOutcome:
    documents = [
        {
            "doc": entry.handle,
            "file_name": entry.source.name,
            "pages": entry.info.page_count,
            "dirty": entry.unsaved,
        }
        for entry in ctx.core.handles.entries()
    ]
    return ToolOutcome({"documents": documents}, text=f"{len(documents)} open.")
