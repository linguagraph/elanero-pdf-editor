"""INVALID_ARGS names the failing place as a JSON pointer, escaping client keys (RFC 6901)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from pdfeditor.mcp.catalogue import Annotations, ToolDef
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

# The property name holds both characters that RFC 6901 escapes: "/" and "~".
KEYED = ToolDef(
    name="keyed",
    title="Keyed",
    description="A test tool whose property names contain / and ~.",
    annotations=Annotations(read_only=True),
    handler="tests.mcp.fakes:probe",
    input_schema={
        "type": "object",
        "properties": {"a/b~c": {"type": "integer"}},
        "additionalProperties": False,
    },
)


def test_pointer_escapes_slash_and_tilde_in_the_failing_key() -> None:
    async def scenario() -> Any:
        async with mcp_client(tools=(KEYED,)) as client:
            return await client.call_tool("keyed", {"a/b~c": "not-an-integer"})

    result = asyncio.run(scenario())

    assert result.is_error is True
    assert result.structured_content["code"] == "INVALID_ARGS"
    assert result.structured_content["reason"] == "/a~1b~0c"
