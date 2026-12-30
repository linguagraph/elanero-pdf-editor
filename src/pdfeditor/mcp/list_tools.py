"""The read tools, part 2: annotations, redaction marks, page objects, attachments, form fields and
the signature status (design m1.md 2.9).

Like ``read_tools``, none of these changes the document, each runs its engine calls under the
session lock, and document-derived strings go only into the fields listed in
``catalogue.DOCUMENT_FIELDS``. A result that holds such a field starts its text block with
``UNTRUSTED``. Lists are capped at ``LIST_LIMIT`` entries per call and resume with a cursor.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pdfeditor.mcp.core import CallContext, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.handles import Entry
from pdfeditor.mcp.read_tools import (
    _Budget,
    _document_row,
    _entry,
    _labelled,
    _next,
    _page_window,
    _pages,
    _position,
    _rect,
    _scope,
    _whole_list,
)
from pdfeditor.model.annotations import AnnotationModel, AnnotationType
from pdfeditor.model.objects import ObjectType
from pdfeditor.services.redaction import mark_areas

LIST_LIMIT = 200  # entries per list call (design 2.9)


def _walk[T](
    ctx: CallContext,
    entry: Entry,
    tool: str,
    pages: Callable[[], list[int]],
    fetch: Callable[[int, int, int], list[T]],
) -> tuple[list[T], str | None]:
    """Rows from ``fetch(page, offset, count)`` for each page ``pages()`` gives, at most
    ``LIST_LIMIT`` per call. ``fetch`` returns at most ``count`` rows of that page from ``offset``,
    so a page is read in ranges and a call converts only what it carries.

    The cursor's ``i`` counts into ``pages`` and its ``o`` into that page's rows, so a page that
    holds more rows than one call carries is resumed in the middle (the same walk as search).
    """
    # One version for the whole walk, read before the page list (as search does, design 1003 1.2).
    version = entry.session.undo_stack.version
    listed = pages()
    item, offset = _position(ctx, entry, tool, len(listed), version)
    rows: list[T] = []
    budget = _Budget()
    while item < len(listed) and len(rows) < LIST_LIMIT:
        want = LIST_LIMIT - len(rows)
        with _page_window(ctx, entry, version):  # one lock window per page
            # One row more than this call can carry, to learn whether the page has more rows.
            found = fetch(listed[item], offset, want + 1)
        taken = budget.take(found[:want])
        rows.extend(taken)
        if len(found) > len(taken):  # this page has more rows than this call can carry
            offset += len(taken)
            break
        item, offset = item + 1, 0
    more = item < len(listed)
    cursor_token = _next(tool, entry, item, offset, version, scope=_scope(ctx))
    return rows, (cursor_token if more else None)


def _flat[T](
    ctx: CallContext, entry: Entry, tool: str, rows: list[T], version: int | None = None
) -> tuple[list[T], str | None]:
    """One slice of a list that is not split by page, capped and resumable (as get_outline)."""
    start, _ = _position(ctx, entry, tool, len(rows), version)
    chosen = _Budget().take(rows[start : start + LIST_LIMIT])
    end = start + len(chosen)
    if end >= len(rows):
        return chosen, None
    return chosen, _next(tool, entry, end, version=version, scope=_scope(ctx))


def _with_cursor(structured: dict[str, Any], cursor_token: str | None) -> dict[str, Any]:
    if cursor_token is not None:
        structured["nextCursor"] = cursor_token
    return structured


def _sliced[T](full: Callable[[int], list[T]]) -> Callable[[int, int, int], list[T]]:
    """A page's whole row list (read in one window) as a ranged fetch, for the walks that have no
    engine range to ask for."""

    def fetch(index: int, offset: int, count: int) -> list[T]:
        return full(index)[offset : offset + count]

    return fetch


def list_annotations(ctx: CallContext) -> ToolOutcome:
    entry = _entry(ctx)
    engine_page = entry.session.document.page

    def annotations_on(index: int, offset: int, count: int) -> list[dict[str, Any]]:
        return [
            _annotation_row(a) for a in engine_page(index).annotations(start=offset, limit=count)
        ]

    rows, more = _walk(
        ctx,
        entry,
        "list_annotations",
        lambda: _pages(ctx, entry),
        annotations_on,
    )
    structured = _with_cursor({"annotations": rows}, more)
    text = _labelled(f"[page {r['page'] + 1}] {r['type']}: {r['contents']}" for r in rows)
    return ToolOutcome(structured, text=text)


def _annotation_row(annot: AnnotationModel) -> dict[str, Any]:
    return _document_row(
        {"page": annot.page_index, "type": annot.type.value, "rect": _rect(annot.rect)},
        {"name": annot.name, "contents": annot.contents, "author": annot.author},
    )


def list_redaction_marks(ctx: CallContext) -> ToolOutcome:
    entry = _entry(ctx)
    engine_page = entry.session.document.page

    def marks_on(index: int, offset: int, count: int) -> list[dict[str, Any]]:
        found = engine_page(index).annotations(
            start=offset, limit=count, types=frozenset({AnnotationType.REDACT})
        )
        return [
            _document_row(
                {"page": a.page_index, "rects": [_rect(r) for r in mark_areas(a)]},
                {"name": a.name, "overlay_text": a.overlay_text},
            )
            for a in found
        ]

    rows, more = _walk(ctx, entry, "list_redaction_marks", lambda: _pages(ctx, entry), marks_on)
    structured = _with_cursor({"marks": rows}, more)
    text = _labelled(f"[page {m['page'] + 1}] {m['overlay_text']}" for m in rows)
    return ToolOutcome(structured, text=text)


def list_page_objects(ctx: CallContext) -> ToolOutcome:
    entry = _entry(ctx)
    index: int = ctx.arguments["page"]
    if index >= entry.session.page_count:
        raise ToolError("INVALID_ARGS", "page")
    engine_page = entry.session.document.page

    def objects_on(page: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for obj in engine_page(page).content_objects():
            row: dict[str, Any] = {"key": obj.key, "type": obj.type.value, "bbox": _rect(obj.bbox)}
            if obj.type is ObjectType.TEXT:  # only text carries document words (DOCUMENT_FIELDS)
                row = _document_row(row, {"text": obj.text})
            rows.append(row)
        return rows

    rows, more = _walk(ctx, entry, "list_page_objects", lambda: [index], _sliced(objects_on))
    structured = _with_cursor({"objects": rows}, more)
    text = _labelled(o["text"] for o in rows if "text" in o)
    return ToolOutcome(structured, text=text)


def _attachment_rows(entry: Entry) -> list[Any]:
    with entry.session.lock:
        files = entry.session.document.embedded_files()
    return [
        _document_row({"size": f.size}, {"name": f.name, "file_name": f.filename}) for f in files
    ]


def list_attachments(ctx: CallContext) -> ToolOutcome:
    entry = _entry(ctx)
    rows, version = _whole_list(entry, "list_attachments", lambda: _attachment_rows(entry))
    chosen, more = _flat(ctx, entry, "list_attachments", rows, version)
    structured = _with_cursor({"attachments": chosen}, more)
    text = _labelled(f"{a['name']} ({a['file_name']}, {a['size']} bytes)" for a in chosen)
    return ToolOutcome(structured, text=text)


def list_form_fields(ctx: CallContext) -> ToolOutcome:
    entry = _entry(ctx)
    engine_page = entry.session.document.page

    def fields_on(index: int) -> list[dict[str, Any]]:
        return [
            _document_row(
                {"type": w.type.value, "page": w.page_index, "read_only": w.read_only},
                {"name": w.name, "value": w.value},
            )
            for w in engine_page(index).form_fields()  # read only: no Command, not dirty
        ]

    rows, more = _walk(
        ctx,
        entry,
        "list_form_fields",
        lambda: list(range(entry.session.page_count)),
        _sliced(fields_on),
    )
    structured = _with_cursor({"fields": rows}, more)
    text = _labelled(f"{f['name']} = {f['value']}" for f in rows)
    return ToolOutcome(structured, text=text)


def signature_status(ctx: CallContext) -> ToolOutcome:
    """What the engine knows about signatures and the next save (D10). It reads the document and
    the session's save flag only: it never validates, signs, or opens a key or a certificate."""
    entry = _entry(ctx)
    with entry.session.lock:
        document = entry.session.document
        signed = document.info().has_signatures
        full_save = entry.session.require_full_save
        keeps = signed and not full_save and document.can_save_incrementally()
    structured: dict[str, Any] = {"signed": signed, "next_save_keeps_signatures": keeps}
    if signed and full_save:
        structured["reason"] = "redaction"
    state = "signed" if signed else "not signed"
    keep = "keeps" if keeps else "does not keep"
    return ToolOutcome(
        structured, text=f"The document is {state}; the next save {keep} signatures."
    )
