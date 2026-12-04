"""server/discover: the answer a host reads before it calls anything (design m1.md 4, M1.1)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import pdfeditor
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


def _discover() -> dict[str, Any]:
    async def scenario() -> dict[str, Any]:
        async with mcp_client() as client:
            result = await client.session.discover()
            return result.model_dump(by_alias=True, exclude_none=True)

    return asyncio.run(scenario())


def test_discover_lists_the_modern_version_and_the_server_identity() -> None:
    data = _discover()

    assert data["supportedVersions"] == ["2026-07-28"]
    server_info = data["_meta"]["io.modelcontextprotocol/serverInfo"]
    assert server_info["name"] == "elanero"
    assert server_info["title"] == "Elanero PDF editor"
    assert server_info["version"] == pdfeditor.__version__


def test_discover_declares_tools_and_resources_and_nothing_else() -> None:
    capabilities = _discover()["capabilities"]

    # Prompts, logging, completions and sampling are never declared. Resources are, without
    # subscribe (M1.6).
    assert set(capabilities) == {"tools", "resources"}
    assert capabilities["tools"].get("listChanged") in (None, False)
    assert capabilities["resources"].get("subscribe") in (None, False)


def test_instructions_are_fixed_text_that_names_no_skill() -> None:
    instructions = _discover()["instructions"]

    assert instructions
    assert "open_document" in instructions
    assert "skill" not in instructions.lower()
