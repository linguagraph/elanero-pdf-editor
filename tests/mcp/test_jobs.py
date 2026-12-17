"""Long tools (design m1.md 2.13, M1.8a): progress, cancellation, OCR and optimize to a file.

The round trips (AGENTS.md) read the written file back with pikepdf and pypdfium2, not only with
the engine that wrote it. The cancel tests replace the engine step with one that waits for the
token, so the cancel arrives while the work is still running.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import threading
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
from pdfeditor.mcp.catalogue import Annotations, ToolDef
from pdfeditor.mcp.core import CallContext, ClientInfo, McpCore, ProgressSink, ToolOutcome
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.jobs import ThrottledSink
from pdfeditor.services import ocr, optimize
from pdfeditor.services.ocr import installed_languages
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

TOOLS = catalogue_module.TOOLS
WAITED: dict[str, bool] = {}  # set by the stand-in steps: did the cancel reach the work?
GATE = threading.Event()  # releases the long call in the queued-cancel test
RAN: list[str] = []  # the handlers the queued-cancel test ran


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


def _hold_until_cancelled(token: CancelToken | None, label: str) -> None:
    """Holds a real step at its report until the client cancels, so the real code that follows
    runs with the cancel already set. The step's own token check then stops it."""
    if token is None:
        return
    deadline = time.monotonic() + 10
    while not token.cancelled and time.monotonic() < deadline:
        time.sleep(0.01)
    WAITED[label] = token.cancelled


async def _page_text(client: Any, doc: str) -> Any:
    return (await client.call_tool("get_text", {"doc": doc, "pages": [0]})).structured_content


async def _dirty(client: Any) -> bool:
    listing = await client.call_tool("list_documents", {})
    return bool(listing.structured_content["documents"][0]["dirty"])


def _hold_worker(ctx: CallContext) -> ToolOutcome:
    """A long call that keeps the single engine worker busy until the test releases it."""
    GATE.wait(10)
    return ToolOutcome({}, text="held")


def _mutate(ctx: CallContext) -> ToolOutcome:
    """Stands in for a destructive action: the only thing it does is record that it ran."""
    RAN.append(ctx.tool.name)
    return ToolOutcome({}, text="mutated")


def test_a_call_cancelled_before_dispatch_never_runs(tmp_path: Path) -> None:
    """A call queued behind a long one, and cancelled before its turn, does not run its handler
    (design m1.md 2.13). The worker runs one call at a time, so the queued call waits there."""
    GATE.clear()
    RAN.clear()
    tools = [
        ToolDef(
            name="hold_worker",
            title="Hold",
            description="Holds the worker.",
            annotations=Annotations(read_only=True),
            handler="tests.mcp.test_jobs:_hold_worker",
        ),
        ToolDef(
            name="mutate",
            title="Mutate",
            description="Records a call.",
            annotations=Annotations(read_only=False, destructive=True),
            handler="tests.mcp.test_jobs:_mutate",
        ),
    ]
    config = ServerConfig(allowed_dirs=(tmp_path,), overwrite_dirs=(tmp_path,))
    core = McpCore(config, tools=tools)
    client, sink = ClientInfo(), ProgressSink()
    try:
        held = core.submit("hold_worker", None, client, sink, CancelToken(), None)
        cancelled = CancelToken()
        queued = core.submit("mutate", None, client, sink, cancelled, None)
        cancelled.cancel()  # the client cancels while the call still waits for the worker
        GATE.set()
        held.result(10)
        with pytest.raises(ToolError) as raised:
            queued.result(10)
        assert raised.value.code == "CANCELLED"
    finally:
        GATE.set()
        core.close()
    assert RAN == [], "a cancelled call must not reach its handler"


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

    # The stand-in never calls Tesseract, so the language data is not needed; the patch lets the
    # handler's language check pass on machines without eng.traineddata (see #1028).
    monkeypatch.setattr(ocr, "installed_languages", lambda: {"eng": tmp_path})
    monkeypatch.setattr(ocr, "recognize", slow_recognize)
    text_before, text_after = _run(config, _cancel_ocr_scenario(source, "ocr"))
    assert WAITED.get("ocr") is True
    assert text_after == text_before, "the page text is what it was before the cancelled OCR"
    assert _digest(source) == _digest(fixture_pdf("scanned"))


def _cancel_ocr_scenario(
    source: Path, label: str, started: threading.Event | None = None
) -> Callable[[Any], Any]:
    """Opens the scanned page, starts OCR, cancels it once the work has begun, then reads the
    document state the client can see: the page text and the dirty flag (no change was applied).
    The work has begun when its first progress report arrives, or when ``started`` is set."""

    async def scenario(client: Any) -> tuple[Any, Any]:
        doc = await _open(client, source)
        text_before = await _page_text(client, doc)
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
        if started is None:
            await asyncio.wait_for(progressed.wait(), 10)
        else:
            await asyncio.wait_for(asyncio.to_thread(started.wait, 10), 11)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # The next call queues behind the cancelled work, so it answers only once that has ended.
        text_after = await _page_text(client, doc)
        assert await _dirty(client) is False, "a cancelled OCR must not add an undoable change"
        return text_before, text_after

    return scenario


@pytest.mark.slow
@pytest.mark.skipif("eng" not in installed_languages(), reason="English OCR data not installed")
def test_cancel_during_the_real_ocr_leaves_the_document_unchanged(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real recognize runs (Tesseract on the page). The client cancels at its first status
    report, so the cancel is set while the real page is about to be recognized."""
    folder, source = _folder(tmp_path, fixture_pdf, "scanned")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = ocr.recognize
    started = threading.Event()

    def held_recognize(
        doc: Any,
        pages: Any,
        options: Any,
        token: Any = None,
        progress: Any = no_progress,
        lock: Any = None,
        status: Any = None,
    ) -> Any:
        def report(message: str) -> None:
            if status is not None:
                status(message)
            started.set()  # the real loop is running its page: the client may cancel now
            _hold_until_cancelled(token, "real_ocr")

        return real(doc, pages, options, token, progress, lock, report)

    monkeypatch.setattr(ocr, "recognize", held_recognize)
    text_before, text_after = _run(config, _cancel_ocr_scenario(source, "real_ocr", started))
    assert WAITED.get("real_ocr") is True, "the cancel must be set while the real OCR runs"
    assert text_after == text_before, "the recognized text must not reach the document"
    assert _digest(source) == _digest(fixture_pdf("scanned"))


def test_cancel_during_the_real_reduce_size_writes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real reduce_size runs. The client cancels at its first report, and the step's own
    token check stops it before the write: no output file, no temp file, document not dirty."""
    folder, source = _folder(tmp_path, fixture_pdf, "images")
    out = folder / "small.pdf"
    before = _digest(source)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    real = optimize.reduce_size

    def held_reduce(
        doc: Any, options: Any, size: Any = None, token: Any = None, progress: Any = no_progress
    ) -> Any:
        def report(done: int, total: int) -> None:
            progress(done, total)
            _hold_until_cancelled(token, "real_reduce")

        return real(doc, options, size, token, report)

    monkeypatch.setattr(optimize, "reduce_size", held_reduce)

    async def scenario(client: Any) -> bool:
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
        return await _dirty(client)

    dirty = _run(config, scenario)
    assert WAITED.get("real_reduce") is True, "the cancel must be set while the real step runs"
    assert dirty is False
    assert not out.exists()
    assert _temp_files(folder) == []
    assert _digest(source) == before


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
