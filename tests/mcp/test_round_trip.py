"""The round trip (AGENTS.md, design m1.md section 4, M1.5): an edit made through the action path is
saved as a copy, reopened through the handle layer, and read back by two independent libraries
(pikepdf and pypdfium2), not only by the engine that wrote it.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest

from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.tools import action_tools
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


def _run(config: ServerConfig, scenario: Callable[[Any], Any]) -> Any:
    async def main() -> Any:
        tools = (*catalogue_module.TOOLS, *action_tools())
        async with mcp_client(tools, config=config) as client:
            return await scenario(client)

    return asyncio.run(main())


def _folder(tmp_path: Path, fixture_pdf: Callable[[str], Path], name: str) -> tuple[Path, Path]:
    folder = tmp_path / "allowed"
    folder.mkdir()
    source = folder / f"{name}.pdf"
    shutil.copyfile(fixture_pdf(name), source)
    return folder, source


def test_rotate_then_save_as_reopens_with_the_change_in_two_libraries(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    copy = folder / "edited.pdf"

    async def scenario(client: Any) -> dict[str, Any]:
        opened = await client.call_tool("open_document", {"path": str(source)})
        doc = opened.structured_content["doc"]
        pages = opened.structured_content["pages"]
        rotated = await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        saved = await client.call_tool("save_as", {"doc": doc, "path": str(copy)})
        closed = await client.call_tool("close_document", {"doc": doc})
        reopened = await client.call_tool("open_document", {"path": str(copy)})
        new_doc = reopened.structured_content["doc"]
        info = await client.call_tool("get_page_info", {"doc": new_doc, "pages": [0, 1]})
        return {
            "pages": pages,
            "rotated": rotated.is_error,
            "saved": saved.structured_content,
            "closed": (closed.is_error, closed.structured_content),
            "reopened_pages": reopened.structured_content["pages"],
            "rotation": [row["rotation"] for row in info.structured_content["pages"]],
        }

    result = _run(ServerConfig(allowed_dirs=(folder,)), scenario)

    assert result["rotated"] is False
    assert result["saved"] == {
        "file_name": "edited.pdf",
        "incremental": False,
        "signatures_kept": False,
    }
    assert result["closed"] == (False, {"closed": True})  # saved as a copy: no discard needed
    assert result["reopened_pages"] == result["pages"]
    assert result["rotation"][0] == 90
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original  # the source is untouched

    with pikepdf.open(copy) as pdf:
        assert len(pdf.pages) == result["pages"]
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) % 360 == 90

    with pdfium.PdfDocument(str(copy)) as pdf:
        assert len(pdf) == result["pages"]
        assert pdf[0].get_rotation() == 90
        for index in range(len(pdf)):
            bitmap = pdf[index].render(scale=0.5)
            image = bitmap.to_pil()
            assert image.getextrema() != ((255, 255), (255, 255), (255, 255)), f"page {index} blank"
