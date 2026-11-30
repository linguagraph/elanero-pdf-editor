"""Shared fixtures for the MCP tests."""

from __future__ import annotations

import pytest

from tests.mcp import fakes


@pytest.fixture(autouse=True)
def _reset_handler_calls() -> None:
    fakes.CALLS.clear()
