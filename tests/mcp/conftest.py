"""Shared fixtures for the MCP tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.mcp import fakes

# The stdio driver lives in scripts/ (the build job runs it too, design m3.md 3.3).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))


@pytest.fixture(autouse=True)
def _reset_handler_calls() -> None:
    fakes.CALLS.clear()
