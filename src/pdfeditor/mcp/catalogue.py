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


# The real tool table. Empty until M1.2 adds the lifecycle tools, so tools/list answers [] in
# production (D30); tests pass their own table to build_server.
TOOLS: tuple[ToolDef, ...] = ()
