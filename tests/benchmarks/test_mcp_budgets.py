"""MCP performance budgets (M6.4, design docs/mcp/design/m6.4.md): cold start, render, get_text.

The limits live in tests/perf/budgets.json (rows M1 to M3). The method is the one that
docs/mcp/perf.md records: the driver and the timing helper come from scripts/, so the test and the
measurement cannot drift apart. Run serially, like the other budgets (conftest skips this file under
xdist):  uv run pytest tests/benchmarks/test_mcp_budgets.py -s
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.perf.table import limit_ms

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from mcp_perf import timed_calls  # noqa: E402
from mcp_stdio_check import StdioServer, cold_start_samples  # noqa: E402

pytestmark = [pytest.mark.slow, pytest.mark.desktop_only]

FIXTURE = ROOT / "tests" / "fixtures" / "generated" / "perf_mixed_1000.pdf"
FACTOR = float(os.environ.get("PDFEDITOR_PERF_FACTOR", "1"))
COLD_RUNS = 5
DPI = 150


def _check(
    perf: Callable[[str, list[float]], float], metric_id: str, name: str, samples: list[float]
) -> float:
    """Record the samples (seconds) under ``metric_id`` and print the median against its limit."""
    budget = limit_ms(metric_id) * FACTOR
    median = perf(metric_id, samples)
    print(f"\n{name}: median {median:.1f} ms (min {min(samples) * 1000:.1f}), budget {budget:g}")
    assert median < budget, f"{metric_id} median {median:.1f} ms is over the {budget:g} ms budget"
    return median


def test_m1_cold_start(perf: Callable[[str, list[float]], float], tmp_path: Path) -> None:
    # An empty allowed folder: the cold start measures the process, not a document.
    args = ["--allow-dir", str(tmp_path)]
    _check(perf, "M1", "MCP cold start", cold_start_samples(args, COLD_RUNS))


@pytest.fixture
def mixed_server(tmp_path: Path) -> Iterator[tuple[StdioServer, str]]:
    """One server for M2 and M3, with the 1000-page fixture copied into its only allowed folder."""
    if not FIXTURE.is_file():
        pytest.skip(f"missing fixture {FIXTURE}: run scripts/make_fixtures.py")
    pdf = tmp_path / FIXTURE.name
    shutil.copyfile(FIXTURE, pdf)
    with StdioServer(["--allow-dir", str(tmp_path)]) as server:
        server.discover()
        opened = server.call("open_document", {"path": str(pdf)})
        doc = opened["result"]["structuredContent"]["doc"]
        yield server, doc


def test_m2_render_page(
    perf: Callable[[str, list[float]], float], mixed_server: tuple[StdioServer, str]
) -> None:
    server, doc = mixed_server
    samples = timed_calls(server, "render_page", {"doc": doc, "page": 0, "dpi": DPI})
    _check(perf, "M2", f"MCP render_page, page 1 at {DPI} dpi", samples)


def test_m3_get_text(
    perf: Callable[[str, list[float]], float], mixed_server: tuple[StdioServer, str]
) -> None:
    server, doc = mixed_server
    samples = timed_calls(server, "get_text", {"doc": doc, "pages": [0]})
    _check(perf, "M3", "MCP get_text, page 1", samples)
