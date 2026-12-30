"""The action tools: decoding, the file policy on their paths, dispatch and error mapping (M1.4c).

No save path exists yet (M1.5), so the run tests check the in-memory result: the label, the
``executed`` flag and the document's dirty state. The file round trip comes with ``save_as``.
"""

from __future__ import annotations

import asyncio
import copy
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from pdfeditor import actions
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import decode as decode_module
from pdfeditor.mcp.catalogue import TOOLS, ToolDef
from pdfeditor.mcp.decode import decode_action_args
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.mcp.tools import action_tools
from tests.annotation_names import canonical_comment_names
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

ALLOWED_ACTIONS = tuple(tool for tool in action_tools())


def _tool(name: str) -> ToolDef:
    return next(tool for tool in ALLOWED_ACTIONS if tool.name == name)


def _sample(node: dict[str, Any], root: dict[str, Any], key: str, path_text: str) -> Any:
    """A minimal value that the schema accepts: required fields only, the first enum member, zero
    for numbers, an empty array, and a real file path for every ``*_path`` argument."""
    if "$ref" in node:
        return _sample(root["$defs"][node["$ref"].rsplit("/", 1)[-1]], root, key, path_text)
    if "anyOf" in node:
        return None  # an optional value: null is the smallest valid one
    if "enum" in node:
        return node["enum"][0]
    kind = node.get("type")
    if kind == "object":
        props = node.get("properties", {})
        return {
            name: _sample(props[name], root, name, path_text) for name in node.get("required", [])
        }
    if kind == "array":
        return []
    if kind in ("integer", "number"):
        return 0
    if kind == "boolean":
        return False
    if kind == "string":
        if key.endswith("_path"):
            return path_text
        return "doc_sample" if key == "doc" else "sample"
    return None


def _arguments(tool: ToolDef, path_text: str) -> dict[str, Any]:
    """The sample JSON for a tool, with the ``doc`` handle a real call would carry."""
    assert tool.input_schema is not None
    schema = dict(tool.input_schema)
    return _sample(schema, schema, "", path_text)


def _policy(folder: Path) -> FilePolicy:
    return FilePolicy((folder,), ())


def _sample_file(folder: Path, name: str = "sample.dat") -> Path:
    path = folder / name
    path.write_bytes(b"sample bytes")
    return path


def test_every_allowlisted_action_decodes_from_a_sample_json(tmp_path: Path) -> None:
    sample = _sample_file(tmp_path)
    policy = _policy(tmp_path)
    assert len(ALLOWED_ACTIONS) == 43
    for tool in ALLOWED_ACTIONS:
        assert tool.input_schema is not None
        arguments = _arguments(tool, str(sample))
        jsonschema.Draft202012Validator(dict(tool.input_schema)).validate(arguments)
        decoded = decode_action_args(tool, arguments, policy)
        assert isinstance(decoded, actions.REGISTRY[tool.action or ""].args), tool.name


def test_action_tool_schemas_are_the_generated_ones() -> None:
    import json

    from pdfeditor.bundle import data_path

    entries = json.loads(data_path("mcp", "tools.json").read_text(encoding="utf-8"))["tools"]
    by_name = {entry["name"]: entry for entry in entries}
    for tool in ALLOWED_ACTIONS:
        assert tool.input_schema == by_name[tool.name]["inputSchema"], tool.name
        assert "doc" in tool.input_schema["properties"], tool.name


def test_a_path_outside_the_allowed_folder_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    outside = _sample_file(tmp_path, "outside.pdf")
    with pytest.raises(ToolError) as refused:
        decode_action_args(
            _tool("pages_insert_file"),
            {"doc": "doc_x", "data_path": str(outside), "at": 0},
            _policy(folder),
        )
    assert refused.value.code == "PATH_NOT_ALLOWED"


def test_a_file_over_the_size_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(decode_module, "MAX_PATH_BYTES", 4)
    sample = _sample_file(tmp_path)
    arguments = _arguments(_tool("pages_insert_file"), str(sample))
    with pytest.raises(ToolError) as too_large:
        decode_action_args(_tool("pages_insert_file"), arguments, _policy(tmp_path))
    assert too_large.value.code == "FILE_TOO_LARGE"


def test_a_password_is_never_settable(tmp_path: Path) -> None:
    sample = _sample_file(tmp_path)
    tool = _tool("pages_insert_file")
    arguments = _arguments(tool, str(sample))
    arguments["password"] = "secret"  # the schema has no such key; decode must still ignore it
    decoded = decode_action_args(tool, arguments, _policy(tmp_path))
    assert decoded.password is None  # type: ignore[attr-defined]
    assert decoded.name == "sample.dat"  # type: ignore[attr-defined]  # the file's own name


def test_a_dotted_watermark_path_is_stored_as_the_base_name_only(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    image = _sample_file(folder, "logo.png")
    tool = _tool("marks_watermark")
    arguments = _arguments(tool, str(image))
    arguments["spec"]["image_path"] = str(image)
    decoded = decode_action_args(tool, arguments, _policy(folder))
    spec = decoded.spec  # type: ignore[attr-defined]
    assert spec.image == b"sample bytes"
    assert spec.image_path == "logo.png"


def test_a_watermark_image_outside_the_allowed_folder_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    outside = _sample_file(tmp_path, "logo.png")
    tool = _tool("marks_watermark")
    arguments = _arguments(tool, str(outside))
    arguments["spec"]["image_path"] = str(outside)
    with pytest.raises(ToolError) as refused:
        decode_action_args(tool, arguments, _policy(folder))
    assert refused.value.code == "PATH_NOT_ALLOWED"


def test_an_unknown_slot_in_an_enum_keyed_map_is_refused(tmp_path: Path) -> None:
    tool = _tool("marks_header_footer")
    arguments = _arguments(tool, str(_sample_file(tmp_path)))
    arguments["spec"]["texts"] = {"not_a_slot": "x"}
    with pytest.raises(ToolError) as invalid:
        decode_action_args(tool, arguments, _policy(tmp_path))
    assert invalid.value.code == "INVALID_ARGS"


def test_a_value_of_the_wrong_type_is_invalid_args_with_a_pointer(tmp_path: Path) -> None:
    tool = _tool("pages_rotate")
    arguments = {"doc": "doc_x", "pages": [0], "delta": "90"}
    with pytest.raises(ToolError) as invalid:
        decode_action_args(tool, arguments, _policy(tmp_path))
    assert invalid.value.code == "INVALID_ARGS"
    assert invalid.value.reason == "/delta"  # the field's pointer, never the client's value


def _run(
    folder: Path,
    scenario: Callable[[Any], Any],
    *,
    tools: tuple[ToolDef, ...] | None = None,
) -> Any:
    tool_table = (*TOOLS, *ALLOWED_ACTIONS) if tools is None else tools

    async def run() -> Any:
        async with mcp_client(tool_table, config=ServerConfig(allowed_dirs=(folder,))) as client:
            return await scenario(client)

    return asyncio.run(run())


def test_a_rotation_runs_and_marks_the_document_dirty(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "report.pdf")

    async def scenario(client: Any) -> tuple[Any, Any, Any]:
        opened = await client.call_tool("open_document", {"path": str(folder / "report.pdf")})
        doc = opened.structured_content["doc"]
        before = await client.call_tool("list_documents", {})
        rotated = await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        after = await client.call_tool("list_documents", {})
        return before.structured_content, rotated, after.structured_content

    before, rotated, after = _run(folder, scenario)
    assert before["documents"][0]["dirty"] is False
    assert rotated.is_error is False
    assert rotated.structured_content["executed"] is True
    assert after["documents"][0]["dirty"] is True


def test_an_unknown_handle_is_a_tool_error(tmp_path: Path) -> None:
    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "pages_rotate", {"doc": "doc_unknown", "pages": [0], "delta": 90}
        )

    result = _run(tmp_path, scenario)
    assert result.is_error is True
    assert result.structured_content["code"] == "UNKNOWN_HANDLE"


def test_a_missing_engine_capability_is_not_supported(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "report.pdf")
    # The tool passes the static filter (the table is given), and the session's check fails: the
    # run-time path of D39.
    monkeypatch.setattr(actions, "requirement_holds", lambda *_args: False)

    async def scenario(client: Any) -> Any:
        opened = await client.call_tool("open_document", {"path": str(folder / "report.pdf")})
        return await client.call_tool(
            "pages_rotate", {"doc": opened.structured_content["doc"], "pages": [0], "delta": 90}
        )

    result = _run(folder, scenario)
    assert result.is_error is True
    assert result.structured_content["code"] == "NOT_SUPPORTED"


def test_the_sdk_refuses_a_bad_argument_before_the_handler(tmp_path: Path) -> None:
    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "pages_rotate", {"doc": "doc_x", "pages": ["zero"], "delta": 90}
        )

    result = _run(tmp_path, scenario)
    assert result.is_error is True
    assert result.structured_content["code"] == "INVALID_ARGS"
    assert "zero" not in result.content[0].text


def test_a_password_argument_is_refused_by_the_schema(tmp_path: Path) -> None:
    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "pages_insert_file",
            {"doc": "doc_x", "data_path": str(_sample_file(tmp_path)), "at": 0, "password": "s"},
        )

    result = _run(tmp_path, scenario)
    assert result.is_error is True
    assert result.structured_content["code"] == "INVALID_ARGS"


def test_a_direct_decode_of_a_missing_argument_is_invalid_args(tmp_path: Path) -> None:
    arguments = copy.deepcopy({"doc": "doc_x", "at": 0})
    with pytest.raises(ToolError) as invalid:
        decode_action_args(_tool("pages_insert_file"), arguments, _policy(tmp_path))
    assert invalid.value.code == "INVALID_ARGS"


def test_a_restyle_without_a_label_undoes_under_the_desktop_label(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """With no label sent, the restyle takes the desktop's undo label (D40), and undo reports it."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("annotations"), folder / "notes.pdf")
    canonical_comment_names(folder / "notes.pdf")  # PyMuPDF 2.3 names unnamed comments at random

    async def scenario(client: Any) -> tuple[Any, Any]:
        opened = await client.call_tool("open_document", {"path": str(folder / "notes.pdf")})
        doc = opened.structured_content["doc"]
        restyled = await client.call_tool(
            "annotations_restyle",
            {
                "doc": doc,
                "refs": [{"page": 0, "name": "fitz-A0"}],
                "field": "opacity",
                "number": 0.5,
            },
        )
        undone = await client.call_tool("undo", {"doc": doc})
        return restyled, undone

    restyled, undone = _run(folder, scenario)
    assert restyled.is_error is False
    assert restyled.structured_content["label"] == "Change Opacity"
    assert undone.structured_content["redo_label"] == "Change Opacity"
