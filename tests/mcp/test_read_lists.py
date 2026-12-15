"""The read tools, part 2: list_annotations, list_redaction_marks, list_page_objects,
list_attachments, list_form_fields and signature_status, through the SDK client (design m1.md 2.9,
section 4). None of them changes the document; signature_status never signs or touches a key."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp import ServerConfig, list_tools, read_tools
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.read_tools import UNTRUSTED
from pdfeditor.model.annotations import AnnotationModel, AnnotationType
from pdfeditor.model.geometry import Rect
from tests.mcp.harness import mcp_client
from tests.mcp.test_untrusted import _is_document, _leaves

pytestmark = pytest.mark.desktop_only

LIST_TOOLS = (
    "list_annotations",
    "list_redaction_marks",
    "list_page_objects",
    "list_attachments",
    "list_form_fields",
)


def _open_folder(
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


def _notes(
    folder: Path, fixture_pdf: Callable[[str], Path], contents: list[str], name: str
) -> Path:
    """A copy of many_pages with one sticky note on page 1 per entry of ``contents``, written
    through the engine (the tests never import PyMuPDF)."""
    source = folder.parent / "source.pdf"
    shutil.copyfile(fixture_pdf("many_pages"), source)
    engine = get_engine(DEFAULT_ENGINE)
    document = engine.open(source, None)
    page = document.page(0)
    for text in contents:
        page.add_annotation(
            AnnotationModel(
                type=AnnotationType.TEXT,
                page_index=0,
                rect=Rect(72, 72, 90, 90),
                contents=text,
            )
        )
    target = folder / name
    document.save(target)
    document.close()
    return target


def _many_annotations(folder: Path, fixture_pdf: Callable[[str], Path], count: int) -> Path:
    """``count`` sticky notes on page 1 whose text is their number, so pages can be checked."""
    return _notes(
        folder, fixture_pdf, [f"note {number}" for number in range(count)], "many_annotations.pdf"
    )


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_list_annotations_returns_each_comment_with_its_page_and_text(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "annotations")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.call_tool("list_annotations", {"doc": doc})

    result = _run(config, scenario)
    rows = result.structured_content["annotations"]

    types = {row["type"] for row in rows}
    assert {"Text", "FreeText", "Square", "Ink", "Line", "Highlight"} <= types
    note = next(row for row in rows if row["type"] == "Text")
    assert note["page"] == 0 and note["contents"] == "A sticky note"
    assert note["author"] == "Reviewer"
    assert set(note["rect"]) == {"x0", "y0", "x1", "y1"}
    assert "nextCursor" not in result.structured_content
    assert result.content[0].text.startswith(UNTRUSTED)


def test_list_redaction_marks_reports_both_preexisting_marks(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "redact_marks_preexisting")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.call_tool("list_redaction_marks", {"doc": doc})

    marks = _run(config, scenario).structured_content["marks"]

    assert len(marks) == 2
    for mark in marks:
        assert mark["page"] == 0
        assert mark["rects"] and set(mark["rects"][0]) == {"x0", "y0", "x1", "y1"}
        assert mark["overlay_text"] == ""


def test_list_page_objects_lists_the_text_with_its_key_and_checks_the_page(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "annotations")

    async def scenario(client: Any) -> tuple[dict, dict]:
        doc = await _open(client, path)
        listed = await client.call_tool("list_page_objects", {"doc": doc, "page": 0})
        outside = await client.call_tool("list_page_objects", {"doc": doc, "page": 99})
        return listed.structured_content or {}, outside.structured_content or {}

    listed, outside = _run(config, scenario)

    texts = [o for o in listed["objects"] if o["type"] == "text"]
    assert any("Highlight this sentence please." in o["text"] for o in texts)
    assert all(o["key"] and set(o["bbox"]) == {"x0", "y0", "x1", "y1"} for o in listed["objects"])
    assert outside == {"code": "INVALID_ARGS", "reason": "page", "retryable": False}


def test_list_attachments_names_each_embedded_file(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "attachments")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.call_tool("list_attachments", {"doc": doc})

    result = _run(config, scenario)
    files = {a["name"]: a for a in result.structured_content["attachments"]}

    assert set(files) == {"notes", "brief"}
    assert files["notes"]["file_name"] == "notes.txt"
    assert files["brief"]["file_name"] == "brief.pdf"
    assert files["notes"]["size"] == len(b"attached notes\n")
    assert result.content[0].text.startswith(UNTRUSTED)


def test_list_form_fields_gives_name_type_value_and_page(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "annotations_form")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.call_tool("list_form_fields", {"doc": doc})

    result = _run(config, scenario)

    assert result.structured_content["fields"] == [
        {"name": "Name1", "type": "text", "page": 0, "value": "Ada", "read_only": False}
    ]
    assert result.content[0].text.startswith(UNTRUSTED)


def test_signature_status_reports_a_signed_file_and_changes_nothing(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "annotations_signed")
    before = _digest(path)

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        status = await client.call_tool("signature_status", {"doc": doc})
        listed = await client.call_tool("list_documents", {})
        return status, listed

    status, listed = _run(config, scenario)

    assert status.structured_content["signed"] is True
    assert status.structured_content["next_save_keeps_signatures"] is True
    assert "reason" not in status.structured_content
    assert listed.structured_content["documents"][0]["dirty"] is False
    assert _digest(path) == before  # nothing was signed, saved or rewritten
    assert not status.content[0].text.startswith(UNTRUSTED)


def test_signature_status_on_an_unsigned_file_keeps_nothing_to_keep(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "annotations")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, path)
        return await client.call_tool("signature_status", {"doc": doc})

    structured = _run(config, scenario).structured_content

    assert structured == {"signed": False, "next_save_keeps_signatures": False}


def test_a_cap_of_200_rows_per_call_and_the_cursor_resumes_exactly(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "many" / "allowed"
    folder.mkdir(parents=True)
    path = _many_annotations(folder, fixture_pdf, 260)
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> list[dict]:
        doc = await _open(client, path)
        pages: list[dict] = []
        args: dict[str, Any] = {"doc": doc}
        while True:
            result = await client.call_tool("list_annotations", args)
            pages.append(result.structured_content or {})
            if "nextCursor" not in (result.structured_content or {}):
                return pages
            args = {"doc": doc, "cursor": result.structured_content["nextCursor"]}

    pages = _run(config, scenario)

    assert [len(p["annotations"]) for p in pages] == [200, 60]
    contents = [a["contents"] for p in pages for a in p["annotations"]]
    assert contents == [f"note {n}" for n in range(260)]  # nothing lost or repeated


def test_a_cursor_from_another_list_tool_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "many" / "allowed"
    folder.mkdir(parents=True)
    path = _many_annotations(folder, fixture_pdf, 260)
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> dict:
        doc = await _open(client, path)
        first = await client.call_tool("list_annotations", {"doc": doc})
        token = first.structured_content["nextCursor"]
        foreign = await client.call_tool("list_attachments", {"doc": doc, "cursor": token})
        return foreign.structured_content or {}

    assert _run(config, scenario) == {
        "code": "INVALID_ARGS",
        "reason": "cursor",
        "retryable": False,
    }


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("list_annotations", {"pages": [-1]}),  # a schema failure: the minimum is 0
        ("list_annotations", {"pages": [99]}),  # a page out of range
        ("list_page_objects", {"page": -1}),
        ("list_page_objects", {"page": 99}),
        ("list_attachments", {"extra": True}),  # unknown argument
        ("signature_status", {"sign": True}),  # no such argument: it never signs
    ],
)
def test_invalid_arguments_are_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], tool: str, arguments: dict[str, Any]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "annotations")

    async def scenario(client: Any) -> dict:
        doc = await _open(client, path)
        result = await client.call_tool(tool, {"doc": doc, **arguments})
        return result.structured_content or {}

    structured = _run(config, scenario)

    assert structured["code"] == "INVALID_ARGS"


def test_list_tools_keep_document_strings_in_document_fields(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "sensitive")

    async def scenario(client: Any) -> list[tuple[str, Any]]:
        doc = await _open(client, path)
        results = []
        for name in (*LIST_TOOLS, "signature_status"):
            args: dict[str, Any] = {"doc": doc}
            if name == "list_page_objects":
                args["page"] = 0
            results.append((name, await client.call_tool(name, args)))
        return results

    for name, result in _run(config, scenario):
        structured = result.structured_content or {}
        for field_path, text in _leaves(structured):
            if not _is_document(field_path):
                assert "Jane" not in text, f"{name} put document text in {field_path}"


def test_a_list_cursor_replayed_with_other_arguments_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "many" / "allowed"
    folder.mkdir(parents=True)
    path = _many_annotations(folder, fixture_pdf, 260)
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> dict:
        doc = await _open(client, path)
        first = await client.call_tool("list_annotations", {"doc": doc})
        token = first.structured_content["nextCursor"]
        other = await client.call_tool(
            "list_annotations", {"doc": doc, "pages": [0], "cursor": token}
        )
        return other.structured_content or {}

    assert _run(config, scenario) == {
        "code": "INVALID_ARGS",
        "reason": "cursor",
        "retryable": False,
    }


def test_a_page_objects_cursor_is_bound_to_its_page(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A small list cap, so a page with several objects (report.pdf, page 0) carries a cursor.
    monkeypatch.setattr(list_tools, "LIST_LIMIT", 5)
    folder = tmp_path / "objects" / "allowed"
    folder.mkdir(parents=True)
    path = folder / "report.pdf"
    shutil.copyfile(fixture_pdf("report"), path)
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> tuple[dict, dict, dict]:
        doc = await _open(client, path)
        first = await client.call_tool("list_page_objects", {"doc": doc, "page": 0})
        token = (first.structured_content or {})["nextCursor"]
        other = await client.call_tool(
            "list_page_objects", {"doc": doc, "page": 1, "cursor": token}
        )
        same = await client.call_tool("list_page_objects", {"doc": doc, "page": 0, "cursor": token})
        return (
            first.structured_content or {},
            other.structured_content or {},
            same.structured_content or {},
        )

    first, other, same = _run(config, scenario)

    assert len(first["objects"]) == 5 and "nextCursor" in first
    assert other == {"code": "INVALID_ARGS", "reason": "cursor", "retryable": False}
    assert "code" not in same and len(same["objects"]) == 5  # the same page resumes


# The rows each list tool puts under its own key in the structured result.
ROW_KEYS = {
    "get_page_info": "pages",
    "get_outline": "outline",
    "list_annotations": "annotations",
    "list_redaction_marks": "marks",
    "list_page_objects": "objects",
    "list_form_fields": "fields",
    "list_attachments": "attachments",
    "search": "hits",
}


def _row_chars(row: dict) -> int:
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))


# A walk of any fixture here takes a handful of calls. A progress bug that never reaches the end
# fails at this count with a message, instead of hanging the run.
MAX_WALK_CALLS = 1_000


def _walk_calls(config: ServerConfig, target: Path, tool: str, extra: dict[str, Any]) -> list[dict]:
    """Every call of one list tool, following nextCursor, as their structured results in order."""

    async def scenario(client: Any) -> list[dict]:
        doc = await _open(client, target)
        calls: list[dict] = []
        args: dict[str, Any] = {"doc": doc, **extra}
        for _ in range(MAX_WALK_CALLS):
            result = await client.call_tool(tool, args)
            calls.append(result.structured_content or {})
            token = calls[-1].get("nextCursor")
            if token is None:
                return calls
            args = {"doc": doc, **extra, "cursor": token}
        raise AssertionError(f"{tool}: no end to the walk after {MAX_WALK_CALLS} calls")

    return _run(config, scenario)


def _rows(calls: list[dict], tool: str) -> list[dict]:
    return [row for call in calls for row in call[ROW_KEYS[tool]]]


def test_long_rows_stop_at_the_char_budget_and_the_cursor_resumes(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    # 300 notes of 2,000 characters each, and a 2,000-character page label on 300 pages: a call
    # carries about 20 long rows, never 200 (design m6-followups 3.3).
    config, target = _open_folder(tmp_path, fixture_pdf, "adversarial_wide_rows")
    budget = read_tools.RESULT_CHAR_BUDGET

    notes = _walk_calls(config, target, "list_annotations", {"pages": [0]})
    for call in notes:
        rows = call["annotations"]
        assert len(rows) == 1 or sum(_row_chars(r) for r in rows) <= budget
    assert len(notes[0]["annotations"]) < 200 and "nextCursor" in notes[0]
    contents = [a["contents"] for a in _rows(notes, "list_annotations")]
    assert [c[:4] for c in contents] == [f"{n:04d}" for n in range(300)]  # once each, in order

    pages = _walk_calls(config, target, "get_page_info", {})
    for call in pages:
        rows = call["pages"]
        assert len(rows) == 1 or sum(_row_chars(r) for r in rows) <= budget
    assert len(pages[0]["pages"]) < 200 and "nextCursor" in pages[0]
    listed = _rows(pages, "get_page_info")
    assert [p["number"] for p in listed] == list(range(1, 301))
    assert all(p["label"].startswith("L" * 1024) for p in listed)


@pytest.mark.parametrize(
    ("tool", "fixture", "extra"),
    [
        ("get_page_info", "many_pages", {}),
        ("get_outline", "outline", {}),
        ("list_annotations", "adversarial_many_annotations", {}),
        ("list_redaction_marks", "redact_marks_preexisting", {}),
        ("list_page_objects", "report", {"page": 0}),
        ("list_form_fields", "form_fields", {}),
    ],
)
def test_a_budget_of_one_row_still_walks_every_row_in_order(
    tmp_path: Path,
    fixture_pdf: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    fixture: str,
    extra: dict[str, Any],
) -> None:
    # With a budget below one row, each call takes its first row and nothing more: the walk
    # still ends, and it returns the same rows as the walk with the real budget.
    config, target = _open_folder(tmp_path, fixture_pdf, fixture)
    whole = _rows(_walk_calls(config, target, tool, extra), tool)
    assert len(whole) >= 2  # the fixture must have more than one row to walk

    monkeypatch.setattr(read_tools, "RESULT_CHAR_BUDGET", 1)
    calls = _walk_calls(config, target, tool, extra)

    assert all(len(call[ROW_KEYS[tool]]) == 1 for call in calls[:-1])
    assert _rows(calls, tool) == whole


def test_control_characters_are_counted_at_their_escaped_size(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A control character is written as \u00XX in JSON, six characters, so 1,024 of them cost
    # about 6,100 of the budget: a call holds fewer of them than the same length of letters.
    folder = tmp_path / "controls" / "allowed"
    folder.mkdir(parents=True)
    controls = _notes(folder, fixture_pdf, ["\x01" * 1024] * 12, "controls.pdf")
    letters = _notes(folder, fixture_pdf, ["a" * 1024] * 12, "letters.pdf")
    config = ServerConfig(allowed_dirs=(folder,))
    budget = read_tools.RESULT_CHAR_BUDGET

    control_calls = _walk_calls(config, controls, "list_annotations", {})
    letter_calls = _walk_calls(config, letters, "list_annotations", {})

    assert len(letter_calls) == 1  # 12 plain kilobytes fit one call
    assert 1 <= len(control_calls[0]["annotations"]) < len(letter_calls[0]["annotations"])
    for call in control_calls:
        rows = call["annotations"]
        assert len(rows) == 1 or sum(_row_chars(r) for r in rows) <= budget
    assert sum(_row_chars(r) for r in control_calls[0]["annotations"]) > 5 * 1024
    assert len(_rows(control_calls, "list_annotations")) == 12

    # A budget below one escaped note: each call still returns exactly one row, and the walk ends.
    monkeypatch.setattr(read_tools, "RESULT_CHAR_BUDGET", 6_000)
    one_each = _walk_calls(config, controls, "list_annotations", {})
    assert [len(call["annotations"]) for call in one_each] == [1] * 12


def test_list_attachments_walk_with_a_budget_of_one_row_matches_the_whole(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config, target = _open_folder(tmp_path, fixture_pdf, "attachments")
    whole = _rows(_walk_calls(config, target, "list_attachments", {}), "list_attachments")
    assert len(whole) == 2

    # The budget fits the larger of the two rows and not both, so the walk splits between them.
    monkeypatch.setattr(read_tools, "RESULT_CHAR_BUDGET", max(_row_chars(r) for r in whole))
    calls = _walk_calls(config, target, "list_attachments", {})

    assert [len(call["attachments"]) for call in calls] == [1, 1]
    assert _rows(calls, "list_attachments") == whole


def test_search_walk_with_a_small_budget_matches_the_whole_walk(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    # many_pages holds more than 200 "needle" hits, so the unbudgeted walk takes several calls.
    config, target = _open_folder(tmp_path, fixture_pdf, "many_pages")
    whole = _rows(_walk_calls(config, target, "search", {"query": "needle"}), "search")
    assert len(whole) > 200

    monkeypatch.setattr(read_tools, "RESULT_CHAR_BUDGET", 1_500)
    calls = _walk_calls(config, target, "search", {"query": "needle"})

    assert len(calls) > 2
    for call in calls:
        rows = call["hits"]
        assert len(rows) == 1 or sum(_row_chars(r) for r in rows) <= 1_500
    assert _rows(calls, "search") == whole


def test_500_short_notes_still_come_back_in_200_200_100_rows(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    # Ordinary rows are far below the budget, so only the row cap of 200 applies.
    config, target = _open_folder(tmp_path, fixture_pdf, "adversarial_many_annotations")
    calls = _walk_calls(config, target, "list_annotations", {})
    assert [len(call["annotations"]) for call in calls] == [200, 200, 100]
