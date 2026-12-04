"""The generated tool catalogue (design m1.md 2.5 and 2.6, D37, D38): the committed file matches
the generator, every allowlisted tool is in it, and the two schema shapes come out as designed."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import make_mcp_tools  # noqa: E402
import web_package  # noqa: E402

from pdfeditor.mcp.catalogue import ALLOWED, TOOLS  # noqa: E402

pytestmark = pytest.mark.desktop_only


@pytest.fixture(scope="module")
def catalogue() -> dict[str, Any]:
    return json.loads(make_mcp_tools.OUTPUT.read_text(encoding="utf-8"))


def _tool(catalogue: dict[str, Any], name: str) -> dict[str, Any]:
    tools = {tool["name"]: tool for tool in catalogue["tools"]}
    return tools[name]


def test_the_committed_file_matches_the_generator() -> None:
    assert make_mcp_tools.check() == 0


def test_render_is_deterministic() -> None:
    assert make_mcp_tools.render() == make_mcp_tools.render()


def test_every_tool_is_listed_once_sorted_by_name(catalogue: dict[str, Any]) -> None:
    names = [tool["name"] for tool in catalogue["tools"]]
    expected = sorted(tool.name for tool in (*ALLOWED, *TOOLS))
    assert names == expected
    assert len(names) == len(set(names))
    assert catalogue["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_a_map_keyed_by_an_enum_lists_each_member(catalogue: dict[str, Any]) -> None:
    schema = _tool(catalogue, "marks_header_footer")["inputSchema"]
    texts = schema["$defs"]["HeaderFooter"]["properties"]["texts"]
    assert texts["type"] == "object"
    assert texts["additionalProperties"] is False
    assert sorted(texts["properties"]) == [
        "footer_center",
        "footer_left",
        "footer_right",
        "header_center",
        "header_left",
        "header_right",
    ]
    assert all(prop == {"type": "string"} for prop in texts["properties"].values())
    assert "required" not in texts


def test_a_dotted_path_field_gives_a_tool_local_watermark_copy(catalogue: dict[str, Any]) -> None:
    schema = _tool(catalogue, "marks_watermark")["inputSchema"]
    assert schema["required"] == ["doc", "spec", "pages"]  # every action takes the doc handle
    assert schema["properties"]["spec"] == {"$ref": "#/$defs/marks_watermark_Watermark"}
    copy = schema["$defs"]["marks_watermark_Watermark"]
    assert "image" not in copy["properties"]
    image_path = copy["properties"]["image_path"]
    assert image_path["type"] == "string"
    assert "allowed folder" in image_path["description"]
    assert "image_path" not in copy.get("required", [])
    # The shared Watermark definition is never created, so nothing else can pick up the bytes.
    assert "Watermark" not in schema["$defs"]


def test_the_web_package_leaves_the_catalogue_out() -> None:
    # D28: tools.json is read only by the desktop MCP server.
    assert web_package.is_excluded("data/mcp/tools.json")


def test_a_bytes_field_without_a_path_is_refused() -> None:
    from dataclasses import replace

    tool = next(tool for tool in ALLOWED if tool.action == "marks.watermark")
    with pytest.raises(TypeError, match="needs a path_fields entry"):
        make_mcp_tools.input_schema(replace(tool, path_fields={}))


def test_a_dotted_path_must_name_a_field_of_its_dataclass() -> None:
    from dataclasses import replace

    tool = next(tool for tool in ALLOWED if tool.action == "marks.watermark")
    with pytest.raises(ValueError, match="not a field"):
        make_mcp_tools.input_schema(replace(tool, path_fields={"spec.missing": "spec.x"}))
    with pytest.raises(ValueError, match="must map to"):
        make_mcp_tools.input_schema(replace(tool, path_fields={"spec.image": "other.image_path"}))
