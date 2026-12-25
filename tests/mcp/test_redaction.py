"""Redaction safety (design m1.md 2.11, M1.7): the leak report of ``redaction_apply``, the refusal
of a save while a leak is unresolved, and the refusal of an apply on a signed document.

The leak test is the one AGENTS.md requires: a known string is marked, applied, re-read through the
engine, saved as a copy, reopened, and read back by pikepdf and pypdfium2 as well.
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest

from pdfeditor.engine import base as engine_base
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.tools import action_tools
from pdfeditor.services.redaction import VerificationReport
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

TOOLS = (*catalogue_module.TOOLS, *action_tools())
SECRET = "jane.example@example.com"
# The email line of the ``sensitive`` fixture (the same box the preexisting-marks fixture uses).
EMAIL_RECT = {"x0": 70.0, "y0": 116.0, "x1": 330.0, "y1": 132.0}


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


async def _open(client: Any, path: Path) -> str:
    result = await client.call_tool("open_document", {"path": str(path)})
    return str(result.structured_content["doc"])


async def _mark_email(client: Any, doc: str) -> None:
    area = {"page": 0, "rect": EMAIL_RECT}
    marked = await client.call_tool("redaction_mark", {"doc": doc, "areas": [area]})
    assert not marked.is_error


def _page_text(path: Path) -> str:
    """The text of page 1 as pypdfium2 reads it, a second library besides the engine."""
    with pdfium.PdfDocument(str(path)) as pdf:
        return str(pdf[0].get_textpage().get_text_range())


def _secret_forms() -> tuple[bytes, ...]:
    """The marked string as it can sit in a stream: plain, and as a PDF hex string. PyMuPDF writes
    page text as hex ``TJ`` strings, and the case of the hex digits depends on the writer."""
    raw = SECRET.encode()
    return (raw, raw.hex().encode(), raw.hex().upper().encode())


def _strings_in(operand: Any) -> list[bytes]:
    """The bytes of a string operand, or of the strings in a TJ-style array operand."""
    if isinstance(operand, pikepdf.String):
        return [bytes(operand)]
    if isinstance(operand, pikepdf.Array):
        return [part for item in operand for part in _strings_in(item)]
    return []


def _shown_text(pdf: pikepdf.Pdf) -> bytes:
    """The decoded string operands of every content stream (page contents, form XObjects and
    appearance streams alike), joined per stream: the text a reader shows, whatever the encoding
    of the bytes in the file. Image streams are skipped; a binary font program fails to parse as
    content and is skipped too."""
    shown: list[bytes] = []
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Stream) or obj.get("/Subtype") == "/Image":
            continue
        try:
            with warnings.catch_warnings():
                # Binary streams (a font program, say) parse with a warning: they are not content.
                warnings.simplefilter("ignore", UserWarning)
                instructions = pikepdf.parse_content_stream(obj)
        except pikepdf.PdfError:
            continue
        parts: list[bytes] = []
        for instruction in instructions:
            for operand in instruction.operands:
                parts.extend(_strings_in(operand))
        shown.append(b"".join(parts))
    return b"\n".join(shown)


def _area_colours(path: Path, rect: dict[str, float], scale: float = 2.0) -> set[tuple[int, ...]]:
    """The distinct pixel colours of page 1 rendered by pypdfium2 inside ``rect`` (visible points,
    origin top-left), inset by 2 points so the mark's own edge is left out."""
    with pdfium.PdfDocument(str(path)) as pdf:
        image = pdf[0].render(scale=scale).to_pil().convert("RGB")
    left, top = int((rect["x0"] + 2) * scale), int((rect["y0"] + 2) * scale)
    right, bottom = int((rect["x1"] - 2) * scale), int((rect["y1"] - 2) * scale)
    return {image.getpixel((x, y)) for x in range(left, right) for y in range(top, bottom)}


def test_leak_test_removes_the_marked_string_and_reports_no_leak(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "sensitive")
    copy = folder / "redacted.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> dict[str, Any]:
        doc = await _open(client, source)
        await _mark_email(client, doc)
        before = await client.call_tool("get_text", {"doc": doc, "pages": [0]})
        assert SECRET in str(before.structured_content["document_text"])  # not vacuous
        applied = await client.call_tool("redaction_apply", {"doc": doc})
        assert not applied.is_error
        # Re-extracted through the engine after the apply: the secret is gone.
        engine_text = await client.call_tool("get_text", {"doc": doc, "pages": [0]})
        saved = await client.call_tool("save_as", {"doc": doc, "path": str(copy)})
        assert not saved.is_error
        reopened = await client.call_tool("open_document", {"path": str(copy)})
        new_doc = reopened.structured_content["doc"]
        copy_text = await client.call_tool("get_text", {"doc": new_doc, "pages": [0]})
        return {
            "report": applied.structured_content["leak_report"],
            "before": str(before.structured_content["document_text"]),
            "engine": str(engine_text.structured_content["document_text"]),
            "copy": str(copy_text.structured_content["document_text"]),
            "saved": saved.structured_content,
        }

    result = _run(config, scenario)

    report = result["report"]
    assert report["ok"] is True and report["leaks"] == []
    assert SECRET in result["before"]
    assert SECRET not in result["engine"]
    assert SECRET not in result["copy"]
    assert result["saved"]["signatures_kept"] is False
    assert SECRET not in _page_text(copy)  # pypdfium2 reads the saved copy
    with pikepdf.open(copy) as pdf:  # pikepdf reads the saved copy's streams, plain and hex
        copy_bytes = b"".join(
            obj.read_bytes() for obj in pdf.objects if isinstance(obj, pikepdf.Stream)
        )
        assert not any(form in copy_bytes for form in _secret_forms())
        assert SECRET.encode() not in _shown_text(pdf)  # the decoded TJ text, not the bytes
    # The public line next to it survives the apply.
    assert "Public paragraph" in _page_text(copy)
    assert SECRET in _page_text(source)  # the source is untouched until saved
    # Non-vacuity: the source really holds the string in a form the checks above can see.
    with pikepdf.open(source) as pdf:
        source_bytes = b"".join(
            obj.read_bytes() for obj in pdf.objects if isinstance(obj, pikepdf.Stream)
        )
        assert any(form in source_bytes for form in _secret_forms())
        assert SECRET.encode() in _shown_text(pdf)
    # Flat colour: the area under the mark is one colour in the copy (no text pixels left), and
    # the source's area is not (the email is drawn there), so the render check is not vacuous.
    assert len(_area_colours(copy, EMAIL_RECT)) == 1
    assert len(_area_colours(source, EMAIL_RECT)) > 1


def test_a_leak_is_reported_keeps_the_change_and_blocks_saves_until_undone(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "sensitive")
    copy = folder / "leaky.pdf"
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    def leaky(*_args: Any, **_kwargs: Any) -> VerificationReport:
        # The engine cannot remove the text here, so the verification finds it still readable.
        return VerificationReport(
            areas=1, leaks=["page 1: text still readable under a mark: 'Jane'"]
        )

    monkeypatch.setattr("pdfeditor.actions.redaction.verify", leaky)

    async def scenario(client: Any) -> dict[str, Any]:
        doc = await _open(client, source)
        await _mark_email(client, doc)
        applied = await client.call_tool("redaction_apply", {"doc": doc})
        blocked = await client.call_tool("save_as", {"doc": doc, "path": str(copy)})
        undone = await client.call_tool("undo", {"doc": doc})
        saved = await client.call_tool("save_as", {"doc": doc, "path": str(copy)})
        return {
            "applied": applied.structured_content,
            "applied_error": applied.is_error,
            "blocked": blocked.structured_content,
            "blocked_error": blocked.is_error,
            "undone": undone.structured_content,
            "saved_error": saved.is_error,
        }

    result = _run(config, scenario)

    assert result["applied_error"] is True
    assert result["applied"]["code"] == "LEAK_DETECTED"
    assert result["applied"]["leak_report"]["ok"] is False
    assert result["applied"]["leak_report"]["leaks"] == [
        "page 1: text still readable under a mark: 'Jane'"
    ]
    assert result["blocked_error"] is True
    assert result["blocked"]["code"] == "LEAK_UNRESOLVED"
    assert result["undone"]["done"] is True
    assert result["saved_error"] is False  # undoing the leaky apply lifts the refusal
    assert copy.exists()


def test_a_signed_document_refuses_the_apply_before_anything_changes(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "annotations_signed")
    before = _digest(source)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> dict[str, Any]:
        doc = await _open(client, source)
        await _mark_email(client, doc)
        applied = await client.call_tool("redaction_apply", {"doc": doc})
        marks = await client.call_tool("list_redaction_marks", {"doc": doc})
        return {
            "error": applied.is_error,
            "structured": applied.structured_content,
            "marks": marks.structured_content,
        }

    result = _run(config, scenario)

    assert result["error"] is True
    assert result["structured"]["code"] == "SAVE_FAILED"
    assert result["structured"]["reason"] == "signature"
    # The mark is still pending: the apply changed nothing, so the mark was not burned in.
    assert result["marks"]["marks"], "the redaction mark should still be pending"
    assert _digest(source) == before


def test_an_apply_over_a_page_with_too_much_text_is_not_reported_as_clean(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mark on a page whose text is over the limit (issue #1026): its text was never read, so
    the apply is not ok and the answer must not say "No text is left under the marks"."""
    monkeypatch.setattr(engine_base, "MAX_PAGE_TEXT_CHARS", 500)
    folder, source = _folder(tmp_path, fixture_pdf, "text_three_pages")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        area = {"page": 1, "rect": {"x0": 70.0, "y0": 100.0, "x1": 330.0, "y1": 140.0}}
        await client.call_tool("redaction_mark", {"doc": doc, "areas": [area]})
        return await client.call_tool("redaction_apply", {"doc": doc})

    applied = _run(config, scenario)

    assert applied.is_error
    assert applied.structured_content["code"] == "FILE_TOO_LARGE"
    assert applied.structured_content["reason"] == "page_text_too_large"
    report = applied.structured_content["leak_report"]
    assert report["ok"] is False and report["text_unchecked"] == [2]
    assert "No text is left" not in str(applied.content)
