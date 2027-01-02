"""Create new blank documents (headless)."""

from __future__ import annotations

from pdfeditor.engine.base import Document, Engine
from pdfeditor.model.page_size import PageSize

# Bounds the memory one new document can ask for (the MCP create call, issue #1123, uses it too).
MAX_NEW_PAGES = 100


class NotSupported(ValueError):
    """The engine in use can't add pages, so it can't make a blank document."""


def create_blank(engine: Engine, size: PageSize, pages: int = 1) -> Document:
    """A new document with ``pages`` blank pages of ``size``, in memory and not yet saved.

    At least one page is needed: a document with no pages can't be saved. The caller owns the
    returned document and closes it if it is not used. No lock is taken here: the document is
    new and not yet shared, and callers that share it hold the engine lock as for every call.
    """
    if not engine.capabilities.page_ops:
        raise NotSupported("this engine can't add pages, so it can't create a blank document")
    if not 1 <= pages <= MAX_NEW_PAGES:
        raise ValueError(f"a new document has 1 to {MAX_NEW_PAGES} pages")
    size.check()
    doc = engine.new_document()
    try:
        for index in range(pages):
            doc.insert_blank_page(index, size.width, size.height)
    except BaseException:
        doc.close()
        raise
    return doc
