"""The pixel cap on images read from a path (#1005, design security-fixes 3.2 to 3.4).

The refusal reads only the header, so the bomb fixtures are a PNG whose IHDR declares a large
picture and whose data is missing: the check must refuse it before anything decodes. The 36 MP
image is a real picture, and its round trip reads the saved file back in two other libraries.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import struct
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image

from pdfeditor import actions as actions_module
from pdfeditor.mcp import ServerConfig, service_tools
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp import decode as decode_module
from pdfeditor.mcp.catalogue import ToolDef
from pdfeditor.mcp.decode import check_image_pixels, decode_action_args
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.mcp.tools import action_tools
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

TOOLS = (*catalogue_module.TOOLS, *action_tools())


def _header_png(path: Path, width: int, height: int) -> Path:
    """A PNG whose header declares ``width`` by ``height`` pixels and carries no image data."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b""))
    return path


def _picture_png(path: Path, width: int, height: int) -> Path:
    """A real grey picture of the given size, so the engine can insert and render it."""
    Image.new("L", (width, height), 128).save(path, format="PNG")
    return path


def _run(config: ServerConfig, scenario: Callable[[Any], Any]) -> Any:
    async def main() -> Any:
        async with mcp_client(TOOLS, mode="2026-07-28", elicitation=True, config=config) as client:
            return await scenario(client)

    return asyncio.run(main())


def _tool(name: str) -> ToolDef:
    return next(tool for tool in TOOLS if tool.name == name)


def _decode(tool_name: str, path_argument: str, image: Path, folder: Path) -> object:
    """Decode the tool's sample arguments with ``image`` given as ``path_argument``, a dotted
    argument such as ``spec.image_path``."""
    from tests.mcp.test_action_tools import _arguments

    tool = _tool(tool_name)
    arguments = _arguments(tool, str(image))
    *parents, leaf = path_argument.split(".")
    container = arguments
    for part in parents:
        container = container.setdefault(part, {})
    container[leaf] = str(image)
    return decode_action_args(tool, arguments, FilePolicy((folder,), ()))


def test_the_cap_is_the_export_cap() -> None:
    assert decode_module.MAX_PATH_IMAGE_PIXELS == service_tools.MAX_EXPORT_PIXELS == 40_000_000


def test_a_header_over_the_cap_is_refused_and_one_at_the_cap_is_not(tmp_path: Path) -> None:
    over = _header_png(tmp_path / "over.png", 8000, 5001)  # 40,008,000 pixels
    at_cap = _header_png(tmp_path / "cap.png", 8000, 5000)  # exactly 40,000,000 pixels
    with pytest.raises(ToolError) as refused:
        check_image_pixels(over.read_bytes())
    assert refused.value.code == "FILE_TOO_LARGE"
    assert refused.value.reason == "image_pixels"
    check_image_pixels(at_cap.read_bytes())  # no error


def test_a_pillow_bomb_header_is_refused_as_image_pixels(tmp_path: Path) -> None:
    bomb = _header_png(tmp_path / "bomb.png", 20000, 20000)  # 400 MP, past Pillow's own limit
    with pytest.raises(ToolError) as refused:
        check_image_pixels(bomb.read_bytes())
    assert refused.value.reason == "image_pixels"


@pytest.mark.parametrize(
    ("tool_name", "path_argument"),
    [
        ("annotations_create", "image_path"),
        ("marks_watermark", "spec.image_path"),
        ("pages_insert_image", "data_path"),
        ("pages_insert_file", "data_path"),
    ],
)
def test_an_image_path_over_the_cap_is_refused_before_the_action(
    tmp_path: Path, tool_name: str, path_argument: str
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    bomb = _header_png(folder / "bomb.png", 8000, 6000)  # 48 MP in a few dozen bytes
    with pytest.raises(ToolError) as refused:
        _decode(tool_name, path_argument, bomb, folder)
    assert refused.value.code == "FILE_TOO_LARGE"
    assert refused.value.reason == "image_pixels"


def test_an_image_path_at_the_cap_is_decoded_to_the_action(tmp_path: Path) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    picture = _header_png(folder / "cap.png", 8000, 5000)
    decoded = _decode("pages_insert_image", "data_path", picture, folder)
    assert decoded.data == picture.read_bytes()  # type: ignore[attr-defined]


def test_a_pdf_path_for_insert_file_is_not_probed_as_an_image(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """pages_insert_file takes a PDF too: the header check leaves a PDF to the action (#1027)."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    pdf = folder / "text_multipage.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), pdf)
    decoded = _decode("pages_insert_file", "data_path", pdf, folder)
    assert decoded.data == pdf.read_bytes()  # type: ignore[attr-defined]


def test_a_merge_image_source_over_the_pixel_cap_is_refused_before_any_write(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "text.pdf")
    bomb = _header_png(folder / "bomb.png", 8000, 6000)
    out = folder / "merged.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "merge_files",
            {"paths": [str(folder / "text.pdf"), str(bomb)], "out_path": str(out)},
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "FILE_TOO_LARGE"
    assert result.structured_content["reason"] == "image_pixels"
    assert not out.exists()


def test_a_merge_image_source_over_the_byte_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An image source is held to the 64 MiB path cap, not the 512 MiB file cap (D6). The cap is
    scaled down here so the test does not write 64 MiB."""
    monkeypatch.setattr(service_tools, "MAX_PATH_BYTES", 64)
    folder = tmp_path / "allowed"
    folder.mkdir()
    picture = folder / "picture.png"
    Image.new("L", (64, 64), 7).save(picture, format="PNG", compress_level=0)
    assert picture.stat().st_size > 64
    out = folder / "merged.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "merge_files", {"paths": [str(picture)], "out_path": str(out)}
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "FILE_TOO_LARGE"
    assert not out.exists()


def test_a_36_mp_image_inserted_by_the_server_round_trips(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    source = folder / "text_multipage.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), source)
    picture = _picture_png(folder / "picture.png", 6000, 6000)  # 36 MP, under the cap
    copy = folder / "edited.pdf"
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        opened = await client.call_tool("open_document", {"path": str(source)})
        doc = opened.structured_content["doc"]
        pages = opened.structured_content["pages"]
        inserted = await client.call_tool(
            "pages_insert_image", {"doc": doc, "at": 0, "data_path": str(picture)}
        )
        assert not inserted.is_error, inserted.content
        saved = await client.call_tool("save_as", {"doc": doc, "path": str(copy)})
        assert not saved.is_error, saved.content
        await client.call_tool("close_document", {"doc": doc})
        return pages

    pages = _run(config, scenario)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before  # the source is untouched
    with pikepdf.open(copy) as pdf:
        assert len(pdf.pages) == pages + 1
    with pdfium.PdfDocument(str(copy)) as rendered:
        assert len(rendered) == pages + 1
        image = rendered[0].render(scale=0.25).to_pil()
        assert image.getextrema() != ((255, 255), (255, 255), (255, 255))  # not blank


@pytest.mark.parametrize(
    ("tool_name", "path_argument"),
    [
        ("annotations_create", "image_path"),
        ("marks_watermark", "spec.image_path"),
        ("pages_insert_image", "data_path"),
    ],
)
def test_a_refused_over_cap_image_changes_nothing_end_to_end(
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    path_argument: str,
) -> None:
    """Through the server: the refusal leaves the undo reply and the page content as they were,
    and the engine action is never called (the decode-only tests stop before the action)."""
    from tests.mcp.test_action_tools import _arguments

    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "text.pdf")
    bomb = _header_png(folder / "bomb.png", 8000, 6000)  # 48 MP, refused by the header
    arguments = _arguments(_tool(tool_name), str(bomb))
    *parents, leaf = path_argument.split(".")
    container = arguments
    for part in parents:
        container = container.setdefault(part, {})
    container[leaf] = str(bomb)
    calls: list[object] = []

    def spy(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("the engine action must not run for a refused image")

    monkeypatch.setattr(actions_module, "run", spy)

    async def scenario(client: Any) -> Any:
        opened = await client.call_tool("open_document", {"path": str(folder / "text.pdf")})
        doc = opened.structured_content["doc"]
        before = {
            "undo": await client.call_tool("undo", {"doc": doc}),
            "objects": await client.call_tool("list_page_objects", {"doc": doc, "page": 0}),
            "text": await client.call_tool("get_text", {"doc": doc, "pages": [0]}),
        }
        refused = await client.call_tool(tool_name, {**arguments, "doc": doc})
        after = {
            "undo": await client.call_tool("undo", {"doc": doc}),
            "objects": await client.call_tool("list_page_objects", {"doc": doc, "page": 0}),
            "text": await client.call_tool("get_text", {"doc": doc, "pages": [0]}),
            "documents": await client.call_tool("list_documents", {}),
        }
        return refused, before, after

    config = ServerConfig(allowed_dirs=(folder,))
    refused, before, after = _run(config, scenario)
    assert refused.is_error and refused.structured_content["code"] == "FILE_TOO_LARGE"
    assert refused.structured_content["reason"] == "image_pixels"
    assert calls == []
    assert after["undo"].is_error == before["undo"].is_error
    assert after["undo"].structured_content == before["undo"].structured_content
    assert after["objects"].structured_content == before["objects"].structured_content
    assert after["text"].structured_content == before["text"].structured_content
    assert after["documents"].structured_content["documents"][0]["dirty"] is False


def test_a_merge_source_whose_content_disagrees_with_its_name_is_refused_before_any_write(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """Issue #1054: an image named .pdf and a PDF named .png (owner password only, so the
    encryption refusal would not catch it under the image name) are both refused as content."""
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "text.pdf")
    fake_pdf = _header_png(folder / "x.pdf", 8000, 6000)
    locked_png = folder / "z.png"
    shutil.copyfile(fixture_pdf("encrypted"), locked_png)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    out = folder / "merged.pdf"

    for second in (fake_pdf, locked_png):

        async def scenario(client: Any, source: Path = second) -> Any:
            return await client.call_tool(
                "merge_files",
                {"paths": [str(folder / "text.pdf"), str(source)], "out_path": str(out)},
            )

        result = _run(config, scenario)
        assert result.is_error, second.name
        assert result.structured_content["code"] == "OPEN_FAILED", second.name
        assert result.structured_content["reason"] == "content_mismatch", second.name
        assert not out.exists()
