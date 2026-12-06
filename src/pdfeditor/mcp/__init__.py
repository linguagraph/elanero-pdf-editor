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
    from pdfeditor.mcp.core import McpCore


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


def build_core(config: ServerConfig, tools: Sequence[ToolDef] | None = None) -> McpCore:
    """The request pipeline for ``config``. The real table is filtered by the default engine's and
    the platform's capabilities (D8, D31). Building it imports the engine, so the stdio transport
    calls it only after it has claimed the standard streams (m3.md D38)."""
    from pdfeditor.mcp.catalogue import visible
    from pdfeditor.mcp.core import McpCore
    from pdfeditor.model import platform

    if tools is None:
        from pdfeditor.engine.registry import get_engine

        engine_caps, platform_caps = get_engine().capabilities, platform.current()

        def offered(tool: ToolDef) -> bool:
            return visible(tool, engine_caps, platform_caps)

        return McpCore(config, None, offered)
    return McpCore(config, tools)


def build_server(config: ServerConfig, tools: Sequence[ToolDef] | None = None) -> Server[Any]:
    """A ready-to-run SDK server. The SDK is imported here, not at package import, so the core
    and its tests run without it. ``tools`` lets a test supply its own tool table."""
    from pdfeditor.mcp.sdk import create_server

    return create_server(build_core(config, tools))
