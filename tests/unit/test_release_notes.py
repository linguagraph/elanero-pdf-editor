"""The release notes script (M6.6 step 3a): the wheel line, the bundle's sha256 and the MCP tools
from the shipped tool list. Reads and writes files in a temp folder only."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "tools.json"
WHEEL = "pymupdf_wasm-1.0-py3-none-any.whl"
WHEEL_SHA = "a" * 64


@pytest.fixture(scope="module")
def release_notes() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release_notes", ROOT / "scripts" / "release_notes.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_notes"] = module
    spec.loader.exec_module(module)
    return module


def fixture_bundle(assets: Path, name: str = "Elanero-0.5.0-x64.mcpb") -> str:
    assets.mkdir(parents=True, exist_ok=True)
    (assets / name).write_bytes(b"fixture bundle bytes")
    return hashlib.sha256(b"fixture bundle bytes").hexdigest()


def run(release_notes: ModuleType, assets: Path, out: Path, tools: Path = TOOLS) -> int:
    return release_notes.main(
        [
            "--assets",
            str(assets),
            "--tools",
            str(tools),
            "--wheel-file",
            WHEEL,
            "--wheel-sha256",
            WHEEL_SHA,
            "--out",
            str(out),
        ]
    )


def test_notes_name_count_tools_and_bundle_sha(release_notes: ModuleType, tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    digest = fixture_bundle(assets)
    out = tmp_path / "notes.md"

    assert run(release_notes, assets, out) == 0
    text = out.read_text(encoding="utf-8")

    tools = json.loads(TOOLS.read_text(encoding="utf-8"))["tools"]
    assert f"{len(tools)} MCP tools" in text
    for tool in tools:
        assert f"`{tool['name']}`" in text
    assert "`Elanero-0.5.0-x64.mcpb`" in text
    assert f"sha256 `{digest}`" in text
    assert text.splitlines()[0] == f"Web engine wheel: {WHEEL}, sha256 {WHEEL_SHA}"


def test_missing_or_duplicate_bundle_fails(release_notes: ModuleType, tmp_path: Path) -> None:
    out = tmp_path / "notes.md"
    assert run(release_notes, tmp_path / "empty", out) == 1
    assert not out.exists()

    assets = tmp_path / "assets"
    fixture_bundle(assets, "Elanero-0.5.0-x64.mcpb")
    fixture_bundle(assets, "Elanero-0.4.1-x64.mcpb")
    assert run(release_notes, assets, out) == 1
    assert not out.exists()


def test_empty_tool_list_fails(release_notes: ModuleType, tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    fixture_bundle(assets)
    tools = tmp_path / "tools.json"
    tools.write_text(json.dumps({"tools": []}), encoding="utf-8")
    out = tmp_path / "notes.md"

    assert run(release_notes, assets, out, tools) == 1
    assert not out.exists()
