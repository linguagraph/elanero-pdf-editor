"""The WebMCP tool generator (M5.2a): the committed file matches it, the web exclusions and the
emitted tools partition the desktop catalogue, and the section 4 rules hold.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import make_web_mcp_tools  # noqa: E402

from pdfeditor.webapi.platform import WEB_PLATFORM  # noqa: E402

# The generator reads pdfeditor.mcp, which the web package excludes: the Pyodide run must skip this
# module before import (pyodide_conftest.py), as it does for tests/mcp/.
pytestmark = pytest.mark.desktop_only

_ANNOTATIONS = {"destructiveHint": False, "idempotentHint": False, "openWorldHint": False}


def _tool(name: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    annotations = {**_ANNOTATIONS, "readOnlyHint": True, "title": name}
    schema = {"type": "object", "properties": properties, "required": required}
    return {
        "name": name,
        "title": name,
        "description": "Fake.",
        "annotations": annotations,
        "inputSchema": schema,
    }


def _doc(*tools: dict[str, Any]) -> dict[str, Any]:
    return {"$schema": "x", "tools": list(tools)}


def _emitted_names(entries: list[dict[str, Any]]) -> set[str]:
    return {entry["name"] for entry in entries}


def _has_path_property(node: Any) -> bool:
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict) and any(name.endswith("_path") for name in props):
            return True
        return any(_has_path_property(value) for value in node.values())
    if isinstance(node, list):
        return any(_has_path_property(item) for item in node)
    return False


def test_the_committed_file_matches_the_generator() -> None:
    assert make_web_mcp_tools.check() == 0, "run: uv run python scripts/make_web_mcp_tools.py"


def test_render_is_deterministic() -> None:
    assert make_web_mcp_tools.render() == make_web_mcp_tools.render()


def test_check_fails_on_a_stale_or_missing_copy(tmp_path: Path) -> None:
    copy = tmp_path / "tools.generated.ts"
    assert make_web_mcp_tools.check(copy) == 1  # missing
    copy.write_text(make_web_mcp_tools.render() + "// stale\n", encoding="utf-8")
    assert make_web_mcp_tools.check(copy) == 1
    copy.write_text(make_web_mcp_tools.render(), encoding="utf-8")
    assert make_web_mcp_tools.check(copy) == 0


def test_exclusions_and_emitted_tools_partition_the_catalogue() -> None:
    tools_doc = make_web_mcp_tools.json.loads(
        make_web_mcp_tools.TOOLS_JSON.read_text(encoding="utf-8")
    )
    names = {tool["name"] for tool in tools_doc["tools"]}
    emitted = _emitted_names(make_web_mcp_tools.build())
    excluded = set(make_web_mcp_tools.WEB_EXCLUDED)
    assert emitted.isdisjoint(excluded)
    assert emitted | excluded == names
    assert len(emitted) == 48  # section 4: 1 document, 9 read, 2 history, 36 action


def test_web_descriptions_do_not_mention_truncated_but_desktop_ones_do() -> None:
    # The desktop note says the field is cut and named in "truncated"; the web sends whole values,
    # so its descriptions must not carry that note.
    tools_doc = make_web_mcp_tools.json.loads(
        make_web_mcp_tools.TOOLS_JSON.read_text(encoding="utf-8")
    )
    desktop = {t["name"]: t["description"] for t in tools_doc["tools"]}
    noted = {name for name, text in desktop.items() if "truncated" in text}
    entries = make_web_mcp_tools.build()
    assert noted & _emitted_names(entries), "the desktop cut note should reach some web tool"
    for entry in entries:
        assert "truncated" not in entry["description"], entry["name"]
        assert "1,024" not in entry["description"], entry["name"]
        assert entry["description"] == desktop[entry["name"]].replace(
            make_web_mcp_tools.CUT_NOTE, ""
        )


def test_no_emitted_schema_has_a_path_property() -> None:
    for entry in make_web_mcp_tools.build():
        assert not _has_path_property(entry["inputSchema"]), entry["name"]


def test_consequential_hint_is_set_on_desktop_destructive_tools() -> None:
    tools_doc = make_web_mcp_tools.json.loads(
        make_web_mcp_tools.TOOLS_JSON.read_text(encoding="utf-8")
    )
    destructive = {t["name"] for t in tools_doc["tools"] if t["annotations"]["destructiveHint"]}
    consequential = {
        e["name"] for e in make_web_mcp_tools.build() if e["annotations"]["consequentialHint"]
    }
    assert consequential == destructive - set(make_web_mcp_tools.WEB_EXCLUDED)


def test_a_required_path_excludes_the_tool_unless_it_is_listed() -> None:
    doc = _doc(
        _tool("get_text", {"doc": {"type": "string"}, "file_path": {}}, ["doc", "file_path"])
    )
    with pytest.raises(make_web_mcp_tools.ExclusionError, match="required file input file_path"):
        make_web_mcp_tools.build(doc, excluded={})
    entries = make_web_mcp_tools.build(doc, excluded={"get_text": "a required file input"})
    assert entries == []


def test_an_optional_path_is_dropped_from_the_schema() -> None:
    props = {"doc": {"type": "string"}, "image_path": {"type": "string"}, "page": {}}
    doc = _doc(_tool("get_text", props, ["doc"]))
    (entry,) = make_web_mcp_tools.build(doc, excluded={})
    assert set(entry["inputSchema"]["properties"]) == {"doc", "page"}
    assert entry["inputSchema"]["required"] == ["doc"]


def test_a_stale_table_line_fails_the_run() -> None:
    doc = _doc(_tool("get_text", {"doc": {"type": "string"}}, ["doc"]))
    # A line for a tool tools.json no longer has fails: the table can't drift from the catalogue.
    with pytest.raises(make_web_mcp_tools.ExclusionError, match=r"not in tools\.json"):
        make_web_mcp_tools.build(doc, excluded={"gone_tool": "removed from the desktop"})


def test_an_action_that_needs_a_web_off_flag_is_excluded() -> None:
    # content_add_text is a real action; a fake registry entry naming `ocr` (off on the web) trips
    # rule 2. Its tool is the desktop one, so the rest of the catalogue is not needed.
    tools_doc = make_web_mcp_tools.json.loads(
        make_web_mcp_tools.TOOLS_JSON.read_text(encoding="utf-8")
    )
    only = {"tools": [t for t in tools_doc["tools"] if t["name"] == "content_add_text"]}
    registry = {"content.add_text": SimpleNamespace(requires=("ocr",))}
    with pytest.raises(make_web_mcp_tools.ExclusionError, match="needs ocr"):
        make_web_mcp_tools.build(only, excluded={}, registry=registry)
    platform = replace(WEB_PLATFORM, ocr=True)
    (entry,) = make_web_mcp_tools.build(only, excluded={}, registry=registry, platform=platform)
    assert entry["route"] == "action"
    assert entry["action"] == "content.add_text"
