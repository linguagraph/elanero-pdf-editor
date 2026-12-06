"""``build_server`` with no tool table: the real catalogue, filtered by the engine and the platform
(design m1.md 2.5, D8, D31; follow-up 908-pr904). The tests go through the SDK client, so they
cover the branch that ``McpCore`` tests never reach: the ``offered`` closure and its argument order.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError

from pdfeditor.engine.registry import get_engine
from pdfeditor.mcp.catalogue import TOOLS, visible
from pdfeditor.mcp.tools import action_tools
from pdfeditor.model import platform
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


def _names(tools: Any) -> list[str]:
    return sorted(tool.name for tool in tools.tools)


def test_the_default_server_lists_the_visible_catalogue() -> None:
    engine_caps = get_engine().capabilities
    expected = sorted(
        t.name for t in (*TOOLS, *action_tools()) if visible(t, engine_caps, platform.current())
    )

    async def scenario() -> Any:
        async with mcp_client(None) as client:
            return await client.list_tools()

    names = _names(asyncio.run(scenario()))
    assert names == expected
    # On the desktop with PyMuPDF nothing is hidden by mistake: the lifecycle tools are offered.
    assert {"open_document", "list_annotations", "annotations_restyle"} <= set(names)


def test_the_default_server_hides_what_the_engine_cannot_do(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = get_engine()
    no_write = SimpleNamespace(
        capabilities=dataclasses.replace(real.capabilities, annotations_write=False)
    )
    monkeypatch.setattr("pdfeditor.engine.registry.get_engine", lambda: no_write)

    async def scenario() -> tuple[Any, MCPError]:
        async with mcp_client(None) as client:
            listed = await client.list_tools()
            with pytest.raises(MCPError) as caught:
                await client.call_tool("annotations_create", {})
            return listed, caught.value

    listed, error = asyncio.run(scenario())
    assert "annotations_create" not in _names(listed)
    assert "annotations_restyle" not in _names(listed)  # it needs annotations_write too (D39)
    assert "open_document" in _names(listed)
    assert error.code == -32602
    assert error.error.message == "Unknown tool: annotations_create"


def test_the_default_server_hides_what_the_platform_cannot_do() -> None:
    original = platform.current()
    platform.configure(dataclasses.replace(original, ocr=False))
    try:

        async def scenario() -> Any:
            async with mcp_client(None) as client:
                return await client.list_tools()

        names = _names(asyncio.run(scenario()))
    finally:
        platform.configure(original)
    assert "ocr_document" not in names
    assert "open_document" in names
