"""The in-process SDK client the MCP tests share.

The SDK's in-memory ``Client`` runs the real request path (SDK dispatch, our core, our worker), so
the tests see what a host sees, without a transport.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Sequence
from typing import Any

from mcp import types
from mcp.client import Client

from pdfeditor.mcp import ServerConfig, build_server
from pdfeditor.mcp.catalogue import ToolDef
from pdfeditor.mcp.skills import SkillCatalogue
from tests.mcp import fakes


def _answering(answer: str) -> Any:
    """An elicitation callback that accepts ``replace: true``, or declines (the user's answer)."""

    async def callback(context: Any, params: types.ElicitRequestParams) -> types.ElicitResult:
        if answer == "accept":
            return types.ElicitResult(action="accept", content={"replace": True})
        return types.ElicitResult(action="decline")

    return callback


@contextlib.asynccontextmanager
async def mcp_client(
    tools: Sequence[ToolDef] | None = fakes.TOOLS,
    *,
    mode: str = "auto",
    elicitation: bool = False,
    answer: str = "decline",
    config: ServerConfig | None = None,
    skills: SkillCatalogue | None = None,
) -> AsyncIterator[Client]:
    """A client connected to a server built from ``tools``.

    ``tools=None`` is the real server: ``build_server`` filters the real table by the engine's and
    the platform's capabilities. ``mode`` picks the protocol path: ``"auto"`` (discover first),
    ``"legacy"`` (the handshake) or a modern version string. ``elicitation=True`` makes the client
    declare form elicitation, and ``answer`` ("accept" or "decline") is what the user gives when
    asked. ``skills=None`` serves the bundled skills; pass ``SkillCatalogue.empty()`` for none.
    """
    server = build_server(config or ServerConfig(), tools, skills)
    callback = _answering(answer) if elicitation else None
    async with Client(server, mode=mode, elicitation_callback=callback) as client:  # type: ignore[arg-type]
        yield client
