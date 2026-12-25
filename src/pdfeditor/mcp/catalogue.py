"""The types that describe a tool: name, annotations, client needs and handler (design m1.md 2.5).

The types live here, with two tables. ``TOOLS`` holds the literal definitions of the lifecycle,
read, list, history, save and service tools. ``ALLOWED`` is the allowlist of action tools;
``tools.py`` adds each one's input schema from ``tools.json``, which ``scripts/make_mcp_tools.py``
generates. ``McpCore`` joins the two tables, and ``visible`` hides what the engine or platform
cannot run (D8, D31).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pdfeditor.actions import REGISTRY, requirement_holds


class ClientNeed(Enum):
    """A capability the client must have declared before the request is allowed to run."""

    ELICITATION_FORM = "elicitation.form"


@dataclass(frozen=True, slots=True)
class Annotations:
    """The MCP tool hints. ``openWorldHint`` is always false: no tool reaches the network."""

    read_only: bool
    destructive: bool = False
    idempotent: bool = False


@dataclass(frozen=True, slots=True)
class ToolDef:
    name: str  # [a-z0-9_]+, unique
    title: str
    description: str  # static text, never built from document content
    annotations: Annotations
    handler: str  # "package.module:function", resolved lazily on the first call
    action: str | None = None  # the actions REGISTRY name, for action tools
    requires: tuple[str, ...] = ()  # capability flags a non-action tool needs, e.g. "ocr"
    client_needs: frozenset[ClientNeed] = frozenset()
    path_fields: Mapping[str, str] = field(default_factory=dict)  # bytes field -> "<name>_path"
    fixed_fields: Mapping[str, object] = field(default_factory=dict)  # values the server sets
    input_schema: Mapping[str, Any] | None = None  # literal, for non-action tools only
    output_schema: Mapping[str, Any] | None = None
    long: bool = False


_PATH: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 1024,
    "description": "Absolute path to a PDF inside an allowed folder. Folders are set by the host.",
}
_DOC: dict[str, Any] = {
    "type": "string",
    "pattern": "^(doc|live)_[A-Za-z0-9_-]+$",
    "description": "The doc handle that open_document or open_live_document returned.",
}
_NO_ARGUMENTS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
_PAGES: dict[str, Any] = {
    "type": "array",
    "items": {"type": "integer", "minimum": 0},
    "maxItems": 200,
    "description": "0-based page indices, read in this order. Omit for every page.",
}
_CURSOR: dict[str, Any] = {
    "type": "string",
    "minLength": 1,
    "maxLength": 4096,
    "description": "The nextCursor of the previous call, with the same other arguments.",
}


def _read_schema(*, pages: bool = False, cursor_only: bool = False) -> dict[str, Any]:
    """The schema of a read tool: the handle, then the paging arguments it takes."""
    properties: dict[str, Any] = {"doc": _DOC}
    if pages:
        properties["pages"] = _PAGES
    if pages or cursor_only:
        properties["cursor"] = _CURSOR
    return {
        "type": "object",
        "properties": properties,
        "required": ["doc"],
        "additionalProperties": False,
    }


# The most OCR languages one call may name. The schema and the handler both use it.
MAX_OCR_LANGUAGES = 4
# The most sources one merge_files call takes (design 2.13, D26).
MAX_MERGE_SOURCES = 100

# Fields that hold text from the document, not from the server (design 2.9). A result puts them
# only here, and its text block starts with ``read_tools.UNTRUSTED``. A dotted name covers the
# fields below it; ``[]`` marks a list. The test in test_untrusted walks every result against this.
# Added to the descriptions of the tools whose rows can carry a cut string (design m1.md 2.9).
CUT_NOTE = (
    " A string over 1,024 characters is cut, and its field is named in truncated: that is not the"
    " full value, so do not write it back as if it were."
)

DOCUMENT_FIELDS: frozenset[str] = frozenset(
    {
        "title",  # open_document
        "document_text",
        "document_metadata",
        "pages[].label",
        "hits[].text",
        "hits[].context",
        "outline[].title",
        "annotations[].name",
        "annotations[].contents",
        "annotations[].author",
        "marks[].name",
        "attachments[].name",
        "attachments[].file_name",
        "files[]",  # split_document: output names from outline titles (design 2.13)
        "fields[].name",
        "fields[].value",
        "objects[].text",
        "marks[].overlay_text",
        "leak_report.leaks",
    }
)

# The literal tools (D30). The action tools are in ``ALLOWED`` below. Tests pass their own table to
# ``McpCore`` or ``build_server``.
TOOLS: tuple[ToolDef, ...] = (
    ToolDef(
        name="open_document",
        title="Open document",
        description="Open a PDF. Returns the doc handle, page count and form and signature flags.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.lifecycle:open_document",
        input_schema={
            "type": "object",
            "properties": {"path": _PATH},
            "required": ["path"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="close_document",
        title="Close document",
        description="Close a document. Unsaved changes stop it unless discard is true.",
        annotations=Annotations(read_only=False, destructive=True, idempotent=True),
        handler="pdfeditor.mcp.lifecycle:close_document",
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "discard": {"type": "boolean", "default": False},
            },
            "required": ["doc"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="open_live_document",
        title="Open the shared document",
        description="Open the document an Elanero window shares with agents. Returns a live doc "
        "handle for the other document tools; the user can stop sharing at any time.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.live.relay:open_live_document",
        input_schema=_NO_ARGUMENTS,
    ),
    ToolDef(
        name="list_documents",
        title="List documents",
        description="List the open documents with their doc handles and whether they are unsaved.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.lifecycle:list_documents",
        input_schema=_NO_ARGUMENTS,
    ),
    ToolDef(
        name="get_page_info",
        title="Page info",
        description="Each page's number, label, size in points and rotation. Up to 200 per call, "
        "fewer when entries are long; nextCursor resumes." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.read_tools:get_page_info",
        input_schema=_read_schema(pages=True),
    ),
    ToolDef(
        name="get_text",
        title="Get text",
        description="The text of the pages, in reading order. Up to 20 pages and 50,000 "
        "characters per call; nextCursor resumes. A page with too much text is returned as an "
        "omitted block with no text, and the other pages are still read.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.read_tools:get_text",
        input_schema=_read_schema(pages=True),
    ),
    ToolDef(
        name="search",
        title="Search text",
        description="Find text in the document. The query is literal, not a pattern. Up to 200 "
        "hits per call, fewer when entries are long; nextCursor resumes. skipped_pages lists the "
        "pages of this call that had too much text to search.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.read_tools:search",
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "query": {"type": "string", "minLength": 1, "maxLength": 500},
                "case_sensitive": {"type": "boolean", "default": False},
                "whole_word": {"type": "boolean", "default": False},
                "pages": _PAGES,
                "cursor": _CURSOR,
            },
            "required": ["doc", "query"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="render_page",
        title="Render page",
        description="A PNG picture of a page at 36 to 150 dpi (default 96). Coordinates in "
        "other tools are points, not pixels.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.read_tools:render_page",
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "page": {"type": "integer", "minimum": 0},
                "dpi": {"type": "integer", "minimum": 36, "maximum": 150, "default": 96},
            },
            "required": ["doc", "page"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="get_metadata",
        title="Document metadata",
        description="The document properties (title, author and dates), the PDF version and the "
        "form, signature and tagging flags." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.read_tools:get_metadata",
        input_schema=_read_schema(),
    ),
    ToolDef(
        name="get_outline",
        title="Get bookmarks",
        description="The bookmarks in order, with their level and target page. Up to 200 per "
        "call, fewer when entries are long; nextCursor resumes." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.read_tools:get_outline",
        input_schema=_read_schema(cursor_only=True),
    ),
    ToolDef(
        name="list_annotations",
        title="List comments",
        description="The annotations of the pages (comments, marks, links), with their page, "
        "type, rectangle and text. Up to 200 per call, fewer when entries are long; nextCursor "
        "resumes." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.list_tools:list_annotations",
        input_schema=_read_schema(pages=True),
    ),
    ToolDef(
        name="list_redaction_marks",
        title="List redaction marks",
        description="The redaction marks that are not applied yet, with their page, rectangles "
        "and overlay text. Up to 200 per call, fewer when entries are long; nextCursor resumes."
        + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.list_tools:list_redaction_marks",
        input_schema=_read_schema(cursor_only=True),
    ),
    ToolDef(
        name="list_page_objects",
        title="List page objects",
        description="The text, image, form and path objects of one page, with the key that "
        "content tools take and each bounding box. Up to 200 per call, fewer when entries are "
        "long; nextCursor resumes." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.list_tools:list_page_objects",
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "page": {"type": "integer", "minimum": 0},
                "cursor": _CURSOR,
            },
            "required": ["doc", "page"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="list_attachments",
        title="List attachments",
        description="The files embedded in the document, with their names and sizes. Up to 200 "
        "per call, fewer when entries are long; nextCursor resumes." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.list_tools:list_attachments",
        input_schema=_read_schema(cursor_only=True),
    ),
    ToolDef(
        name="list_form_fields",
        title="List form fields",
        description="The form fields with their names, types, values and pages. Read only. Up "
        "to 200 per call, fewer when entries are long; nextCursor resumes." + CUT_NOTE,
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.list_tools:list_form_fields",
        input_schema=_read_schema(cursor_only=True),
    ),
    ToolDef(
        name="signature_status",
        title="Signature status",
        description="Whether the document is signed, and whether the next save keeps the "
        "signatures. It does not check the signatures.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.list_tools:signature_status",
        input_schema=_read_schema(),
    ),
    ToolDef(
        name="undo",
        title="Undo",
        description="Undo the last change. Returns whether a change was undone and the labels of "
        "the next undo and redo.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.save:undo",
        input_schema=_read_schema(),
    ),
    ToolDef(
        name="redo",
        title="Redo",
        description="Redo the last undone change. Returns whether a change was redone and the "
        "labels of the next undo and redo.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.save:redo",
        input_schema=_read_schema(),
    ),
    ToolDef(
        name="save_as",
        title="Save a copy",
        description="Save a copy of the document to a new .pdf file. The open document stays as "
        "it is. Replacing an existing file asks the user first.",
        annotations=Annotations(read_only=False, destructive=True),
        handler="pdfeditor.mcp.save:save_as",
        input_schema={
            "type": "object",
            "properties": {"doc": _DOC, "path": _PATH},
            "required": ["doc", "path"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="save",
        title="Save",
        description="Save the document over its own file. Only in a folder the host allows to be "
        "overwritten, and only after the user confirms.",
        annotations=Annotations(read_only=False, destructive=True, idempotent=True),
        handler="pdfeditor.mcp.save:save",
        client_needs=frozenset({ClientNeed.ELICITATION_FORM}),
        input_schema=_read_schema(),
    ),
    # The long service tools (M1.8a, design 2.13). They run as jobs: progress goes to the client
    # and a cancel stops them. ``requires`` hides them when the engine or platform lacks it.
    ToolDef(
        name="ocr_document",
        title="Recognize text",
        description="Recognize the text of scanned pages and add it as one undoable change. Only "
        "installed languages are used; nothing is downloaded. A signed document is refused.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:ocr_document",
        requires=("ocr",),
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "pages": _PAGES,
                "languages": {
                    "type": "array",
                    "items": {"type": "string", "pattern": "^[a-z_]{2,8}$", "maxLength": 8},
                    "minItems": 1,
                    "maxItems": MAX_OCR_LANGUAGES,
                    "description": "Tesseract language codes, such as eng or deu, already "
                    "installed on this computer.",
                },
            },
            "required": ["doc", "languages"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="optimize_to_file",
        title="Optimize to file",
        description="Write a smaller copy of the document to a new file. The open document is "
        "not changed. Signatures are not kept in the copy; the result says so.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:optimize_to_file",
        requires=("optimize",),
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "preset": {
                    "type": "string",
                    "enum": ["screen", "ebook", "print", "lossless"],
                    "description": "screen and ebook shrink images most; print keeps 300 dpi; "
                    "lossless keeps images and only removes waste.",
                },
                "out_path": _PATH,
            },
            "required": ["doc", "preset", "out_path"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="extract_pages",
        title="Extract pages",
        description="Write the chosen pages, in the order given, to a new PDF file. The open "
        "document is not changed. Replacing an existing file asks the user first.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:extract_pages",
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "pages": {**_PAGES, "minItems": 1},
                "out_path": _PATH,
            },
            "required": ["doc", "pages", "out_path"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="split_document",
        title="Split document",
        description="Write the open document as several PDF files in an existing folder, one per "
        "part. Existing file names are refused; nothing is replaced. The open document is not "
        "changed.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:split_document",
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "mode": {
                    "type": "string",
                    "enum": ["pages", "ranges", "bookmarks", "size"],
                    "description": "pages: every pages_per_file pages; ranges: the parts given; "
                    "bookmarks: one part per top-level bookmark; size: parts under max_bytes.",
                },
                "out_dir": {**_PATH, "description": "An existing folder inside an allowed folder."},
                "pages_per_file": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "Pages in each part, for the pages mode.",
                },
                "ranges": {
                    "type": "array",
                    "items": {**_PAGES, "minItems": 1, "description": "0-based page indices."},
                    "maxItems": 200,
                    "description": "The page indices of each part, for the ranges mode.",
                },
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 536870912,
                    "description": "The largest size of a part, in bytes, for the size mode.",
                },
            },
            "required": ["doc", "mode", "out_dir"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="merge_files",
        title="Merge files",
        description="Combine PDF and image files, in the order given, into one new PDF file. "
        "Encrypted sources are refused. Replacing an existing file asks the user first.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:merge_files",
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": _PATH,
                    "minItems": 1,
                    "maxItems": MAX_MERGE_SOURCES,
                    "description": "The files to combine, in order, at most 100.",
                },
                "out_path": _PATH,
                "bookmarks": {
                    "type": "boolean",
                    "description": "Add a top-level bookmark for each source. Defaults to true.",
                },
            },
            "required": ["paths", "out_path"],
            "additionalProperties": False,
        },
    ),
    # The export tools (M1.8c, design 2.13). They write new files and never replace one: a name
    # in use is refused. Markdown is not offered (D19).
    ToolDef(
        name="export_page_images",
        title="Export page images",
        description="Write the chosen pages as PNG or JPEG files, one per page, into an existing "
        "folder. Existing file names are refused; nothing is replaced. The open document is not "
        "changed.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:export_page_images",
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "pages": {**_PAGES, "minItems": 1},
                "format": {
                    "type": "string",
                    "enum": ["png", "jpeg"],
                    "description": "png is lossless; jpeg is smaller and lossy.",
                },
                "dpi": {
                    "type": "integer",
                    "minimum": 36,
                    "maximum": 300,
                    "description": "Resolution of the images. Defaults to 150; at most 300.",
                },
                "out_dir": {**_PATH, "description": "An existing folder inside an allowed folder."},
            },
            "required": ["doc", "format", "out_dir"],
            "additionalProperties": False,
        },
    ),
    ToolDef(
        name="export_document",
        title="Export document",
        description="Write the chosen pages as a plain text, HTML or Word (docx) file. The open "
        "document is not changed. Replacing an existing file asks the user first.",
        annotations=Annotations(read_only=False),
        handler="pdfeditor.mcp.service_tools:export_document",
        requires=("export",),
        long=True,
        input_schema={
            "type": "object",
            "properties": {
                "doc": _DOC,
                "pages": {**_PAGES, "minItems": 1},
                "format": {
                    "type": "string",
                    "enum": ["txt", "html", "docx"],
                    "description": "txt: plain text; html: a web page; docx: a Word file.",
                },
                "out_path": _PATH,
            },
            "required": ["doc", "format", "out_path"],
            "additionalProperties": False,
        },
    ),
)


def _act(
    action: str,
    title: str,
    description: str,
    *,
    destructive: bool = False,
    idempotent: bool = False,
    long: bool = False,
    paths: Mapping[str, str] | None = None,
    fixed: Mapping[str, object] | None = None,
    handler: str | None = None,
) -> ToolDef:
    """An action tool: the name is the action with ``.`` replaced by ``_`` (m0.md 2.2).

    ``handler`` replaces the generic action handler for a tool that adds to it (M1.7)."""
    return ToolDef(
        name=action.replace(".", "_"),
        title=title,
        description=description,
        annotations=Annotations(read_only=False, destructive=destructive, idempotent=idempotent),
        handler=handler or ACTION_HANDLER,
        action=action,
        long=long,
        path_fields=dict(paths or {}),
        fixed_fields=dict(fixed or {}),
    )


# Every action tool goes through one handler, which M1.4c adds (decode, policy, dispatch).
ACTION_HANDLER = "pdfeditor.mcp.tools:run_action"
# redaction.apply adds the leak report and its refusal (M1.7, design 2.11).
REDACTION_APPLY_HANDLER = "pdfeditor.mcp.redaction:apply"

# The allowlist (m0.md 2.2): the tools the server exposes. ``tools.json`` (M1.4b2) comes from it.
# A ``fixed`` field is one the server sets, so it is dropped from the schema; ``password`` never
# reaches a model (D21, and m0.md 2.2 "Fixed or mapped fields").
ALLOWED: tuple[ToolDef, ...] = (
    _act(
        "annotations.create",
        "Add a comment",
        "Add a comment, note, drawing or stamp to a page. Coordinates are points, origin top-left.",
        paths={"image": "image_path", "file": "file_path"},
    ),
    _act(
        "annotations.highlight_text",
        "Highlight text",
        "Highlight the text found in a rectangle or text range on a page.",
    ),
    _act(
        "annotations.mark_text",
        "Mark text",
        "Add a strike-out, underline or squiggly mark over text.",
    ),
    _act("annotations.reply", "Reply to a comment", "Add a reply to an existing comment."),
    _act(
        "annotations.set_text",
        "Edit comment text",
        "Replace the text of an existing comment.",
        idempotent=True,
        fixed={"label": "Edit Comment Text"},
    ),
    _act(
        "annotations.restyle",
        "Restyle comments",
        "Change the colour, opacity or another style of existing comments.",
        idempotent=True,
        fixed={"label": "", "merge_key": ""},
    ),
    _act(
        "annotations.delete",
        "Delete comments",
        "Delete existing comments by reference.",
        destructive=True,
    ),
    _act(
        "annotations.import_xfdf",
        "Import comments from XFDF",
        "Import comments from an XFDF file in an allowed folder.",
        paths={"text": "xfdf_path"},
    ),
    _act(
        "attachments.add",
        "Attach a file",
        "Embed a file in the PDF as an attachment.",
        paths={"data": "data_path"},
    ),
    _act(
        "attachments.remove",
        "Remove an attachment",
        "Remove an embedded file from the PDF.",
        destructive=True,
        long=True,
    ),
    _act("content.add_text", "Add text", "Add a text box to a page's content."),
    _act(
        "content.add_image",
        "Add an image",
        "Add an image to a page's content.",
        paths={"data": "data_path"},
    ),
    _act(
        "content.add_shape",
        "Add a shape",
        "Add a rectangle, line or other shape to a page's content.",
    ),
    _act(
        "content.replace_text",
        "Replace text",
        "Replace the text of a page object.",
        destructive=True,
        idempotent=True,
    ),
    _act(
        "content.replace_image",
        "Replace an image",
        "Replace the picture of an image object.",
        destructive=True,
        idempotent=True,
        paths={"data": "data_path"},
    ),
    _act(
        "content.delete",
        "Delete page content",
        "Delete page objects: text, images or shapes.",
        destructive=True,
    ),
    _act(
        "document.set_metadata",
        "Set document properties",
        "Set the title, author, subject, keywords and other document properties.",
        idempotent=True,
    ),
    _act(
        "document.sanitize",
        "Sanitize document",
        "Remove hidden data (metadata, scripts, attachments, links) from the document.",
        destructive=True,
        idempotent=True,
        long=True,
    ),
    _act("outline.add", "Add a bookmark", "Add a bookmark to the outline."),
    _act(
        "outline.rename",
        "Rename a bookmark",
        "Rename a bookmark, after checking its current title.",
        idempotent=True,
    ),
    _act(
        "outline.delete",
        "Delete a bookmark",
        "Delete a bookmark from the outline.",
        destructive=True,
    ),
    _act("outline.move", "Move a bookmark", "Move a bookmark within the outline."),
    _act(
        "outline.set_destination",
        "Set a bookmark's destination",
        "Point a bookmark at a page and position.",
        idempotent=True,
    ),
    _act(
        "marks.header_footer",
        "Add a header and footer",
        "Add a header and footer to pages. Marks are tagged so they can be removed.",
        long=True,
    ),
    _act(
        "marks.watermark",
        "Add a watermark",
        "Add a watermark to pages. Marks are tagged so they can be removed.",
        long=True,
        paths={"spec.image": "spec.image_path"},  # D38: the image is read from a file
    ),
    _act(
        "marks.background",
        "Add a background",
        "Add a background to pages. Marks are tagged so they can be removed.",
        long=True,
    ),
    _act(
        "marks.remove",
        "Remove Elanero marks",
        "Remove the header, footer, watermark and background marks that Elanero added.",
        destructive=True,
        idempotent=True,
        long=True,
    ),
    _act("pages.delete", "Delete pages", "Delete pages from the document.", destructive=True),
    _act("pages.move", "Move pages", "Move pages to a new position in the document."),
    _act("pages.duplicate", "Duplicate pages", "Insert a copy of pages after them."),
    _act("pages.rotate", "Rotate pages", "Rotate pages by a multiple of 90 degrees."),
    _act("pages.insert_blank", "Insert blank pages", "Insert blank pages at a position."),
    _act(
        "pages.insert_file",
        "Insert pages from a file",
        "Insert the pages of a PDF file, or a page made from an image, in an allowed folder. "
        "Encrypted files are refused.",
        paths={"data": "data_path"},
        fixed={"password": None, "name": None},
    ),
    _act(
        "pages.insert_image",
        "Insert a page made from an image",
        "Insert a page that shows an image in an allowed folder.",
        paths={"data": "data_path"},
    ),
    _act(
        "pages.replace",
        "Replace pages",
        "Replace pages with the pages of a PDF file in an allowed folder.",
        destructive=True,
        paths={"data": "data_path"},
        fixed={"password": None},
    ),
    _act(
        "pages.crop_margins",
        "Crop margins",
        "Crop the visible page box by margins. The page content is not changed.",
    ),
    _act(
        "pages.crop_rect",
        "Crop to a rectangle",
        "Crop the visible page box to a rectangle. The page content is not changed.",
        idempotent=True,
    ),
    _act(
        "pages.trim_white_margins",
        "Trim white margins",
        "Crop pages to their non-white content.",
        long=True,
    ),
    _act(
        "pages.set_labels",
        "Set page labels",
        "Set the page-number labels shown by viewers.",
        idempotent=True,
    ),
    _act(
        "redaction.mark",
        "Mark text for redaction",
        "Mark text or areas for redaction. Nothing is removed until redaction is applied.",
        fixed={"label": "Mark for Redaction"},
    ),
    _act(
        "redaction.remove_marks",
        "Remove redaction marks",
        "Remove redaction marks that have not been applied.",
    ),
    _act(
        "redaction.restyle_marks",
        "Restyle redaction marks",
        "Change the colour or overlay text of redaction marks.",
        idempotent=True,
    ),
    _act(
        "redaction.apply",
        "Apply redactions",
        "Permanently remove the marked content. The result carries a leak report; "
        "save only after it is clean.",
        destructive=True,
        long=True,
        handler=REDACTION_APPLY_HANDLER,
    ),
)

# The nine actions left out (m0.md 2.2), each with its reason. A test checks that every REGISTRY
# action is either in ALLOWED or here.
EXCLUDED: Mapping[str, str] = {
    "security.set": "Passwords would pass through the model; out of scope for v1.",
    "security.remove": "Removing protection is a policy decision the user makes in the app.",
    "annotations.flatten": (
        "Burns comments into the page irreversibly; AGENTS.md rule 7 forbids a silent flatten."
    ),
    "annotations.add": (
        "Takes whole AnnotationModel tuples (clipboard and undo internals); "
        "annotations_create covers it."
    ),
    "annotations.paste": (
        "Takes whole AnnotationModel tuples (clipboard internals); annotations_create covers it."
    ),
    "annotations.transform": (
        "Drag gesture with an affine matrix and an undo merge key; agents get it wrong."
    ),
    "content.transform": (
        "Drag gesture with an affine matrix and an undo merge key; agents get it wrong."
    ),
    "annotations.reorder": "Comment z-order is a view nicety with no agent use case in v1.",
    "document.set_outline": (
        "Replaces the whole outline; the five outline_* tools make the same edits safely."
    ),
}


def visible(
    tool: ToolDef,
    capabilities: object,
    platform_caps: object,
) -> bool:
    """Whether a tool is offered on this engine and platform (D31). An action tool needs what its
    action needs; any other tool needs its own ``requires`` flags."""
    needs = tool.requires
    if tool.action is not None:
        needs = REGISTRY[tool.action].requires
    return all(requirement_holds(r, capabilities, platform_caps) for r in needs)
