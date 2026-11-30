"""Protocol faults are JSON-RPC errors; bad arguments are tool errors (design m1.md 2.3, D2)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError

from tests.mcp import fakes
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only


def test_unknown_tool_name_is_jsonrpc_invalid_params_and_runs_nothing() -> None:
    async def scenario() -> MCPError:
        async with mcp_client() as client:
            with pytest.raises(MCPError) as caught:
                await client.call_tool("get_txt", {})
            return caught.value

    error = asyncio.run(scenario())

    assert error.code == -32602
    assert error.error.message == "Unknown tool: get_txt"
    assert fakes.CALLS == []


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"mode": 3}, "/mode"),  # wrong type
        ({}, "/"),  # a required field is missing
        ({"mode": "ok", "extra": 1}, "/"),  # an extra field
        ({"mode": "ok", "count": -1}, "/count"),  # below the minimum
    ],
)
def test_invalid_arguments_are_a_tool_error_with_a_pointer(
    arguments: dict[str, Any], reason: str
) -> None:
    async def scenario() -> Any:
        async with mcp_client() as client:
            return await client.call_tool("probe", arguments)

    result = asyncio.run(scenario())

    assert result.is_error is True
    assert result.structured_content == {
        "code": "INVALID_ARGS",
        "reason": reason,
        "retryable": False,
    }
    assert fakes.CALLS == []  # the schema failed before the handler


def test_invalid_argument_value_is_never_echoed() -> None:
    async def scenario() -> Any:
        async with mcp_client() as client:
            return await client.call_tool("probe", {"mode": "secret-value-xyz"})

    result = asyncio.run(scenario())

    assert result.is_error is True
    assert "secret-value-xyz" not in json.dumps(result.model_dump(by_alias=True))


@pytest.mark.parametrize(
    ("mode", "code", "reason"),
    [
        ("action_error", "INVALID_ARGS", "page"),  # an ActionError keeps its own reason
        ("refused", "REFUSED", None),
    ],
)
def test_action_errors_reach_the_client_with_their_code(
    mode: str, code: str, reason: str | None
) -> None:
    async def scenario() -> Any:
        async with mcp_client() as client:
            return await client.call_tool("probe", {"mode": mode})

    result = asyncio.run(scenario())

    assert result.is_error is True
    assert result.structured_content == {"code": code, "reason": reason, "retryable": False}


def test_unexpected_exception_is_internal_without_its_text() -> None:
    async def scenario() -> Any:
        async with mcp_client() as client:
            return await client.call_tool("probe", {"mode": "internal"})

    result = asyncio.run(scenario())

    assert result.is_error is True
    assert result.structured_content == {"code": "INTERNAL", "reason": None, "retryable": False}
    assert "secret" not in json.dumps(result.model_dump(by_alias=True))
