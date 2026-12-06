"""server/discover: the answer a host reads before it calls anything (design m1.md 4, M1.1)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import pdfeditor
from pdfeditor.mcp.skills import SkillCatalogue
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


ENTRY_URI = "skill://elanero/pdf-basics/SKILL.md"


def _discover_with(skills: SkillCatalogue | None = None) -> dict[str, Any]:
    async def scenario() -> dict[str, Any]:
        async with mcp_client(skills=skills) as client:
            result = await client.session.discover()
            return result.model_dump(by_alias=True, exclude_none=True)

    return asyncio.run(scenario())


def _discover() -> dict[str, Any]:
    return _discover_with()


def test_discover_lists_the_modern_version_and_the_server_identity() -> None:
    data = _discover()

    assert data["supportedVersions"] == ["2026-07-28"]
    server_info = data["_meta"]["io.modelcontextprotocol/serverInfo"]
    assert server_info["name"] == "elanero"
    assert server_info["title"] == "Elanero PDF editor"
    assert server_info["version"] == pdfeditor.__version__


def test_discover_declares_tools_resources_and_the_skills_extension() -> None:
    capabilities = _discover()["capabilities"]

    # Prompts, logging, completions and sampling are never declared. Resources are, without
    # subscribe (M1.6). The skills extension is declared because the bundled skills loaded (M2.3).
    assert set(capabilities) == {"tools", "resources", "extensions"}
    assert capabilities["tools"].get("listChanged") in (None, False)
    assert capabilities["resources"].get("subscribe") in (None, False)
    assert capabilities["extensions"] == {"io.modelcontextprotocol/skills": {"directoryRead": True}}


def test_discover_without_skills_declares_no_extension() -> None:
    capabilities = _discover_with(SkillCatalogue.empty())["capabilities"]

    assert set(capabilities) == {"tools", "resources"}


def test_instructions_point_to_the_entry_skill_when_it_loaded() -> None:
    instructions = _discover()["instructions"]

    assert "open_document" in instructions
    assert f"Read {ENTRY_URI} before editing" in instructions


def test_instructions_name_no_skill_when_none_loaded() -> None:
    instructions = _discover_with(SkillCatalogue.empty())["instructions"]

    assert instructions
    assert "open_document" in instructions
    assert "skill" not in instructions.lower()
