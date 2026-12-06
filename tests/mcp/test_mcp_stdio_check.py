"""The build-job stdio checks (scripts/mcp_stdio_check.py, design m3.md 3.3) on the source tree.

The frozen builds run the same script in CI; here it runs against ``python -m pdfeditor --mcp``, so
a break in the checks themselves shows up on the desktop before a build.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp_stdio_check import main

pytestmark = pytest.mark.desktop_only


@pytest.mark.slow
def test_the_checks_pass_against_the_source_tree(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--source", "--runs", "1"]) == 0
    out = capsys.readouterr().out
    assert "RESULT: OK" in out
    assert out.count("[PASS]") == 7  # discover, round trips, 1 MiB, EOF, JSON-RPC, kill, cold start
    assert "cold start median" in out


def test_a_missing_build_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--exe", str(tmp_path / "missing.exe")]) == 1
    out = capsys.readouterr().out
    assert "no such file" in out
    assert "RESULT: FAILED" in out


def test_a_run_needs_a_target() -> None:
    with pytest.raises(SystemExit) as stop:
        main([])
    assert stop.value.code == 2
