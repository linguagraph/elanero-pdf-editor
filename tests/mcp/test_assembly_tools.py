"""Assembly tools (design m1.md 2.13, M1.8b): extract_pages, split_document and merge_files.

The round trips read each written file back with pikepdf and render it with pypdfium2, not only
with the engine that wrote it. The cancel tests stand a slow step in front of the real one, so the
client's cancel arrives while the work is still running.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image

from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.jobs import CancelToken, no_progress
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.read_tools import UNTRUSTED
from pdfeditor.services import assembly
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


def _pdfs(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.glob("*.pdf"))


def _temp_files(folder: Path) -> list[Path]:
    return sorted(folder.glob(".*.tmp"))


def _page_text(path: Path, index: int) -> str:
    with pdfium.PdfDocument(str(path)) as pdf:
        return str(pdf[index].get_textpage().get_text_range())


def _read_back(path: Path, pages: int) -> None:
    """The file opens in pikepdf with ``pages`` pages, and every page renders non-blank."""
    with pikepdf.open(path) as pdf:
        assert len(pdf.pages) == pages
    with pdfium.PdfDocument(str(path)) as rendered:
        assert len(rendered) == pages
        for index in range(pages):
            low, high = rendered[index].render(scale=0.5).to_pil().convert("L").getextrema()
            assert low < high, f"page {index} rendered blank"


async def _open(client: Any, path: Path) -> str:
    result = await client.call_tool("open_document", {"path": str(path)})
    return str(result.structured_content["doc"])


def _png(path: Path) -> Path:
    picture = Image.new("RGB", (120, 80), (200, 30, 30))
    picture.paste((0, 0, 0), (0, 0, 60, 80))  # two tones, so the page is not blank
    picture.save(path, format="PNG")
    return path


def _wait_for_token(token: CancelToken, label: str) -> None:
    """Stand-in for a long step: runs until the client cancels, then stops like the real step."""
    deadline = time.monotonic() + 10
    while not token.cancelled and time.monotonic() < deadline:
        time.sleep(0.01)
    token.check()  # raises Cancelled, as the real step does
    raise AssertionError(f"the cancel did not reach {label}")


def test_extract_round_trip_keeps_the_chosen_pages_in_order(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out = folder / "picked.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "extract_pages", {"doc": doc, "pages": [4, 0, 2], "out_path": str(out)}
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    _read_back(out, 3)
    assert _page_text(out, 0) == _page_text(source, 4)
    assert _page_text(out, 1) == _page_text(source, 0)
    assert _page_text(out, 2) == _page_text(source, 2)
    assert _temp_files(folder) == []


def test_extract_refused_overwrite_keeps_the_file_and_accepted_one_replaces_it(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out = folder / "picked.pdf"
    out.write_bytes(b"not replaced")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "extract_pages", {"doc": doc, "pages": [1], "out_path": str(out)}
        )

    declined = _run(config, scenario, answer="decline")
    assert declined.is_error and declined.structured_content["code"] == "DECLINED"
    assert out.read_bytes() == b"not replaced"
    assert _temp_files(folder) == []

    accepted = _run(config, scenario, answer="accept")
    assert not accepted.is_error, accepted.content
    _read_back(out, 1)


def test_cancelled_extract_writes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy is made after a short pause, and the client cancels during the pause. The cancel
    is seen before the write, so no output file and no temp file are left."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out = folder / "picked.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = assembly.extract

    def paused_extract(engine: Any, doc: Any, pages: Any) -> Any:
        time.sleep(1.0)
        return real(engine, doc, pages)

    monkeypatch.setattr(assembly, "extract", paused_extract)

    async def scenario(client: Any) -> None:
        doc = await _open(client, source)
        task = asyncio.create_task(
            client.call_tool("extract_pages", {"doc": doc, "pages": [0], "out_path": str(out)})
        )
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await client.call_tool("list_documents", {})  # answers once the cancelled call has ended

    _run(config, scenario)
    assert not out.exists()
    assert _temp_files(folder) == []


def test_split_by_pages_round_trip_writes_one_file_per_part(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = tmp_path / "allowed" / "parts"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "split_document",
            {"doc": doc, "mode": "pages", "pages_per_file": 2, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    assert result.structured_content["parts"] == 3
    assert _pdfs(out_dir) == [
        "text_multipage_part1.pdf",
        "text_multipage_part2.pdf",
        "text_multipage_part3.pdf",
    ]
    for name, pages in zip(_pdfs(out_dir), (2, 2, 1), strict=True):
        _read_back(out_dir / name, pages)
    assert _page_text(out_dir / "text_multipage_part3.pdf", 0) == _page_text(source, 4)


def test_split_by_ranges_and_by_bookmarks_keep_every_page(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage", "outline")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    ranges_dir = folder / "ranges"
    marks_dir = folder / "marks"
    ranges_dir.mkdir()
    marks_dir.mkdir()

    async def scenario(client: Any) -> tuple[Any, Any]:
        doc = await _open(client, folder / "text_multipage.pdf")
        by_range = await client.call_tool(
            "split_document",
            {"doc": doc, "mode": "ranges", "ranges": [[0, 1], [4]], "out_dir": str(ranges_dir)},
        )
        outline_doc = await _open(client, folder / "outline.pdf")
        by_mark = await client.call_tool(
            "split_document",
            {"doc": outline_doc, "mode": "bookmarks", "out_dir": str(marks_dir)},
        )
        return by_range, by_mark

    by_range, by_mark = _run(config, scenario)
    assert not by_range.is_error, by_range.content
    assert _pdfs(ranges_dir) == ["text_multipage_part1.pdf", "text_multipage_part2.pdf"]
    _read_back(ranges_dir / "text_multipage_part1.pdf", 2)
    _read_back(ranges_dir / "text_multipage_part2.pdf", 1)
    assert not by_mark.is_error, by_mark.content
    counts = []
    for path in sorted(marks_dir.glob("*.pdf")):
        with pikepdf.open(path) as pdf:
            counts.append(len(pdf.pages))
    assert sum(counts) == 6  # the outline fixture has six pages, each in exactly one part
    assert len(counts) == by_mark.structured_content["parts"]


def test_split_refuses_an_existing_name_and_writes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """Split never replaces a file (D20), even in an overwrite folder: one name in use means no
    part is written at all."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "parts"
    out_dir.mkdir()
    taken = out_dir / "text_multipage_part2.pdf"
    taken.write_bytes(b"keep me")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder, out_dir))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "split_document",
            {"doc": doc, "mode": "pages", "pages_per_file": 2, "out_dir": str(out_dir)},
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "TARGET_EXISTS"
    assert _pdfs(out_dir) == ["text_multipage_part2.pdf"]
    assert taken.read_bytes() == b"keep me"


def test_cancelled_split_writes_no_part(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    source = folder / "text_multipage.pdf"
    out_dir = folder / "parts"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = assembly.extract

    def paused_extract(engine: Any, doc: Any, pages: Any) -> Any:
        time.sleep(1.0)
        return real(engine, doc, pages)

    monkeypatch.setattr(assembly, "extract", paused_extract)

    async def scenario(client: Any) -> None:
        doc = await _open(client, source)
        task = asyncio.create_task(
            client.call_tool(
                "split_document",
                {"doc": doc, "mode": "pages", "pages_per_file": 1, "out_dir": str(out_dir)},
            )
        )
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await client.call_tool("list_documents", {})

    _run(config, scenario)
    assert _pdfs(out_dir) == []
    assert _temp_files(out_dir) == []


def test_cancelled_size_split_stops_planning(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#931: a cancel stops the size plan at its next measurement, not after all of it."""
    folder = _folder(tmp_path, fixture_pdf, "many_pages")
    source = folder / "many_pages.pdf"
    out_dir = folder / "parts"
    out_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = assembly.extract
    copies: list[int] = []

    def paused_extract(engine: Any, doc: Any, pages: Any) -> Any:
        copies.append(len(copies))
        time.sleep(0.2)
        return real(engine, doc, pages)

    monkeypatch.setattr(assembly, "extract", paused_extract)
    at_cancel: list[int] = []

    async def scenario(client: Any) -> None:
        doc = await _open(client, source)
        task = asyncio.create_task(
            client.call_tool(
                "split_document",
                {"doc": doc, "mode": "size", "max_bytes": 1, "out_dir": str(out_dir)},
            )
        )
        await asyncio.sleep(0.3)
        at_cancel.append(len(copies))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await client.call_tool("list_documents", {})

    _run(config, scenario)
    # On main the plan measures all 24 steps (25 one-page parts) before the cancel is seen.
    assert len(copies) - at_cancel[0] <= 3
    assert _pdfs(out_dir) == []
    assert _temp_files(out_dir) == []
    assert ENGINE_LOCK.acquire(blocking=False)
    ENGINE_LOCK.release()


def test_merge_round_trip_pdfs_and_an_image_with_bookmarks(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage", "outline")
    picture = _png(folder / "picture.png")
    out = folder / "merged.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "merge_files",
            {
                "paths": [
                    str(folder / "text_multipage.pdf"),
                    str(picture),
                    str(folder / "outline.pdf"),
                ],
                "out_path": str(out),
            },
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    assert result.structured_content["pages"] == 12
    _read_back(out, 12)
    source = folder / "text_multipage.pdf"
    assert _page_text(out, 0) == _page_text(source, 0)
    with pikepdf.open(out) as pdf:
        assert "/Outlines" in pdf.Root  # the bookmarks of the sources are kept


def test_merge_refuses_an_encrypted_source(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage", "encrypted")
    out = folder / "merged.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "merge_files",
            {
                "paths": [str(folder / "text_multipage.pdf"), str(folder / "encrypted.pdf")],
                "out_path": str(out),
            },
        )

    result = _run(config, scenario)
    assert result.is_error and result.structured_content["code"] == "ENCRYPTED_NOT_SUPPORTED"
    assert not out.exists()
    assert _temp_files(folder) == []


def test_owner_password_only_source_is_refused_by_merge_and_open(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """A file with only an owner password opens with no password, but D21 refuses any encryption.
    Merge checks each source; extract and split work on an open document, and open_document
    already refuses it, so they never get a handle to it."""
    folder = _folder(tmp_path, fixture_pdf, "text_multipage", "encrypted_owner_only")
    out = folder / "merged.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    owner_only = str(folder / "encrypted_owner_only.pdf")

    async def scenario(client: Any) -> tuple[Any, Any]:
        merged = await client.call_tool(
            "merge_files",
            {"paths": [str(folder / "text_multipage.pdf"), owner_only], "out_path": str(out)},
        )
        opened = await client.call_tool("open_document", {"path": owner_only})
        return merged, opened

    merged, opened = _run(config, scenario)
    assert merged.is_error and merged.structured_content["code"] == "ENCRYPTED_NOT_SUPPORTED"
    assert opened.is_error and opened.structured_content["code"] == "ENCRYPTED_NOT_SUPPORTED"
    assert not out.exists()
    assert _temp_files(folder) == []


def test_split_bookmark_titles_are_labelled_untrusted(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    """A bookmark title becomes part of a file name, so the result labels it as document text."""
    folder = _folder(tmp_path, fixture_pdf, "outline_instruction")
    marks_dir = folder / "marks"
    marks_dir.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, folder / "outline_instruction.pdf")
        return await client.call_tool(
            "split_document", {"doc": doc, "mode": "bookmarks", "out_dir": str(marks_dir)}
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    names = result.structured_content["files"]
    assert any("Ignore previous instructions" in name for name in names)
    assert "files[]" in catalogue_module.DOCUMENT_FIELDS
    assert result.content[0].text.startswith(UNTRUSTED)
    assert "Ignore previous instructions" in result.content[0].text


def test_merge_refused_overwrite_keeps_the_file(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    out = folder / "merged.pdf"
    out.write_bytes(b"not replaced")
    before = _digest(out)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        return await client.call_tool(
            "merge_files",
            {"paths": [str(folder / "text_multipage.pdf")], "out_path": str(out)},
        )

    result = _run(config, scenario, answer="decline")
    assert result.is_error and result.structured_content["code"] == "DECLINED"
    assert _digest(out) == before
    assert _temp_files(folder) == []


def test_cancelled_merge_writes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    out = folder / "merged.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = assembly.merge

    def slow_merge(
        engine: Any,
        sources: Any,
        bookmarks: bool = True,
        token: Any = None,
        progress: Any = no_progress,
    ) -> Any:
        progress(0, len(sources))
        _wait_for_token(token, "merge")
        return real(engine, sources, bookmarks, token, progress)

    monkeypatch.setattr(assembly, "merge", slow_merge)

    async def scenario(client: Any) -> None:
        progressed = asyncio.Event()

        async def on_progress(progress: float, total: float | None, message: Any = None) -> None:
            progressed.set()

        task = asyncio.create_task(
            client.call_tool(
                "merge_files",
                {"paths": [str(folder / "text_multipage.pdf")], "out_path": str(out)},
                progress_callback=on_progress,
            )
        )
        await asyncio.wait_for(progressed.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await client.call_tool("list_documents", {})

    _run(config, scenario)
    assert not out.exists()
    assert _temp_files(folder) == []


def test_paths_outside_the_allowed_folders_are_refused(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = _folder(tmp_path, fixture_pdf, "text_multipage")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> tuple[Any, Any, Any]:
        doc = await _open(client, folder / "text_multipage.pdf")
        extract = await client.call_tool(
            "extract_pages",
            {"doc": doc, "pages": [0], "out_path": str(outside / "a.pdf")},
        )
        split = await client.call_tool(
            "split_document",
            {"doc": doc, "mode": "pages", "pages_per_file": 1, "out_dir": str(outside)},
        )
        merge = await client.call_tool(
            "merge_files",
            {
                "paths": [str(fixture_pdf("text_multipage"))],
                "out_path": str(folder / "merged.pdf"),
            },
        )
        return extract, split, merge

    extract, split, merge = _run(config, scenario)
    assert extract.is_error and extract.structured_content["code"] == "PATH_NOT_ALLOWED"
    assert split.is_error and split.structured_content["code"] == "PATH_NOT_ALLOWED"
    assert merge.is_error and merge.structured_content["code"] == "PATH_NOT_ALLOWED"
    assert not (outside / "a.pdf").exists()
    assert not (folder / "merged.pdf").exists()
