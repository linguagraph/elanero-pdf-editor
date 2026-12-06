"""The skills protocol binding over the SDK path (design m2.md 3.4, 3.5, 6, M2.3): what a host sees
for ``skills/list``, ``skills/get``, ``resources/directory/read`` and ``skill://`` reads, on the
modern and the handshake paths. The bundled tree is the reference for every check."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest
from mcp import types
from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter

from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

INVALID_PARAMS = -32602
SKILLS_ROOT = Path(__file__).resolve().parents[2] / "src" / "pdfeditor" / "data" / "skills"
BASE = "skill://elanero"
ENTRY = f"{BASE}/pdf-basics/SKILL.md"


class _Call(types.Request[Any, Any]):
    """A request for a method the SDK has no typed model for (the skills methods)."""

    method: str
    params: dict[str, Any] | None = None


async def _call(client: Any, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    request = _Call(method=method, params=params)
    return await client.session.send_request(request, TypeAdapter(dict[str, Any]))


def _run(scenario: Any, **options: Any) -> Any:
    async def wrapped() -> Any:
        async with mcp_client(**options) as client:
            return await scenario(client)

    return asyncio.run(wrapped())


def _bundled_files() -> set[str]:
    return {
        f"{BASE}/{path.relative_to(SKILLS_ROOT).as_posix()}"
        for path in SKILLS_ROOT.rglob("*")
        if path.is_file()
    }


def test_skills_list_names_every_bundled_file_including_skill_md() -> None:
    async def scenario(client: Any) -> dict[str, Any]:
        return await _call(client, "skills/list")

    listed = _run(scenario)["skills"]
    served = {resource["uri"] for entry in listed for resource in entry["resources"]}

    assert served == _bundled_files()
    assert {entry["uri"] for entry in listed} == {
        f"{BASE}/{folder.name}/SKILL.md" for folder in SKILLS_ROOT.iterdir() if folder.is_dir()
    }


def test_every_listed_file_reads_with_its_manifest_digest_and_size() -> None:
    async def scenario(client: Any) -> list[tuple[dict[str, Any], types.ReadResourceResult]]:
        listed = (await _call(client, "skills/list"))["skills"]
        reads = []
        for entry in listed:
            for resource in entry["resources"]:
                reads.append((resource, await client.read_resource(resource["uri"])))
        return reads

    for resource, result in _run(scenario):
        content = result.contents[0]
        assert isinstance(content, types.TextResourceContents)
        assert content.mime_type == "text/markdown"
        data = content.text.encode("utf-8")
        assert resource["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()
        assert resource["size"] == len(data)
        on_disk = SKILLS_ROOT / resource["uri"].removeprefix(f"{BASE}/")
        assert data == on_disk.read_bytes()


def test_skills_get_returns_the_same_entry_as_the_list() -> None:
    async def scenario(client: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        listed = (await _call(client, "skills/list"))["skills"]
        got = [
            (await _call(client, "skills/get", {"uri": entry["uri"]}))["skill"] for entry in listed
        ]
        return listed, got

    listed, got = _run(scenario)

    assert got == listed


def test_the_entry_skill_frontmatter_is_served_as_json() -> None:
    async def scenario(client: Any) -> dict[str, Any]:
        return (await _call(client, "skills/get", {"uri": ENTRY}))["skill"]

    skill = _run(scenario)

    assert skill["frontmatter"]["name"] == "pdf-basics"
    assert skill["frontmatter"]["license"] == "AGPL-3.0-or-later"


@pytest.mark.parametrize(
    "uri",
    [
        f"{BASE}/nope/SKILL.md",
        f"{BASE}/../pdf-basics/SKILL.md",
        f"{BASE}/pdf-basics/%2e%2e/SKILL.md",
        f"{BASE}/pdf-basics/SKILL.md/",
        rf"{BASE}\pdf-basics",
    ],
)
def test_unknown_or_foreign_uris_are_invalid_params_on_every_skills_method(uri: str) -> None:
    async def scenario(client: Any) -> list[int]:
        codes = []
        for method, params in (
            ("skills/get", {"uri": uri}),
            ("resources/directory/read", {"uri": uri}),
        ):
            with pytest.raises(MCPError) as failure:
                await _call(client, method, params)
            codes.append(failure.value.error.code)
        with pytest.raises(MCPError) as failure:
            await client.read_resource(uri)
        codes.append(failure.value.error.code)
        return codes

    assert _run(scenario) == [INVALID_PARAMS, INVALID_PARAMS, INVALID_PARAMS]


def test_a_file_is_not_a_skill_or_a_directory_but_reads_as_text() -> None:
    uri = f"{BASE}/pdf-basics/references/tool-reference.md"

    async def scenario(client: Any) -> tuple[list[int], str]:
        codes = []
        for method, params in (
            ("skills/get", {"uri": uri}),
            ("resources/directory/read", {"uri": uri}),
        ):
            with pytest.raises(MCPError) as failure:
                await _call(client, method, params)
            codes.append(failure.value.error.code)
        read = await client.read_resource(uri)
        content = read.contents[0]
        assert isinstance(content, types.TextResourceContents)
        return codes, content.text

    codes, text = _run(scenario)

    assert codes == [INVALID_PARAMS, INVALID_PARAMS]
    assert text.strip()


def test_directory_read_lists_skill_folders_and_their_children() -> None:
    async def scenario(client: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        root = await _call(client, "resources/directory/read", {"uri": BASE})
        skill = await _call(client, "resources/directory/read", {"uri": f"{BASE}/pdf-basics"})
        return root, skill

    root, skill = _run(scenario)
    folders = {child["name"]: child for child in root["resources"]}

    assert set(folders) == {folder.name for folder in SKILLS_ROOT.iterdir() if folder.is_dir()}
    assert folders["pdf-basics"] == {
        "uri": f"{BASE}/pdf-basics",
        "name": "pdf-basics",
        "mimeType": "inode/directory",
    }
    children = {child["name"]: child["mimeType"] for child in skill["resources"]}
    assert children == {"SKILL.md": "text/markdown", "references": "inode/directory"}


def test_skill_files_are_not_listed_in_resources_list() -> None:
    async def scenario(client: Any) -> list[str]:
        return [str(resource.uri) for resource in (await client.list_resources()).resources]

    assert not [uri for uri in _run(scenario) if uri.startswith(BASE)]


def test_skills_list_carries_the_hour_long_private_hint_on_the_modern_path() -> None:
    async def scenario(client: Any) -> dict[str, Any]:
        return await _call(client, "skills/list")

    data = _run(scenario, mode="2026-07-28")

    assert data["ttlMs"] == 3_600_000
    assert data["cacheScope"] == "private"
    assert data["resultType"] == "complete"


def test_the_handshake_path_serves_the_skills_too() -> None:
    async def scenario(client: Any) -> dict[str, Any]:
        return await _call(client, "skills/list")

    listed = _run(scenario, mode="legacy")["skills"]

    assert {entry["uri"] for entry in listed} >= {ENTRY}


def test_a_bad_cursor_is_invalid_params() -> None:
    async def scenario(client: Any) -> int:
        with pytest.raises(MCPError) as failure:
            await _call(client, "skills/list", {"cursor": "not-a-cursor"})
        return failure.value.error.code

    assert _run(scenario) == INVALID_PARAMS


def test_a_directory_cursor_replayed_on_another_directory_is_invalid_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two children per page, so the six bundled skill folders page across the root directory.
    monkeypatch.setattr("pdfeditor.mcp.skills.CHILDREN_PER_PAGE", 2)

    async def scenario(client: Any) -> tuple[int, int, int]:
        first = await _call(client, "resources/directory/read", {"uri": BASE})
        token = first["nextCursor"]
        second = await _call(client, "resources/directory/read", {"uri": BASE, "cursor": token})
        with pytest.raises(MCPError) as failure:
            await _call(
                client, "resources/directory/read", {"uri": f"{BASE}/pdf-basics", "cursor": token}
            )
        return len(first["resources"]), len(second["resources"]), failure.value.error.code

    first_len, second_len, code = _run(scenario)

    assert first_len == second_len == 2
    assert code == INVALID_PARAMS


def test_a_directory_read_on_a_skill_md_uri_is_invalid_params() -> None:
    async def scenario(client: Any) -> int:
        with pytest.raises(MCPError) as failure:
            await _call(client, "resources/directory/read", {"uri": ENTRY})
        return failure.value.error.code

    assert _run(scenario) == INVALID_PARAMS


def test_a_permission_error_from_the_catalogue_load_leaves_the_server_running_with_no_skills(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(root: Path, manifest: Path) -> Any:
        raise PermissionError(13, "denied", str(manifest))

    monkeypatch.setattr("pdfeditor.mcp.skills.SkillCatalogue.load", refuse)

    async def scenario(client: Any) -> tuple[list[Any], list[Any]]:
        listed = (await _call(client, "skills/list"))["skills"]
        tools = await client.list_tools()
        return listed, tools.tools

    with caplog.at_level("WARNING", logger="pdfeditor.mcp"):
        listed, tools = _run(scenario)

    assert listed == []
    assert tools
    assert "the bundled skills could not be read" in caplog.text
