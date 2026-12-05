"""Export tools (design m1.md 2.13, M1.8c): export_page_images and export_document.

The image round trips open each file with Pillow and compare its size with the page box; the Word
file is opened as a zip with its document part. The cancel tests stand a slow step in front of the
real one, so the client's cancel arrives while the work is still running.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import shutil
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest
from mcp.shared.exceptions import MCPError
from PIL import Image

from pdfeditor.mcp import ServerConfig, service_tools
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.services import export as exporting
from pdfeditor.services.export import images as page_images
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

TOOLS = catalogue_module.TOOLS


def _run(config: ServerConfig, scenario: Callable[[Any], Any], answer: str = "decline") -> Any:
    async def main() -> Any:
        async with mcp_client(
            TOOLS, mode="2026-07-28", elicitation=True, answer=answer, config=config
        ) as client:
            return await scenario(client)

    return asyncio.run(main())


def _folder(tmp_path: Path, fixture_pdf: Callable[[str], Path], *names: str) -> Path:
    folder = tmp_path / "allowed"
    folder.mkdir()
    for name in names:
        shutil.copyfile(fixture_pdf(name), folder / f"{name}.pdf")
    return folder


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _temp_files(folder: Path) -> list[Path]:
    return sorted(folder.glob(".*.tmp"))


def _page_text(path: Path, index: int) -> str:
    with pdfium.PdfDocument(str(path)) as pdf:
        return str(pdf[index].get_textpage().get_text_range())


def _page_size_points(path: Path, index: int) -> tuple[float, float]:
    with pdfium.PdfDocument(str(path)) as pdf:
        width, height = pdf[index].get_size()
        return float(width), float(height)


async def _open(client: Any, path: Path) -> str:
    result = await client.call_tool("open_document", {"path": str(path)})
    return str(result.structured_content["doc"])


def test_page_images_round_trip_png_matches_the_page_size(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "pictures"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "export_page_images",
            {"doc": doc, "pages": [4, 0], "format": "png", "dpi": 72, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    assert sorted(path.name for path in out_dir.iterdir()) == [
        "text_multipage-1.png",
        "text_multipage-5.png",
    ]
    # At 72 dpi one point is one pixel, so each image is the page box in points (+/- 1 px).
    for name, index in (("text_multipage-5.png", 4), ("text_multipage-1.png", 0)):
        with Image.open(out_dir / name) as picture:
            assert picture.format == "PNG"
            picture.load()
            width, height = _page_size_points(source, index)
            assert abs(picture.width - width) <= 1
            assert abs(picture.height - height) <= 1
            low, high = picture.convert("L").getextrema()
            assert low < high, f"{name} rendered blank"
    assert _temp_files(out_dir) == []


def test_page_images_jpeg_at_a_higher_dpi_scales_the_pixels(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "pictures"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "export_page_images",
            {"doc": doc, "pages": [0], "format": "jpeg", "dpi": 144, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    # One page: the name still carries its page number, and the file is a JPEG.
    assert [path.name for path in out_dir.iterdir()] == ["text_multipage-1.jpg"]
    with Image.open(out_dir / "text_multipage-1.jpg") as picture:
        assert picture.format == "JPEG"
        picture.load()
        width, height = _page_size_points(source, 0)
        assert abs(picture.width - width * 2) <= 2  # 144 dpi is twice 72
        assert abs(picture.height - height * 2) <= 2


def test_page_images_refuse_an_existing_name_and_write_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """Nothing is replaced, even in an overwrite folder (as split, D20): one taken name means no
    picture is written."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "pictures"
    out_dir.mkdir()
    taken = out_dir / "text_multipage-2.png"
    taken.write_bytes(b"keep me")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder, out_dir))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "export_page_images",
            {"doc": doc, "format": "png", "dpi": 36, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "TARGET_EXISTS"
    assert [path.name for path in out_dir.iterdir()] == ["text_multipage-2.png"]
    assert taken.read_bytes() == b"keep me"


def test_cancelled_page_images_leave_no_file_behind(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first page is written, the client's progress arrives, and the second page is slow. The
    cancel is seen before the next page, so the first file is removed too."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "pictures"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = page_images.render_page
    calls: list[int] = []

    def slow_render(doc: Any, index: int, options: Any) -> Any:
        calls.append(index)
        if len(calls) == 2:
            time.sleep(1.0)
        return real(doc, index, options)

    monkeypatch.setattr(page_images, "render_page", slow_render)

    async def scenario(client: Any) -> None:
        progressed = asyncio.Event()

        async def on_progress(progress: float, total: float | None, message: Any = None) -> None:
            progressed.set()

        doc = await _open(client, source)
        task = asyncio.create_task(
            client.call_tool(
                "export_page_images",
                {"doc": doc, "pages": [0, 1, 2], "format": "png", "out_dir": str(out_dir)},
                progress_callback=on_progress,
            )
        )
        await asyncio.wait_for(progressed.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await client.call_tool("list_documents", {})  # answers once the cancelled call has ended

    _run(config, scenario)
    assert list(out_dir.iterdir()) == []
    assert _temp_files(out_dir) == []


def test_export_document_round_trips_txt_html_and_docx(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    word = _page_text(source, 2).split()[0]
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        results = {}
        for fmt in ("txt", "html", "docx"):
            results[fmt] = await client.call_tool(
                "export_document",
                {"doc": doc, "pages": [2], "format": fmt, "out_path": str(folder / f"out.{fmt}")},
            )
        return results

    results = _run(config, scenario)
    for fmt, result in results.items():
        assert not result.is_error, (fmt, result.content)
    assert word in (folder / "out.txt").read_text(encoding="utf-8")
    assert word in (folder / "out.html").read_text(encoding="utf-8")
    with zipfile.ZipFile(folder / "out.docx") as archive:
        assert "word/document.xml" in archive.namelist()
        assert word in archive.read("word/document.xml").decode("utf-8")
    assert _temp_files(folder) == []


def test_export_document_refuses_a_suffix_that_does_not_match_the_format(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, folder / "text_multipage.pdf")
        return await client.call_tool(
            "export_document",
            {"doc": doc, "format": "docx", "out_path": str(folder / "out.txt")},
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "INVALID_ARGS"
    assert result.structured_content["reason"] == "suffix"
    assert not (folder / "out.txt").exists()


def test_export_document_refused_overwrite_keeps_the_file(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out = folder / "out.docx"
    out.write_bytes(b"not replaced")
    before = _digest(out)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "export_document", {"doc": doc, "format": "docx", "out_path": str(out)}
        )

    declined = _run(config, scenario, answer="decline")
    assert declined.is_error and declined.structured_content["code"] == "DECLINED"
    assert _digest(out) == before
    assert _temp_files(folder) == []

    accepted = _run(config, scenario, answer="accept")
    assert not accepted.is_error, accepted.content
    with zipfile.ZipFile(out) as archive:
        assert "word/document.xml" in archive.namelist()


def test_cancelled_export_document_writes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out = folder / "out.txt"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = exporting.export_document

    def paused_export(*args: Any, **kwargs: Any) -> Any:
        time.sleep(1.0)
        return real(*args, **kwargs)

    monkeypatch.setattr(exporting, "export_document", paused_export)

    async def scenario(client: Any) -> None:
        doc = await _open(client, source)
        task = asyncio.create_task(
            client.call_tool("export_document", {"doc": doc, "format": "txt", "out_path": str(out)})
        )
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await client.call_tool("list_documents", {})

    _run(config, scenario)
    assert not out.exists()
    assert _temp_files(folder) == []


def test_export_paths_outside_the_allowed_folders_are_refused(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> tuple[Any, Any]:
        doc = await _open(client, folder / "text_multipage.pdf")
        pictures = await client.call_tool(
            "export_page_images", {"doc": doc, "format": "png", "out_dir": str(outside)}
        )
        document = await client.call_tool(
            "export_document",
            {"doc": doc, "format": "txt", "out_path": str(outside / "out.txt")},
        )
        return pictures, document

    pictures, document = _run(config, scenario)
    assert pictures.is_error and pictures.structured_content["code"] == "PATH_NOT_ALLOWED"
    assert document.is_error and document.structured_content["code"] == "PATH_NOT_ALLOWED"
    assert list(outside.iterdir()) == []


def test_an_encrypted_source_cannot_be_opened_for_export(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """Export tools work on an open handle, and the handle refuses every encrypted file (D21), so
    an encrypted source never reaches an export. Owner-password-only files are refused too."""
    folder = _folder(tmp_path, fixture_pdf, "encrypted", "encrypted_owner_only")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> tuple[Any, Any]:
        locked = await client.call_tool("open_document", {"path": str(folder / "encrypted.pdf")})
        owner = await client.call_tool(
            "open_document", {"path": str(folder / "encrypted_owner_only.pdf")}
        )
        return locked, owner

    locked, owner = _run(config, scenario)
    assert locked.is_error and locked.structured_content["code"] == "ENCRYPTED_NOT_SUPPORTED"
    assert owner.is_error and owner.structured_content["code"] == "ENCRYPTED_NOT_SUPPORTED"


def test_page_images_over_the_pixel_cap_are_refused_before_any_write(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap is checked for every page before the first render, so no picture is written."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    out_dir = folder / "pictures"
    out_dir.mkdir()
    monkeypatch.setattr(service_tools, "MAX_EXPORT_PIXELS", 1000)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, folder / "text_multipage.pdf")
        return await client.call_tool(
            "export_page_images",
            {"doc": doc, "pages": [0, 1], "format": "png", "dpi": 72, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "RENDER_TOO_LARGE"
    assert list(out_dir.iterdir()) == []


def test_bad_page_lists_are_invalid_args_for_both_export_tools(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """An out-of-range or repeated page is INVALID_ARGS. For export_document the request is also
    made over an existing target, and the answer is INVALID_ARGS, not a question: the client
    would decline, so a question would show as DECLINED."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    out_dir = folder / "pictures"
    out_dir.mkdir()
    existing = folder / "out.txt"
    existing.write_bytes(b"keep me")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    bad_lists = ([99], [0, 0])

    async def scenario(client: Any) -> list[Any]:
        doc = await _open(client, folder / "text_multipage.pdf")
        results = []
        for pages in bad_lists:
            results.append(
                await client.call_tool(
                    "export_page_images",
                    {"doc": doc, "pages": pages, "format": "png", "out_dir": str(out_dir)},
                )
            )
            results.append(
                await client.call_tool(
                    "export_document",
                    {"doc": doc, "pages": pages, "format": "txt", "out_path": str(existing)},
                )
            )
        return results

    results = _run(config, scenario, answer="decline")
    for result in results:
        assert result.is_error and result.structured_content["code"] == "INVALID_ARGS"
        assert result.structured_content["reason"] == "page_list"
    assert list(out_dir.iterdir()) == []
    assert existing.read_bytes() == b"keep me"


def test_export_page_images_name_that_appears_mid_export_is_refused_and_removed(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer takes the name of page 2 while page 1 is being written. Page 2 is refused
    with TARGET_EXISTS, the other writer's file is kept as it is, and page 1 is removed."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    out_dir = folder / "pictures"
    out_dir.mkdir()
    taken = out_dir / "text_multipage-2.png"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = page_images.render_page
    renders: list[int] = []

    def racing_render(doc: Any, index: int, options: Any) -> Any:
        renders.append(index)
        if len(renders) == 2:  # the second page is about to be written
            taken.write_bytes(b"someone else")
        return real(doc, index, options)

    monkeypatch.setattr(page_images, "render_page", racing_render)

    async def scenario(client: Any) -> Any:
        doc = await _open(client, folder / "text_multipage.pdf")
        return await client.call_tool(
            "export_page_images",
            {"doc": doc, "pages": [0, 1], "format": "png", "dpi": 36, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "TARGET_EXISTS"
    assert [path.name for path in out_dir.iterdir()] == ["text_multipage-2.png"]
    assert taken.read_bytes() == b"someone else"


def test_export_document_without_elicitation_refuses_an_existing_target(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """A client that did not declare form elicitation gets -32021 for an existing target, and the
    file is kept. The same request for a new name is written (no question is needed)."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out = folder / "out.txt"
    out.write_bytes(b"keep me")
    before = _digest(out)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def main() -> tuple[MCPError, Any]:
        async with mcp_client(TOOLS, mode="2026-07-28", config=config) as client:
            doc = await _open(client, source)
            with pytest.raises(MCPError) as caught:
                await client.call_tool(
                    "export_document", {"doc": doc, "format": "txt", "out_path": str(out)}
                )
            fresh = await client.call_tool(
                "export_document",
                {"doc": doc, "format": "txt", "out_path": str(folder / "new.txt")},
            )
            return caught.value, fresh

    error, fresh = asyncio.run(main())
    assert error.code == -32021
    assert _digest(out) == before
    assert _temp_files(folder) == []
    assert not fresh.is_error, fresh.content
    assert (folder / "new.txt").exists()


def test_page_images_export_without_hard_links_writes_files_and_refuses_a_taken_name(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a filesystem without hard links (FAT, exFAT, many shares) export still writes every page,
    and a name that exists is still TARGET_EXISTS and never replaced (#932)."""

    def refuse_links(src: str, dst: str) -> None:
        raise OSError(errno.EPERM, "hard links are not supported here", dst)

    monkeypatch.setattr("pdfeditor.core.safe_output.os.link", refuse_links)
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "pictures"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder, out_dir))

    async def export(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "export_page_images",
            {"doc": doc, "pages": [0, 1], "format": "png", "dpi": 36, "out_dir": str(out_dir)},
        )

    result = _run(config, export)
    assert not result.is_error, result.content
    names = ["text_multipage-1.png", "text_multipage-2.png"]
    assert sorted(path.name for path in out_dir.iterdir()) == names
    assert _temp_files(out_dir) == []
    digests = {name: _digest(out_dir / name) for name in names}

    again = _run(config, export)
    assert again.is_error and again.structured_content["code"] == "TARGET_EXISTS"
    assert {name: _digest(out_dir / name) for name in names} == digests
    assert _temp_files(out_dir) == []
