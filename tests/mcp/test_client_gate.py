"""The -32021 gate: a request whose client did not declare a needed capability is refused (D1).

Checked on each protocol path, because the gate reads the capability from a different place on
each: the session on the handshake, the request envelope on the modern version.
"""

from __future__ import annotations

import asyncio

import pytest
from mcp.shared.exceptions import MCPError

from tests.mcp import fakes
from tests.mcp.harness import mcp_client

pytestmark = pytest.mark.desktop_only

MODES = ["auto", "legacy", "2026-07-28"]


@pytest.mark.parametrize("mode", MODES)
def test_tool_needing_form_elicitation_is_refused_without_it(mode: str) -> None:
    async def scenario() -> MCPError:
        async with mcp_client(mode=mode) as client:
            with pytest.raises(MCPError) as caught:
                await client.call_tool("save_probe", {})
            return caught.value

    error = asyncio.run(scenario())

    assert error.code == -32021
    assert error.error.data == {"requiredCapabilities": {"elicitation": {"form": {}}}}
    assert fakes.CALLS == []  # the handler never ran


@pytest.mark.parametrize("mode", MODES)
def test_tool_needing_form_elicitation_runs_when_it_is_declared(mode: str) -> None:
    async def scenario() -> object:
        async with mcp_client(mode=mode, elicitation=True) as client:
            return await client.call_tool("save_probe", {})

    result = asyncio.run(scenario())

    assert result.is_error is False  # type: ignore[attr-defined]
    assert result.structured_content == {"saved": True}  # type: ignore[attr-defined]
    assert fakes.CALLS == ["save"]


@pytest.mark.parametrize("mode", MODES)
def test_read_tool_is_never_refused_for_missing_capabilities(mode: str) -> None:
    async def scenario() -> object:
        async with mcp_client(mode=mode) as client:  # declares nothing at all
            return await client.call_tool("probe", {"mode": "ok"})

    result = asyncio.run(scenario())

    assert result.is_error is False  # type: ignore[attr-defined]
    assert fakes.CALLS == ["probe"]
