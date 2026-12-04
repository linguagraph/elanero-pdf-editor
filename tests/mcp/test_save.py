"""Undo, redo and saving through the SDK client (design m1.md 2.10, 2.4; M1.5).

Replacing a file is the one irreversible step, so these tests check that the user is asked through
the host (D1), that a declined or forged answer leaves the file as it was, and that a signed file
keeps its signatures on every path that writes it (an incremental update, never a rewrite).
"""

from __future__ import annotations

import asyncio
import hashlib
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from mcp import types
from mcp.shared.exceptions import MCPError

from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.handles import HandleTable
from pdfeditor.mcp.tools import action_tools
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

MODES = ["auto", "legacy", "2026-07-28"]
TOOLS = (*catalogue_module.TOOLS, *action_tools())


def _run(
    config: ServerConfig,
    scenario: Callable[[Any], Any],
    *,
    mode: str = "auto",
    answer: str = "decline",
) -> Any:
    async def main() -> Any:
        async with mcp_client(
            TOOLS, mode=mode, elicitation=True, answer=answer, config=config
        ) as c:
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


def _rotation(info: Any) -> int:
    return int(info.structured_content["pages"][0]["rotation"])


def test_undo_and_redo_walk_the_session_stack(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    before = _digest(source)

    async def scenario(client: Any) -> list[dict[str, Any]]:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        steps = []
        for tool in ("undo", "undo", "redo"):
            result = await client.call_tool(tool, {"doc": doc})
            info = await client.call_tool("get_page_info", {"doc": doc, "pages": [0]})
            steps.append(
                {
                    "tool": tool,
                    "error": result.is_error,
                    **result.structured_content,
                    "rotation": _rotation(info),
                }
            )
        return steps

    steps = _run(ServerConfig(allowed_dirs=(folder,)), scenario)

    assert [step["done"] for step in steps] == [True, False, True]
    assert [step["rotation"] for step in steps] == [0, 0, 90]
    assert steps[0]["redo_label"] != ""  # the undone rotation is now the redo step
    assert all(step["error"] is False for step in steps)
    assert _digest(source) == before  # undo and redo never write the file


def test_save_as_over_an_existing_file_outside_an_overwrite_folder_is_refused(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    other = folder / "other.pdf"
    other.write_bytes(b"keep me")

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        return await client.call_tool("save_as", {"doc": doc, "path": str(other)})

    result = _run(ServerConfig(allowed_dirs=(folder,)), scenario)

    assert result.is_error and result.structured_content["code"] == "TARGET_EXISTS"
    assert other.read_bytes() == b"keep me"


def test_save_outside_an_overwrite_folder_is_refused(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    before = _digest(source)

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        return await client.call_tool("save", {"doc": doc})

    result = _run(ServerConfig(allowed_dirs=(folder,)), scenario)

    assert result.is_error and result.structured_content["code"] == "OVERWRITE_NOT_ALLOWED"
    assert _digest(source) == before


@pytest.mark.parametrize("mode", MODES)
def test_save_without_form_elicitation_is_minus_32021(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], mode: str
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario() -> MCPError:
        async with mcp_client(TOOLS, mode=mode, config=config) as client:
            doc = await _open(client, source)
            with pytest.raises(MCPError) as caught:
                await client.call_tool("save", {"doc": doc})
            return caught.value

    error = asyncio.run(scenario())

    assert error.code == -32021
    assert error.error.data == {"requiredCapabilities": {"elicitation": {"form": {}}}}


@pytest.mark.parametrize("mode", MODES)
def test_declined_replace_leaves_the_file_unchanged(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], mode: str
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    before = _digest(source)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> tuple[Any, Any]:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        saved = await client.call_tool("save", {"doc": doc})
        copied = await client.call_tool("save_as", {"doc": doc, "path": str(source)})
        return saved, copied

    saved, copied = _run(config, scenario, mode=mode, answer="decline")

    assert saved.structured_content["code"] == "DECLINED"
    assert copied.structured_content["code"] == "DECLINED"
    assert _digest(source) == before


@pytest.mark.parametrize("mode", MODES)
def test_accepted_replace_writes_the_copy_over_the_existing_file(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], mode: str
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    existing = folder / "existing.pdf"
    existing.write_bytes(b"old")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        return await client.call_tool("save_as", {"doc": doc, "path": str(existing)})

    result = _run(config, scenario, mode=mode, answer="accept")

    assert result.is_error is False
    assert existing.read_bytes() != b"old"
    with pikepdf.open(fixture_pdf("text_multipage")) as original:
        pages = len(original.pages)
    with pikepdf.open(existing) as pdf:
        assert len(pdf.pages) == pages


ACCEPT = {"confirm_replace": types.ElicitResult(action="accept", content={"replace": True})}


async def _ask_then_accept(client: Any, args: dict[str, Any]) -> tuple[Any, str]:
    """Ask, then answer once with the state the question carried (2026-07-28)."""
    asked = await client.session.call_tool("save_as", args, allow_input_required=True)
    state = asked.request_state
    accepted = await client.session.call_tool(
        "save_as",
        args,
        input_responses=ACCEPT,
        request_state=state,
        allow_input_required=True,
    )
    return accepted, state


def test_a_forged_or_replayed_answer_is_declined(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    existing = folder / "existing.pdf"
    existing.write_bytes(b"old")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        args = {"doc": doc, "path": str(existing)}
        forged = await client.session.call_tool(
            "save_as",
            args,
            input_responses=ACCEPT,
            request_state="forged",
            allow_input_required=True,
        )
        accepted, state = await _ask_then_accept(client, args)
        existing.write_bytes(b"other")  # the file changed; a used answer must not replace it again
        replayed = await client.session.call_tool(
            "save_as",
            args,
            input_responses=ACCEPT,
            request_state=state,
            allow_input_required=True,
        )
        return forged, accepted, replayed

    forged, accepted, replayed = _run(config, scenario, mode="2026-07-28")

    assert forged.is_error and forged.structured_content["code"] == "DECLINED"
    assert accepted.is_error is False
    assert replayed.is_error and replayed.structured_content["code"] == "DECLINED"
    assert existing.read_bytes() == b"other"


def test_a_used_confirmation_cannot_overwrite_again(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    existing = folder / "existing.pdf"
    existing.write_bytes(b"old")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        args = {"doc": doc, "path": str(existing)}
        _, state = await _ask_then_accept(client, args)
        first_write = existing.read_bytes()
        existing.write_bytes(b"edited by someone else")
        replayed = await client.session.call_tool(
            "save_as",
            args,
            input_responses=ACCEPT,
            request_state=state,
            allow_input_required=True,
        )
        return first_write, replayed

    first_write, replayed = _run(config, scenario, mode="2026-07-28")

    assert first_write != b"old"  # the first, accepted answer replaced the file
    assert replayed.is_error and replayed.structured_content["code"] == "DECLINED"
    assert existing.read_bytes() == b"edited by someone else"


def test_an_edit_between_the_question_and_the_answer_is_stale(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    existing = folder / "existing.pdf"
    existing.write_bytes(b"old")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    accept = {"confirm_replace": types.ElicitResult(action="accept", content={"replace": True})}

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        args = {"doc": doc, "path": str(existing)}
        asked = await client.session.call_tool("save_as", args, allow_input_required=True)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        return await client.session.call_tool(
            "save_as",
            args,
            input_responses=accept,
            request_state=asked.request_state,
            allow_input_required=True,
        )

    result = _run(config, scenario, mode="2026-07-28")

    assert result.is_error and result.structured_content["code"] == "STALE_CURSOR"
    assert existing.read_bytes() == b"old"


def test_a_signed_document_keeps_its_signature_when_saved_as_a_copy(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "annotations_signed")
    original = source.read_bytes()
    copy = folder / "signed_copy.pdf"

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        return await client.call_tool("save_as", {"doc": doc, "path": str(copy)})

    result = _run(ServerConfig(allowed_dirs=(folder,)), scenario)

    assert result.structured_content == {
        "file_name": "signed_copy.pdf",
        "incremental": True,
        "signatures_kept": True,
    }
    saved = copy.read_bytes()
    assert saved.startswith(original)  # an incremental update appends to the signed bytes
    with pikepdf.open(copy) as pdf:
        assert int(pdf.Root.AcroForm.SigFlags) == 3
        assert any(str(field.get("/T")) == "Sig1" for field in pdf.Root.AcroForm.Fields)


@pytest.mark.parametrize("mode", MODES)
def test_save_over_a_signed_source_is_an_incremental_update(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], mode: str
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "annotations_signed")
    original = source.read_bytes()
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        return await client.call_tool("save", {"doc": doc})

    result = _run(config, scenario, mode=mode, answer="accept")

    assert result.is_error is False
    assert result.structured_content == {
        "file_name": "annotations_signed.pdf",
        "incremental": True,
        "signatures_kept": True,
    }
    saved = source.read_bytes()
    assert saved != original and saved.startswith(original)


@pytest.mark.parametrize("mode", MODES)
def test_save_as_over_an_existing_file_without_elicitation_is_minus_32021(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], mode: str
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "text_multipage")
    existing = folder / "existing.pdf"
    existing.write_bytes(b"old")
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))

    async def scenario() -> MCPError:
        async with mcp_client(TOOLS, mode=mode, config=config) as client:
            doc = await _open(client, source)
            with pytest.raises(MCPError) as caught:
                await client.call_tool("save_as", {"doc": doc, "path": str(existing)})
            return caught.value

    error = asyncio.run(scenario())

    assert error.code == -32021
    assert existing.read_bytes() == b"old"


def test_save_over_a_signed_source_that_needs_a_full_rewrite_is_refused(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, source = _folder(tmp_path, fixture_pdf, "annotations_signed")
    before = _digest(source)
    config = ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,))
    lookup = HandleTable.get

    def full_save_session(self: HandleTable, handle: str) -> Any:
        # Redaction and security actions set this (M1.7); a test cannot reach them yet.
        entry = lookup(self, handle)
        entry.session.require_full_save = True
        return entry

    monkeypatch.setattr(HandleTable, "get", full_save_session)

    async def scenario(client: Any) -> Any:
        doc = await _open(client, source)
        await client.call_tool("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        return await client.call_tool("save", {"doc": doc})

    result = _run(config, scenario, mode="2026-07-28", answer="accept")

    assert result.is_error and result.structured_content["code"] == "SAVE_FAILED"
    assert _digest(source) == before  # refused: neither the bytes nor the signature changed
    with pikepdf.open(source) as pdf:
        assert int(pdf.Root.AcroForm.SigFlags) == 3
