"""Document content is labelled untrusted on every read tool (design m1.md 2.9, section 4).

The ``sensitive`` fixture carries an email, a name and a title. Those strings may appear only in
fields listed in ``catalogue.DOCUMENT_FIELDS``, and a text block that holds them starts with the
untrusted label.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.read_tools import UNTRUSTED
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

SENTINELS = ("jane.example@example.com", "Jane Example", "Confidential report")


def _leaves(value: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    """Every string in a result, with its field path (``hits[].text`` for a list item's key)."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _leaves(child, f"{prefix}.{key}" if prefix else key)
    elif isinstance(value, list):
        for child in value:
            yield from _leaves(child, f"{prefix}[]")
    elif isinstance(value, str):
        yield prefix, value


def _is_document(path: str) -> bool:
    return any(
        path == field or path.startswith((f"{field}.", f"{field}[]"))
        for field in catalogue_module.DOCUMENT_FIELDS
    )


def test_document_strings_appear_only_in_document_fields(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    shutil.copyfile(fixture_pdf("sensitive"), folder / "sensitive.pdf")
    config = ServerConfig(allowed_dirs=(folder,))

    async def scenario() -> list[tuple[str, Any]]:
        async with mcp_client(catalogue_module.TOOLS, config=config) as client:
            opened = await client.call_tool(
                "open_document", {"path": str(folder / "sensitive.pdf")}
            )
            doc = opened.structured_content["doc"]
            calls = [
                ("open_document", {"path": str(folder / "sensitive.pdf")}),
                ("get_page_info", {"doc": doc}),
                ("get_text", {"doc": doc}),
                ("search", {"doc": doc, "query": "Jane"}),
                ("get_metadata", {"doc": doc}),
                ("get_outline", {"doc": doc}),
            ]
            results = []
            for name, arguments in calls:
                result = await client.call_tool(name, arguments)
                results.append((name, result))
            return results

    results = asyncio.run(scenario())

    document_hits = 0
    for name, result in results:
        structured = result.structured_content or {}
        for path, text in _leaves(structured):
            if _is_document(path):
                document_hits += any(sentinel in text for sentinel in SENTINELS)
                continue
            for sentinel in SENTINELS:
                assert sentinel not in text, f"{name} put document text in {path}"
        # open_document keeps the title in a field and its text ("Opened ...") mirrors none of it.
        carries_text = any(_is_document(p) and t for p, t in _leaves(structured))
        if carries_text and name != "open_document":
            assert result.content[0].text.startswith(UNTRUSTED), name
    # The check is not vacuous: the sentinels did reach document fields.
    assert document_hits > 0
