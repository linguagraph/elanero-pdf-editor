"""The Elanero MCP server (Phase M): a headless tool server over the same services as the app.

Nothing here imports Qt or PyMuPDF. Only ``sdk.py`` imports the ``mcp`` SDK, so the core stays
importable and testable without it (design m1.md 2.1). The server is a desktop-only feature: it
needs the ``mcp`` extra, and nothing in the executable imports it until the ``--mcp`` entry (M3.1).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mcp.server.lowlevel import Server

    from pdfeditor.mcp.catalogue import ToolDef


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """What the host allows the server to touch. Folders are set at start-up only: no tool can
    widen them (design m1.md 2.2, 2.8)."""

    allowed_dirs: tuple[Path, ...] = ()
    overwrite_dirs: tuple[Path, ...] = ()  # each must also be in allowed_dirs
    max_docs: int = 8
    max_total_bytes: int = 1 << 30
    idle_seconds: float = 30 * 60
    clock: Callable[[], float] = time.monotonic  # injected in tests


def build_server(config: ServerConfig, tools: Sequence[ToolDef] | None = None) -> Server[Any]:
    """A ready-to-run SDK server. The SDK is imported here, not at package import, so the core
    and its tests run without it. ``tools`` lets a test supply its own tool table."""
    from pdfeditor.mcp.core import McpCore
    from pdfeditor.mcp.sdk import create_server

    return create_server(McpCore(config, tools))
