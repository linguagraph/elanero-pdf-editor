"""tools/list is deterministic: the same tool table gives the same bytes, sorted by name."""

from __future__ import annotations

import asyncio
import json

import pytest

from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp.core import McpCore
from tests.mcp import fakes
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


def test_two_cores_from_the_same_table_list_identical_json() -> None:
    first = json.dumps(McpCore(ServerConfig(), fakes.TOOLS).list_tools(), sort_keys=False)
    second = json.dumps(McpCore(ServerConfig(), fakes.TOOLS).list_tools(), sort_keys=False)

    assert first == second


def test_tools_are_listed_sorted_by_name_even_when_defined_out_of_order() -> None:
    names = [entry["name"] for entry in McpCore(ServerConfig(), fakes.TOOLS).list_tools()]

    assert names == sorted(names) == ["probe", "save_probe"]


def test_the_sdk_list_matches_the_core_list() -> None:
    async def scenario() -> list[str]:
        async with mcp_client() as client:
            return [tool.name for tool in (await client.list_tools()).tools]

    assert asyncio.run(scenario()) == ["probe", "save_probe"]


def test_production_table_holds_the_lifecycle_tools_in_name_order() -> None:
    # M1.2 (D30), M1.3a, M1.3b and M1.4c: the production table holds the lifecycle, read and
    # action tools. The listing is sorted by name, so it is the same bytes on every server.
    names = [entry["name"] for entry in McpCore(ServerConfig()).list_tools()]

    assert names == sorted(names)
    lifecycle = {"close_document", "list_documents", "open_document"}
    reads = {"get_metadata", "get_outline", "get_page_info", "get_text", "render_page", "search"}
    list_reads = {
        "list_annotations",
        "list_attachments",
        "list_form_fields",
        "list_page_objects",
        "list_redaction_marks",
        "signature_status",
    }
    assert (lifecycle | reads | list_reads) <= set(names)
