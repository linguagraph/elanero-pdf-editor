"""Resources: page PNGs and page text, through the SDK client as a host sees them (design 2.12)."""

from __future__ import annotations

import asyncio
import base64
import io
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from PIL import Image

from pdfeditor.mcp import ServerConfig, read_tools
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.read_tools import UNTRUSTED
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

INVALID_PARAMS = -32602


def _folder(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], name: str
) -> tuple[ServerConfig, Path]:
    folder = tmp_path / name / "allowed"
    folder.mkdir(parents=True)
    target = folder / f"{name}.pdf"
    shutil.copyfile(fixture_pdf(name), target)
    return ServerConfig(allowed_dirs=(folder,)), target


def _run(config: ServerConfig, scenario: Callable[[Any], Any]) -> Any:
    async def main() -> Any:
        async with mcp_client(catalogue_module.TOOLS, config=config) as client:
            return await scenario(client)

    return asyncio.run(main())


async def _open(client: Any, path: Path) -> str:
    result = await client.call_tool("open_document", {"path": str(path)})
    return str(result.structured_content["doc"])


def _png_of(result: Any) -> Image.Image:
    block = result.contents[0]
    return Image.open(io.BytesIO(base64.b64decode(block.blob)))


def test_list_and_templates_carry_private_no_cache_hints(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _folder(tmp_path, fixture_pdf, "text_multipage")

    async def scenario(client: Any) -> tuple[Any, Any]:
        await _open(client, path)
        return await client.list_resources(), await client.list_resource_templates()

    listing, templates = _run(config, scenario)

    assert listing.ttl_ms == 0 and listing.cache_scope == "private"
    assert templates.ttl_ms == 0 and templates.cache_scope == "private"
    assert [r.name for r in listing.resources][:1] == ["text_multipage.pdf, page 1"]
    assert len(listing.resources) == 5
    assert all(r.uri.endswith(".png") and r.mime_type == "image/png" for r in listing.resources)
    assert {t.uri_template for t in templates.resource_templates} == {
        "elanero://doc/{doc}/page/{index}.png",
        "elanero://doc/{doc}/page/{index}/text",
    }


def test_listing_pages_one_hundred_per_result_with_a_cursor(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    # Five copies of a 25-page file: 125 pages, so the listing needs a second result.
    folder = tmp_path / "many" / "allowed"
    folder.mkdir(parents=True)
    source = fixture_pdf("many_pages")
    for number in range(5):
        shutil.copyfile(source, folder / f"copy{number}.pdf")
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> tuple[list[str], list[str]]:
        for number in range(5):
            await _open(client, folder / f"copy{number}.pdf")
        first = await client.list_resources()
        assert first.next_cursor is not None
        second = await client.list_resources(cursor=first.next_cursor)
        assert second.next_cursor is None
        return [r.uri for r in first.resources], [r.uri for r in second.resources]

    first, second = _run(config, scenario)

    assert len(first) == 100 and len(second) == 25
    assert len(set(first) | set(second)) == 125
    # Ordered by handle, then by page index (a number, so 10 comes after 9).
    keys = [(uri.split("/")[3], int(uri.split("/")[5].split(".")[0])) for uri in first + second]
    assert keys == sorted(keys)


def test_page_png_renders_at_96_dpi_and_respects_the_pixel_cap(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config, path = _folder(tmp_path, fixture_pdf, "text_multipage")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.read_resource(f"elanero://doc/{doc}/page/0.png")

    result = _run(config, scenario)
    picture = _png_of(result)
    assert picture.format == "PNG"
    assert abs(picture.width - round(595 * 96 / 72)) <= 1  # A4 at 96 dpi
    assert result.contents[0].mime_type == "image/png"

    # The same cap as render_page: a page over the limit is refused before it is drawn.
    monkeypatch.setattr(read_tools, "MAX_RENDER_PIXELS", 1000)

    async def too_big(client: Any) -> MCPError:
        doc = await _open(client, path)
        with pytest.raises(MCPError) as caught:
            await client.read_resource(f"elanero://doc/{doc}/page/0.png")
        return caught.value

    error = _run(config, too_big)
    assert error.error.code == INVALID_PARAMS
    assert error.error.data == {"code": "RENDER_TOO_LARGE", "reason": None, "retryable": False}


def test_text_resource_starts_with_the_untrusted_label(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _folder(tmp_path, fixture_pdf, "text_multipage")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.read_resource(f"elanero://doc/{doc}/page/1/text")

    result = _run(config, scenario)
    block = result.contents[0]
    assert block.mime_type == "text/plain"
    assert block.text.startswith(UNTRUSTED)
    assert "[page 2]" in block.text


def test_bad_uris_handles_and_pages_give_the_tools_errors(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _folder(tmp_path, fixture_pdf, "text_multipage")

    async def errors(client: Any, uri: str) -> MCPError:
        with pytest.raises(MCPError) as caught:
            await client.read_resource(uri)
        return caught.value

    async def scenario(client: Any) -> tuple[dict, list[MCPError]]:
        doc = await _open(client, path)
        tool = await client.call_tool("get_text", {"doc": doc, "pages": [9]})
        return tool.structured_content or {}, [
            await errors(client, "https://example.com/page/0.png"),
            await errors(client, "elanero://doc/doc_nope/page/01.png"),
            await errors(client, "elanero://doc/doc_nope/page/0.png"),
            await errors(client, f"elanero://doc/{doc}/page/9.png"),
            await errors(client, f"elanero://doc/{doc}/page/9/text"),
        ]

    tool_structured, (foreign, leading_zero, unknown, out_of_range_png, out_of_range_text) = _run(
        config, scenario
    )

    for error in (foreign, leading_zero):
        assert error.error.code == INVALID_PARAMS
        assert error.error.message == "Unknown resource URI."
    assert unknown.error.code == INVALID_PARAMS
    assert unknown.error.data == {"code": "UNKNOWN_HANDLE", "reason": "unknown", "retryable": False}
    assert out_of_range_png.error.data == tool_structured
    assert out_of_range_text.error.data == tool_structured
    assert out_of_range_text.error.message == "The arguments are not valid."


def test_an_expired_handle_is_reported_like_the_tools(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    clock = [0.0]
    folder = tmp_path / "expire" / "allowed"
    folder.mkdir(parents=True)
    shutil.copyfile(fixture_pdf("text_multipage"), folder / "expire.pdf")
    config = ServerConfig(allowed_dirs=(folder,), idle_seconds=60, clock=lambda: clock[0])

    async def scenario(client: Any) -> tuple[Any, Any]:
        doc = await _open(client, folder / "expire.pdf")
        clock[0] = 61.0  # the clean document is idle past the limit: the next call sweeps it
        tool = await client.call_tool("get_text", {"doc": doc})
        with pytest.raises(MCPError) as caught:
            await client.read_resource(f"elanero://doc/{doc}/page/0/text")
        return tool.structured_content, caught.value

    tool, error = _run(config, scenario)

    assert tool == {"code": "UNKNOWN_HANDLE", "reason": "expired", "retryable": False}
    assert error.error.code == INVALID_PARAMS
    assert error.error.data == tool


def test_reading_a_resource_does_not_change_the_document(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _folder(tmp_path, fixture_pdf, "text_multipage")

    async def scenario(client: Any) -> tuple[Any, Any]:
        doc = await _open(client, path)
        await client.read_resource(f"elanero://doc/{doc}/page/0.png")
        await client.read_resource(f"elanero://doc/{doc}/page/0/text")
        listing = await client.call_tool("list_documents", {})
        return listing.structured_content, doc

    listing, doc = _run(config, scenario)

    [row] = listing["documents"]
    assert row["doc"] == doc
    assert row["dirty"] is False


def test_a_page_index_with_too_many_digits_is_invalid_params(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 5000 digits is past Python's int() limit: it used to reach int() and come back as -32603.
    # The engine must not be reached at all for such a URI.
    config, path = _folder(tmp_path, fixture_pdf, "text_multipage")
    reached: list[str] = []

    def refuse(name: str) -> Callable[..., Any]:
        def spy(*args: Any, **kwargs: Any) -> Any:
            reached.append(name)
            raise AssertionError("the engine was called")

        return spy

    monkeypatch.setattr(read_tools, "render_page", refuse("render_page"))
    monkeypatch.setattr(read_tools, "get_text", refuse("get_text"))
    nines = "9" * 5000

    async def scenario(client: Any) -> tuple[MCPError, MCPError]:
        doc = await _open(client, path)
        errors_seen: list[MCPError] = []
        for uri in (
            f"elanero://doc/{doc}/page/{nines}.png",
            f"elanero://doc/{doc}/page/{nines}/text",
        ):
            with pytest.raises(MCPError) as caught:
                await client.read_resource(uri)
            errors_seen.append(caught.value)
        return errors_seen[0], errors_seen[1]

    png_error, text_error = _run(config, scenario)

    assert png_error.error.code == INVALID_PARAMS
    assert text_error.error.code == INVALID_PARAMS
    assert reached == []
