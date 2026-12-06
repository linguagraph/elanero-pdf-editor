"""The lifecycle tools through the SDK client, as a host sees them (design m1.md 2.5, M1.2)."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


def _config(folder: Path) -> ServerConfig:
    return ServerConfig(allowed_dirs=(folder,))


def test_open_list_and_close_round_trip_over_the_sdk(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    source = fixture_pdf("text_multipage")
    shutil.copyfile(source, folder / "report.pdf")

    async def scenario() -> tuple[dict, dict, dict, dict]:
        async with mcp_client(catalogue_module.TOOLS, config=_config(folder)) as client:
            opened = await client.call_tool("open_document", {"path": str(folder / "report.pdf")})
            handle = opened.structured_content["doc"]
            listed = await client.call_tool("list_documents", {})
            closed = await client.call_tool("close_document", {"doc": handle})
            after = await client.call_tool("list_documents", {})
            return (
                opened.structured_content,
                listed.structured_content,
                closed.structured_content,
                after.structured_content,
            )

    opened, listed, closed, after = asyncio.run(scenario())

    assert opened["file_name"] == "report.pdf" and opened["pages"] >= 1
    assert [d["doc"] for d in listed["documents"]] == [opened["doc"]]
    assert closed == {"closed": True}
    assert after == {"documents": []}


def test_a_path_outside_the_allowed_folder_is_a_tool_error_with_a_reason(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    outside = tmp_path / "elsewhere.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), outside)

    async def scenario() -> tuple[bool, dict]:
        async with mcp_client(catalogue_module.TOOLS, config=_config(folder)) as client:
            result = await client.call_tool("open_document", {"path": str(outside)})
            return result.is_error, result.structured_content

    is_error, structured = asyncio.run(scenario())

    assert is_error is True
    assert structured == {"code": "PATH_NOT_ALLOWED", "reason": "outside", "retryable": False}


def test_an_unknown_handle_is_a_tool_error_not_a_protocol_fault(tmp_path: Path) -> None:
    async def scenario() -> dict:
        async with mcp_client(catalogue_module.TOOLS, config=_config(tmp_path)) as client:
            result = await client.call_tool("close_document", {"doc": "doc_abcdefghijklmnopqrs"})
            assert result.is_error is True
            return result.structured_content or {}

    assert asyncio.run(scenario())["code"] == "UNKNOWN_HANDLE"


def test_a_wrong_argument_is_invalid_args_with_a_pointer(tmp_path: Path) -> None:
    async def scenario() -> dict:
        async with mcp_client(catalogue_module.TOOLS, config=_config(tmp_path)) as client:
            result = await client.call_tool("open_document", {"path": 42})
            return result.structured_content or {}

    structured = asyncio.run(scenario())

    assert structured["code"] == "INVALID_ARGS"
    assert structured["reason"] == "/path"


def _titled_copy(folder: Path, source: Path, title: str) -> Path:
    """A copy of ``source`` with ``title`` in its Info dictionary, written per test."""
    import pikepdf

    target = folder / "titled.pdf"
    with pikepdf.open(source) as pdf:
        pdf.docinfo["/Title"] = title
        pdf.save(target)
    return target


@pytest.mark.parametrize(
    ("title", "expected_length", "truncated"),
    [("T" * 5000, 1024, True), ("Quarterly report", 16, False)],
)
def test_open_caps_the_title_and_says_when_it_was_cut(
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    title: str,
    expected_length: int,
    truncated: bool,
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    path = _titled_copy(folder, fixture_pdf("text_multipage"), title)

    async def scenario() -> dict:
        async with mcp_client(catalogue_module.TOOLS, config=_config(folder)) as client:
            opened = await client.call_tool("open_document", {"path": str(path)})
            return opened.structured_content

    structured = asyncio.run(scenario())

    assert len(structured["title"]) == expected_length
    assert structured["title_truncated"] is truncated
