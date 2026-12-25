"""The read tools, part 1, through the SDK client as a host sees them (design m1.md 2.9, sec. 4)."""

from __future__ import annotations

import asyncio
import base64
import io
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import types
from PIL import Image

from pdfeditor.core.jobs import CancelToken
from pdfeditor.engine import base as engine_base
from pdfeditor.mcp import ServerConfig, cursor, read_tools
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.read_tools import UNTRUSTED
from pdfeditor.model.geometry import Rect
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

# The 25 pages of many_pages in reverse: a list as long as the walk, so a cursor's page index is
# in range and only the argument check can refuse a replay with it.
REVERSED = list(range(24, -1, -1))
READ_TOOLS = ("get_page_info", "get_text", "search", "render_page", "get_metadata", "get_outline")


def _open_folder(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], name: str
) -> tuple[ServerConfig, Path]:
    folder = tmp_path / name / "allowed"
    folder.mkdir(parents=True)
    target = folder / f"{name}.pdf"
    shutil.copyfile(fixture_pdf(name), target)
    return ServerConfig(allowed_dirs=(folder,)), target


def _run(config: ServerConfig, scenario: Callable[[Any], Any]) -> Any:
    """Run ``scenario(client)`` against a server on ``config`` and return what it gives back."""

    async def main() -> Any:
        async with mcp_client(catalogue_module.TOOLS, config=config) as client:
            return await scenario(client)

    return asyncio.run(main())


async def _open(client: Any, path: Path) -> str:
    result = await client.call_tool("open_document", {"path": str(path)})
    return str(result.structured_content["doc"])


def test_page_info_lists_every_page_and_checks_bounds(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "text_multipage")

    async def scenario(client: Any) -> tuple[dict, dict, dict]:
        doc = await _open(client, path)
        everything = await client.call_tool("get_page_info", {"doc": doc})
        reordered = await client.call_tool("get_page_info", {"doc": doc, "pages": [4, 0]})
        outside = await client.call_tool("get_page_info", {"doc": doc, "pages": [7]})
        return (
            everything.structured_content or {},
            reordered.structured_content or {},
            outside.structured_content or {},
        )

    everything, reordered, outside = _run(config, scenario)

    assert [p["index"] for p in everything["pages"]] == [0, 1, 2, 3, 4]
    assert everything["pages"][0]["number"] == 1
    assert round(everything["pages"][0]["width"]) == 595  # A4 in points
    assert [p["index"] for p in reordered["pages"]] == [4, 0]
    assert outside == {"code": "INVALID_ARGS", "reason": "page", "retryable": False}


def test_get_text_caps_each_call_and_cursor_resumes_exactly(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")

    async def scenario(client: Any) -> tuple[list[dict], list[dict], Any]:
        doc = await _open(client, path)
        calls: list[dict] = []
        cursor: str | None = None
        while True:
            args: dict[str, Any] = {"doc": doc}
            if cursor is not None:
                args["cursor"] = cursor
            result = await client.call_tool("get_text", args)
            calls.append(result.structured_content or {})
            cursor = (result.structured_content or {}).get("nextCursor")
            if cursor is None:
                break
        single = []
        for index in range(25):
            page = await client.call_tool("get_text", {"doc": doc, "pages": [index]})
            single.append(page.structured_content["document_text"][0]["text"])
        return calls, single, result

    calls, single, last = _run(config, scenario)

    assert len(calls) > 1
    for call in calls:
        assert len(call["document_text"]) <= 20
        assert sum(len(b["text"]) for b in call["document_text"]) <= 50_000
    assert calls[0]["truncated"] is True
    assert calls[-1].get("truncated") is False and "nextCursor" not in calls[-1]
    # Joined in order, the chunks are the whole text of every page, nothing lost or repeated.
    rebuilt: dict[int, str] = {}
    for call in calls:
        for block in call["document_text"]:
            rebuilt[block["index"]] = rebuilt.get(block["index"], "") + block["text"]
    assert [rebuilt[i] for i in range(25)] == single
    # A page the 50,000 character cap cut in two shows up in two calls.
    seen = [b["index"] for call in calls for b in call["document_text"]]
    assert len(seen) > len(set(seen))
    assert last.content[0].text.startswith(UNTRUSTED)


def test_a_forged_or_foreign_cursor_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")

    async def scenario(client: Any) -> tuple[dict, dict, dict]:
        doc = await _open(client, path)
        first = await client.call_tool("get_text", {"doc": doc})
        token = first.structured_content["nextCursor"]
        flipped = token[:-3] + ("A" if token[-3] != "A" else "B") + token[-2:]
        forged = await client.call_tool("get_text", {"doc": doc, "cursor": flipped})
        foreign = await client.call_tool("search", {"doc": doc, "query": "x", "cursor": token})
        garbage = await client.call_tool("get_text", {"doc": doc, "cursor": "not a cursor!"})
        return (
            forged.structured_content or {},
            foreign.structured_content or {},
            garbage.structured_content or {},
        )

    for structured in _run(config, scenario):
        assert structured["code"] == "INVALID_ARGS"
        assert structured["reason"] == "cursor"


def test_a_cursor_from_before_an_edit_is_stale(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")
    core = McpCore(config, catalogue_module.TOOLS)
    try:
        doc = _call(core, "open_document", {"path": str(path)})["doc"]
        token = _call(core, "get_text", {"doc": doc})["nextCursor"]
        entry = core.handles.get(doc)
        entry.session.undo_stack.push(_Nothing(), entry.session.document)  # one edit
        with pytest.raises(ToolError) as caught:
            _call(core, "get_text", {"doc": doc, "cursor": token})
        assert caught.value.code == "STALE_CURSOR"
    finally:
        core.close()


class _Nothing:
    """A command that changes nothing: it only moves the undo version, as an edit would."""

    label = "Nothing"

    def do(self, doc: Any) -> None:  # pragma: no cover - the stack never calls it here
        pass

    def undo(self, doc: Any) -> None:  # pragma: no cover
        pass

    def redo(self, doc: Any) -> None:  # pragma: no cover
        pass

    def merge_with(self, other: Any) -> bool:
        return False

    def discard(self) -> None:
        pass

    def changes(self) -> list[Any]:
        return []


def _call(core: McpCore, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a tool through the pipeline without the SDK. Returns its structured result."""
    outcome = core.call_tool(name, arguments, ClientInfo(), NO_PROGRESS, CancelToken())
    return dict(outcome.structured)


def test_search_caps_hits_at_200_and_a_pattern_is_matched_literally(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")

    async def scenario(client: Any) -> tuple[list[dict], dict, dict, dict]:
        doc = await _open(client, path)
        hits: list[dict] = []
        first = await client.call_tool("search", {"doc": doc, "query": "needle"})
        cursor: str | None = None
        result = first
        while True:
            body = result.structured_content or {}
            hits.extend(body["hits"])
            assert len(body["hits"]) <= 200
            cursor = body.get("nextCursor")
            if cursor is None:
                break
            result = await client.call_tool(
                "search", {"doc": doc, "query": "needle", "cursor": cursor}
            )
        pattern = await client.call_tool("search", {"doc": doc, "query": "needle.*"})
        empty = await client.call_tool("search", {"doc": doc, "query": "   "})
        return (
            hits,
            first.structured_content or {},
            pattern.structured_content or {},
            (empty.structured_content or {}),
        )

    hits, first, pattern, empty = _run(config, scenario)

    assert len(first["hits"]) == 200 and "nextCursor" in first
    assert len(hits) == 25 * 60  # one per line, every page, no gap or repeat
    assert [h["index"] for h in hits] == sorted(h["index"] for h in hits)
    assert pattern["hits"] == []  # ".*" is not a pattern here
    assert empty == {"code": "INVALID_ARGS", "reason": None, "retryable": False}


def test_render_page_checks_dpi_bounds_and_the_pixel_cap(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "big_page")

    async def scenario(client: Any) -> dict[str, Any]:
        doc = await _open(client, path)
        too_fine = await client.call_tool("render_page", {"doc": doc, "page": 0, "dpi": 151})
        missing = await client.call_tool("render_page", {"doc": doc, "page": 3})
        capped = await client.call_tool("render_page", {"doc": doc, "page": 0, "dpi": 150})
        ok = await client.call_tool("render_page", {"doc": doc, "page": 0, "dpi": 96})
        return {
            "too_fine": too_fine.structured_content,
            "missing": missing.structured_content,
            "capped": capped.structured_content,
            "ok": ok,
        }

    result = _run(config, scenario)

    assert result["too_fine"]["code"] == "INVALID_ARGS"
    assert result["too_fine"]["reason"] == "/dpi"
    assert result["missing"] == {"code": "INVALID_ARGS", "reason": "page", "retryable": False}
    assert result["capped"]["code"] == "RENDER_TOO_LARGE"
    ok: types.CallToolResult = result["ok"]
    assert ok.is_error is False
    image = next(block for block in ok.content if isinstance(block, types.ImageContent))
    assert image.mime_type == "image/png"
    picture = Image.open(io.BytesIO(base64.b64decode(image.data)))
    assert picture.format == "PNG"
    assert picture.size == (ok.structured_content["width_px"], ok.structured_content["height_px"])
    assert abs(picture.size[0] - 1000 * 96 / 72) <= 1  # 1000 points at 96 dpi


def test_metadata_and_outline_are_labelled_as_document_content(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "sensitive")
    outline_config, outline_path = _open_folder(tmp_path, fixture_pdf, "outline")

    async def scenario(client: Any) -> types.CallToolResult:
        doc = await _open(client, path)
        return await client.call_tool("get_metadata", {"doc": doc})

    meta = _run(config, scenario)

    assert meta.structured_content["document_metadata"]["title"] == "Confidential report"
    assert meta.structured_content["pages"] == 1
    assert meta.content[0].text.startswith(UNTRUSTED)

    async def outline(client: Any) -> types.CallToolResult:
        doc = await _open(client, outline_path)
        return await client.call_tool("get_outline", {"doc": doc})

    result = _run(outline_config, outline)
    entries = result.structured_content["outline"]
    assert entries and entries[0]["index"] == 0 and entries[0]["level"] == 1
    assert result.content[0].text.startswith(UNTRUSTED)


@pytest.mark.parametrize("arguments", [{"doc": "doc_x", "page": -1}, {"doc": "nope"}])
def test_bad_arguments_are_refused_before_the_handler(arguments: dict[str, Any]) -> None:
    core = McpCore(ServerConfig(), catalogue_module.TOOLS)
    try:
        with pytest.raises(ToolError) as caught:
            _call(core, "render_page", arguments)
        assert caught.value.code == "INVALID_ARGS"
    finally:
        core.close()


def test_every_read_tool_is_read_only_in_the_catalogue_and_on_the_wire(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, _ = _open_folder(tmp_path, fixture_pdf, "text_multipage")

    async def scenario(client: Any) -> list[types.Tool]:
        return list((await client.list_tools()).tools)

    listed = {tool.name: tool for tool in _run(config, scenario)}

    for name in READ_TOOLS:
        assert listed[name].annotations.read_only_hint is True
        assert listed[name].annotations.open_world_hint is False
    by_name = {tool.name: tool for tool in catalogue_module.TOOLS}
    assert all(by_name[name].annotations.read_only for name in READ_TOOLS)


class _NoEngine:
    """A session that fails the test if the handler reads anything from it."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the handler touched session.{name} before the dpi check")


@pytest.mark.parametrize("dpi", [35, 151, 0, -1, 96.0, True, False, "96", None])
def test_render_page_refuses_a_bad_dpi_in_the_handler_before_any_engine_call(dpi: Any) -> None:
    # The handler is called directly, with arguments the schema never checked (design 908 2.2).
    entry = SimpleNamespace(session=_NoEngine(), handle="doc_x")
    core = SimpleNamespace(handles=SimpleNamespace(get=lambda _doc: entry))
    ctx: Any = SimpleNamespace(arguments={"doc": "doc_x", "page": 0, "dpi": dpi}, core=core)

    with pytest.raises(ToolError) as caught:
        read_tools.render_page(ctx)
    assert caught.value.code == "INVALID_ARGS"
    assert caught.value.reason == "/dpi"


def test_render_page_dpi_schema_bounds_are_the_handler_constants() -> None:
    tool = next(t for t in catalogue_module.TOOLS if t.name == "render_page")
    dpi = tool.input_schema["properties"]["dpi"]
    assert (dpi["minimum"], dpi["maximum"], dpi["default"]) == (
        read_tools.RENDER_DPI_MIN,
        read_tools.RENDER_DPI_MAX,
        read_tools.RENDER_DPI_DEFAULT,
    )


def test_a_cursor_from_another_handle_of_the_same_tool_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    # Two copies at two paths: two handles on the same content, both at undo version 0. The second
    # file is a copy, so the page-range check cannot refuse the cursor before the handle check does.
    folder = tmp_path / "two" / "allowed"
    folder.mkdir(parents=True)
    source = fixture_pdf("many_pages")
    first_path = folder / "a.pdf"
    second_path = folder / "b.pdf"
    shutil.copyfile(source, first_path)
    shutil.copyfile(source, second_path)
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario(client: Any) -> dict[str, tuple[dict, types.CallToolResult]]:
        handle_a = await _open(client, first_path)
        handle_b = await _open(client, second_path)
        assert handle_a != handle_b
        results: dict[str, tuple[dict, types.CallToolResult]] = {}
        for tool, extra in (("get_text", {}), ("search", {"query": "needle"})):
            first = await client.call_tool(tool, {"doc": handle_a, **extra})
            token = (first.structured_content or {})["nextCursor"]
            foreign = await client.call_tool(tool, {"doc": handle_b, **extra, "cursor": token})
            control = await client.call_tool(tool, {"doc": handle_a, **extra, "cursor": token})
            results[tool] = (foreign.structured_content or {}, control)
        return results

    results = _run(config, scenario)

    for tool, (foreign, control) in results.items():
        assert foreign == {"code": "INVALID_ARGS", "reason": "cursor", "retryable": False}, tool
        # The control: the same cursor on its own handle still resumes, so the refusal is the
        # handle check and not the cursor itself.
        assert control.is_error is False, tool
        assert "code" not in (control.structured_content or {}), tool


def test_a_cursor_from_before_a_close_and_reopen_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")

    async def scenario(client: Any) -> tuple[dict, dict, types.CallToolResult]:
        old = await _open(client, path)
        token = (await client.call_tool("get_text", {"doc": old})).structured_content["nextCursor"]
        closed = await client.call_tool("close_document", {"doc": old})
        new = await _open(client, path)  # the same file, a new random handle (handles.py:86)
        assert new != old
        refused = await client.call_tool("get_text", {"doc": new, "cursor": token})
        fresh = await client.call_tool("get_text", {"doc": new})
        resumed = await client.call_tool(
            "get_text", {"doc": new, "cursor": fresh.structured_content["nextCursor"]}
        )
        assert closed.structured_content == {"closed": True}
        return refused.structured_content or {}, resumed.structured_content or {}, resumed

    refused, resumed, last = _run(config, scenario)

    assert refused == {"code": "INVALID_ARGS", "reason": "cursor", "retryable": False}
    assert "code" not in resumed and last.is_error is False


def test_render_page_refuses_an_oversized_page_before_drawing() -> None:
    def drawn(_request: Any) -> None:
        raise AssertionError("drawn before the pixel check")

    # 3000 by 3000 points at 96 dpi is 4000 by 4000 pixels, 16,000,000 over the 4,000,000 cap.
    page = SimpleNamespace(rect=Rect(0, 0, 3000, 3000), render=drawn)

    with pytest.raises(ToolError) as caught:
        read_tools.render_page(_render_context(page))
    assert caught.value.code == "RENDER_TOO_LARGE"


def test_render_page_draws_a_page_exactly_at_the_pixel_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    # 72 by 72 points at 96 dpi is 96 by 96 pixels, 9216 in all. A cap of exactly that draws; one
    # pixel less refuses, so the cap is "greater than", not "at or above".
    renders: list[Any] = []

    def render(request: Any) -> SimpleNamespace:
        renders.append(request)
        return SimpleNamespace(width=1, height=1, samples=b"\0\0\0", stride=3)

    page = SimpleNamespace(rect=Rect(0, 0, 72, 72), render=render)

    monkeypatch.setattr(read_tools, "MAX_RENDER_PIXELS", 9215)
    with pytest.raises(ToolError) as caught:
        read_tools.render_page(_render_context(page))
    assert caught.value.code == "RENDER_TOO_LARGE"
    assert renders == []

    monkeypatch.setattr(read_tools, "MAX_RENDER_PIXELS", 9216)
    outcome = read_tools.render_page(_render_context(page))
    assert len(renders) == 1
    assert outcome.image is not None and outcome.image[1] == "image/png"


class _FakeSession:
    """Just enough of a session for ``render_page`` to reach its pixel check."""

    def __init__(self, page: Any) -> None:
        self.lock = threading.RLock()
        self.page_count = 1
        self.document = SimpleNamespace(page=lambda _index: page)


def _render_context(page: Any) -> Any:
    entry = SimpleNamespace(session=_FakeSession(page), handle="doc_x")
    core = SimpleNamespace(handles=SimpleNamespace(get=lambda _doc: entry))
    return SimpleNamespace(arguments={"doc": "doc_x", "page": 0, "dpi": 96}, core=core)


def test_a_cursor_replayed_with_other_arguments_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    # The cursor binds the whole call (design 908 2.3): a changed query, flag or page list would
    # resume a list that is not the one the cursor was issued for.
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")
    others: list[dict[str, Any]] = [
        {"query": "needles"},
        {"query": "needle", "case_sensitive": True},
        {"query": "needle", "whole_word": True},
        {"query": "needle", "pages": REVERSED},
    ]

    async def scenario(client: Any) -> list[dict]:
        doc = await _open(client, path)
        first = await client.call_tool("search", {"doc": doc, "query": "needle"})
        token = (first.structured_content or {})["nextCursor"]
        replays = [
            await client.call_tool("search", {"doc": doc, **other, "cursor": token})
            for other in others
        ]
        return [result.structured_content or {} for result in replays]

    for structured in _run(config, scenario):
        assert structured == {"code": "INVALID_ARGS", "reason": "cursor", "retryable": False}


def test_schema_defaults_are_filled_so_an_explicit_default_resumes_the_same_walk(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")
    explicit = {"case_sensitive": False, "whole_word": False}

    async def scenario(client: Any) -> tuple[list[dict], list[dict]]:
        doc = await _open(client, path)
        body = (
            await client.call_tool("search", {"doc": doc, "query": "needle"})
        ).structured_content
        hits: list[dict] = list((body or {})["hits"])
        token = (body or {})["nextCursor"]
        replies: list[dict] = []
        while token is not None:
            args = {"doc": doc, "query": "needle", **explicit, "cursor": token}
            body = (await client.call_tool("search", args)).structured_content or {}
            replies.append(body)
            hits.extend(body.get("hits", []))
            token = body.get("nextCursor")
        return hits, replies

    hits, replies = _run(config, scenario)

    assert not any("code" in reply for reply in replies)  # the explicit defaults are accepted
    assert len(hits) == 25 * 60  # the same walk as without them: no gap or repeat
    assert [h["index"] for h in hits] == sorted(h["index"] for h in hits)


def test_get_text_cursor_replayed_with_other_pages_is_invalid_args(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")

    async def scenario(client: Any) -> dict:
        doc = await _open(client, path)
        first = await client.call_tool("get_text", {"doc": doc})
        token = (first.structured_content or {})["nextCursor"]
        other = await client.call_tool("get_text", {"doc": doc, "pages": REVERSED, "cursor": token})
        return other.structured_content or {}

    assert _run(config, scenario) == {
        "code": "INVALID_ARGS",
        "reason": "cursor",
        "retryable": False,
    }


def test_a_cursor_replayed_with_other_arguments_after_an_edit_is_invalid_not_stale(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    # The arguments are checked before the version, so a mismatch is never reported as STALE_CURSOR.
    config, path = _open_folder(tmp_path, fixture_pdf, "many_pages")
    core = McpCore(config, catalogue_module.TOOLS)
    try:
        doc = _call(core, "open_document", {"path": str(path)})["doc"]
        token = _call(core, "get_text", {"doc": doc})["nextCursor"]
        entry = core.handles.get(doc)
        entry.session.undo_stack.push(_Nothing(), entry.session.document)  # one edit
        with pytest.raises(ToolError) as other:
            _call(core, "get_text", {"doc": doc, "pages": REVERSED, "cursor": token})
        assert (other.value.code, other.value.reason) == ("INVALID_ARGS", "cursor")
        with pytest.raises(ToolError) as same:
            _call(core, "get_text", {"doc": doc, "cursor": token})
        assert same.value.code == "STALE_CURSOR"
    finally:
        core.close()


def test_the_cursor_codec_refuses_another_scope_and_a_non_text_scope() -> None:
    token = cursor.encode("search", "doc_x", 0, scope="a", i=0, o=0)
    assert cursor.decode(token, "search", "doc_x", 0, scope="a") == {"i": 0, "o": 0}
    for scope, version in (("b", 0), ("b", 5)):  # another scope, same or older version
        with pytest.raises(ToolError) as other:
            cursor.decode(token, "search", "doc_x", version, scope=scope)
        assert (other.value.code, other.value.reason) == ("INVALID_ARGS", "cursor")
    # A signed body whose scope is not a string: the MAC holds, the shape does not.
    odd = cursor.sign({"t": "search", "h": "doc_x", "v": 0, "s": 7, "p": {"i": 0, "o": 0}})
    with pytest.raises(ToolError) as malformed:
        cursor.decode(odd, "search", "doc_x", 0)
    assert (malformed.value.code, malformed.value.reason) == ("INVALID_ARGS", "cursor")


def test_a_page_over_the_text_limit_is_omitted_and_the_walk_goes_on(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three pages, the middle one about 1,600 characters, with the limit at 500 (issue #1026): the
    middle block is omitted with no text, the walk reads the pages on either side, and search
    names the skipped page in skipped_pages."""
    monkeypatch.setattr(engine_base, "MAX_PAGE_TEXT_CHARS", 500)
    config, path = _open_folder(tmp_path, fixture_pdf, "text_three_pages")

    async def scenario(client: Any) -> tuple[dict, dict, dict]:
        doc = await _open(client, path)
        text = await client.call_tool("get_text", {"doc": doc})
        hits = await client.call_tool("search", {"doc": doc, "query": "heading"})
        clean = await client.call_tool("search", {"doc": doc, "query": "heading", "pages": [0, 2]})
        return (
            text.structured_content or {},
            hits.structured_content or {},
            clean.structured_content or {},
        )

    text, hits, clean = _run(config, scenario)

    blocks = text["document_text"]
    assert [b["index"] for b in blocks] == [0, 1, 2]
    assert "omitted" not in blocks[0] and blocks[0]["text"]
    assert blocks[1] == {"index": 1, "text": "", "omitted": "page_text_too_large"}
    assert "omitted" not in blocks[2] and blocks[2]["text"]
    assert "nextCursor" not in text and text["truncated"] is False
    assert hits["skipped_pages"] == [1]
    assert sorted({h["index"] for h in hits["hits"]}) == [0, 2]
    assert "skipped_pages" not in clean
