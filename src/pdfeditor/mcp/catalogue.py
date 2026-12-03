"""The types that describe a tool: name, annotations, client needs and handler (design m1.md 2.5).

Only types live here in M1.1. The allowlist of action tools (M1.4b) and the literal definitions of
the lifecycle and read tools (M1.2 onward) fill the table; ``tools.json`` is generated from it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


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
    "pattern": "^doc_[A-Za-z0-9_-]+$",
    "description": "The doc handle that open_document returned.",
}
_NO_ARGUMENTS: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}

# The real tool table. M1.2 adds the lifecycle tools (D30); later slices add the rest. tests/mcp
# pass their own table to build_server.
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
        name="list_documents",
        title="List documents",
        description="List the open documents with their doc handles and whether they are unsaved.",
        annotations=Annotations(read_only=True),
        handler="pdfeditor.mcp.lifecycle:list_documents",
        input_schema=_NO_ARGUMENTS,
    ),
)
