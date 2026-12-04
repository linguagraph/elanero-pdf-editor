"""Long tools (design m1.md 2.13, M1.8a): progress, cancellation, OCR and optimize to a file.

The round trips (AGENTS.md) read the written file back with pikepdf and pypdfium2, not only with
the engine that wrote it. The cancel tests replace the engine step with one that waits for the
token, so the cancel arrives while the work is still running.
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

from pdfeditor.core.jobs import CancelToken, no_progress
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.jobs import ThrottledSink
from pdfeditor.services import ocr, optimize
from pdfeditor.services.ocr import installed_languages
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

TOOLS = catalogue_module.TOOLS
WAITED: dict[str, bool] = {}  # set by the stand-in steps: did the cancel reach the work?


def _run(config: ServerConfig, scenario: Callable[[Any], Any]) -> Any:
    async def main() -> Any:
        async with mcp_client(TOOLS, mode="2026-07-28", elicitation=True, config=config) as c:
            return await scenario(c)

    return asyncio.run(main())


def _folder(tmp_path: Path, fixture_pdf: Callable[[str], Path], name: str) -> tuple[Path, Path]:
    folder = tmp_path / "allowed"
    folder.mkdir()
    source = folder / f"{name}.pdf"
    shutil.copyfile(fixture_pdf(name), source)
    return folder, source


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _temp_files(folder: Path) -> list[Path]:
    return sorted(folder.glob(".*.tmp"))


def _wait_for_token(token: CancelToken, label: str) -> None:
    """Stand-in for a long step: runs until the client cancels, then stops like the real step."""
    deadline = time.monotonic() + 10
    while not token.cancelled and time.monotonic() < deadline:
        time.sleep(0.01)
    WAITED[label] = token.cancelled
    token.check()  # raises Cancelled, as the real step does
    raise AssertionError("the cancel did not reach the work")


async def _open(client: Any, path: Path) -> str:
    result = await client.call_tool("open_document", {"path": str(path)})
    return str(result.structured_content["doc"])


def test_throttle_forwards_first_and_final_and_spaces_the_rest() -> None:
    clock = [0.0]
    sent: list[tuple[float, float | None]] = []
    sink = ThrottledSink(lambda d, t: sent.append((d, t)), clock=lambda: clock[0], interval=0.25)
    sink.progress(0, 4)  # first report: always sent
    clock[0] = 0.1
    sink.progress(1, 4)  # within 250 ms of the last one: dropped
    clock[0] = 0.3
    sink.progress(2, 4)  # 300 ms later: sent
    clock[0] = 0.35
    sink.progress(3, 4)  # too soon again: dropped
    clock[0] = 0.36
    sink.progress(4, 4)  # the final report: always sent
    assert sent == [(0, 4), (2, 4), (4, 4)]


def test_optimize_reports_progress_and_returns_the_result(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "images")
    out = folder / "small.pdf"
    before = _digest(source)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> tuple[Any, list[tuple[float, float | None]]]:
        doc = await _open(client, source)
        seen: list[tuple[float, float | None]] = []

        async def on_progress(progress: float, total: float | None, message: Any = None) -> None:
            seen.append((progress, total))

        result = await client.call_tool(
            "optimize_to_file",
            {"doc": doc, "preset": "screen", "out_path": str(out)},
            progress_callback=on_progress,
        )
        return result, seen

    result, seen = _run(config, scenario)
    assert not result.is_error, result.content
    assert result.structured_content["signatures_kept"] is True
    assert seen, "a progressToken was sent, so progress must arrive"
    assert seen[-1][0] == seen[-1][1], "the final progress report is the total"
    assert _digest(source) == before, "the open document's file is not touched"
    assert _temp_files(folder) == []


def test_optimize_round_trip_reads_back_with_pikepdf_and_pypdfium2(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "images")
    out = folder / "small.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "optimize_to_file", {"doc": doc, "preset": "ebook", "out_path": str(out)}
        )

    result = _run(config, scenario)
    assert not result.is_error, result.content
    assert result.structured_content["file_name"] == "small.pdf"
    with pikepdf.open(out) as pdf:
        pages = len(pdf.pages)
    with pikepdf.open(source) as original:
        assert pages == len(original.pages)
    with pdfium.PdfDocument(str(out)) as rendered:
        bitmap = rendered[0].render(scale=0.5).to_pil()
        assert bitmap.width > 0 and bitmap.height > 0


def test_optimize_asks_before_replacing_and_declined_keeps_the_file(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "report")
    out = folder / "copy.pdf"
    out.write_bytes(b"not replaced")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool(
            "optimize_to_file", {"doc": doc, "preset": "lossless", "out_path": str(out)}
        )

    result = _run(config, scenario)
    assert result.is_error
    assert result.structured_content["code"] == "DECLINED"
    assert out.read_bytes() == b"not replaced"
    assert _temp_files(folder) == []


def test_cancelled_optimize_writes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "images")
    out = folder / "small.pdf"
    before = _digest(source)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = optimize.reduce_size

    def slow_reduce(
        doc: Any, options: Any, before: Any = None, token: Any = None, progress: Any = no_progress
    ) -> Any:
        progress(0, 3)
        _wait_for_token(token, "optimize")
        return real(doc, options, before, token, progress)

    monkeypatch.setattr(optimize, "reduce_size", slow_reduce)

    async def scenario(client: Any) -> dict[str, Any]:
        doc = await _open(client, source)
        progressed = asyncio.Event()

        async def on_progress(progress: float, total: float | None, message: Any = None) -> None:
            progressed.set()

        task = asyncio.create_task(
            client.call_tool(
                "optimize_to_file",
                {"doc": doc, "preset": "screen", "out_path": str(out)},
                progress_callback=on_progress,
            )
        )
        await asyncio.wait_for(progressed.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The next call queues behind the cancelled work, so it answers only once that has ended.
        listing = await client.call_tool("list_documents", {})
        return dict(listing.structured_content or {})

    _run(config, scenario)
    assert WAITED.get("optimize") is True, "the cancel must reach the running step"
    assert not out.exists()
    assert _temp_files(folder) == []
    assert _digest(source) == before


def test_cancelled_ocr_leaves_the_document_unchanged(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "scanned")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = ocr.recognize

    def slow_recognize(
        doc: Any,
        pages: Any,
        options: Any,
        token: Any = None,
        progress: Any = no_progress,
        lock: Any = None,
        status: Any = None,
    ) -> Any:
        progress(0, len(pages))
        _wait_for_token(token, "ocr")
        return real(doc, pages, options, token, progress, lock, status)

    monkeypatch.setattr(ocr, "recognize", slow_recognize)

    async def scenario(client: Any) -> dict[str, Any]:
        doc = await _open(client, source)
        progressed = asyncio.Event()

        async def on_progress(progress: float, total: float | None, message: Any = None) -> None:
            progressed.set()

        task = asyncio.create_task(
            client.call_tool(
                "ocr_document",
                {"doc": doc, "languages": ["eng"]},
                progress_callback=on_progress,
            )
        )
        await asyncio.wait_for(progressed.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        listing = await client.call_tool("list_documents", {})
        return dict(listing.structured_content or {})

    _run(config, scenario)
    assert WAITED.get("ocr") is True
    assert _digest(source) == _digest(fixture_pdf("scanned"))


@pytest.mark.slow
@pytest.mark.skipif("eng" not in installed_languages(), reason="English OCR data not installed")
def test_ocr_document_adds_a_text_layer_and_reads_back(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "scanned")
    copy = folder / "searchable.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        recognized = await client.call_tool("ocr_document", {"doc": doc, "languages": ["eng"]})
        assert not recognized.is_error, recognized.content
        saved = await client.call_tool("save_as", {"doc": doc, "path": str(copy)})
        assert not saved.is_error, saved.content
        return recognized

    recognized = _run(config, scenario)
    assert recognized.structured_content["executed"] is True
    assert recognized.structured_content["pages_recognized"] == 1
    with pikepdf.open(copy) as pdf:
        assert len(pdf.pages) == 1
    with pdfium.PdfDocument(str(copy)) as pdf:
        text = str(pdf[0].get_textpage().get_text_range()).lower()
    assert "scanned" in text


def test_ocr_refuses_a_language_that_is_not_installed(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "scanned")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool("ocr_document", {"doc": doc, "languages": ["xyz"]})

    result = _run(config, scenario)
    assert result.is_error
    assert result.structured_content["code"] == "INVALID_ARGS"
    assert _digest(source) == _digest(fixture_pdf("scanned"))
