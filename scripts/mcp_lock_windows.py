"""Lock windows of the MCP's multi-step reads (#1025; design docs/mcp/design/issue-1025.md 2.2).

Dev script, run by hand from the repo root, never in CI. For each corpus document and each walking
tool it opens the document through the in-process MCP core, follows ``nextCursor`` to the end and
records, after one untimed warm-up and ``RUNS`` timed walks:

- calls, total wall time and the lock windows (outermost holds of ``session.lock``, timed by a
  proxy that wraps ``ENGINE_LOCK``): count, p50, p99, max and their sum;
- the probe thread's waits for ``ENGINE_LOCK`` (max): what a renderer waiting on the lock sees,
  including holds the proxy cannot see;
- peak working set of the process (Windows; ``ru_maxrss`` elsewhere).

The corpus is built into a temporary folder that is the server's only allowed folder, and removed
at the end. Run it from the repo root::

    uv run python scripts/mcp_lock_windows.py --quick          # 50 pages, a few seconds
    uv run python scripts/mcp_lock_windows.py --out report.txt  # the full corpus, minutes
    uv run python scripts/mcp_lock_windows.py --file real.pdf   # plus a real file (only its
                                                                # page count and size are printed)
"""

from __future__ import annotations

import argparse
import ctypes
import shutil
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import pymupdf

from pdfeditor.core import engine_lock
from pdfeditor.core.jobs import CancelToken
from pdfeditor.mcp import ServerConfig
from pdfeditor.mcp import catalogue as catalogue_module
from pdfeditor.mcp.core import NO_PROGRESS, ClientInfo, McpCore

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp_perf import machine_lines

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "generated" / "perf_mixed_1000.pdf"
RUNS = 3
PROBE_S = 0.002
TOOLS = (
    "list_annotations",
    "list_redaction_marks",
    "list_form_fields",
    "list_attachments",
    "get_outline",
    "get_page_info",
    "get_text",
    "search",
)
EXTRA_ARGS: dict[str, dict[str, Any]] = {"search": {"query": "zzz-absent"}}  # reads every page
TEXT = ("lorem ipsum dolor sit amet " * 90)[:2000]
FULL = {"pages": 10_000, "annots": 20_000, "outline": 200_000, "attachments": 20_000}
QUICK = {"pages": 50, "annots": 500, "outline": 1_000, "attachments": 500}


class _TimedLock:
    """Stands in for ``session.lock``: times each outermost hold of the re-entrant engine lock."""

    def __init__(self) -> None:
        self.depth = 0
        self.windows: list[float] = []
        self._start = 0.0

    def __enter__(self) -> _TimedLock:
        engine_lock.ENGINE_LOCK.acquire()
        self.depth += 1
        if self.depth == 1:
            self._start = time.perf_counter()
        return self

    def __exit__(self, *exc: object) -> None:
        if self.depth == 1:
            self.windows.append(time.perf_counter() - self._start)
        self.depth -= 1
        engine_lock.ENGINE_LOCK.release()


class _Probe(threading.Thread):
    """Asks for the engine lock every ``PROBE_S`` and records how long each request waited.

    The "wait" figure is a lower bound, not a measurement of the longest hold. PyMuPDF releases
    the GIL only in some calls, so while a long C call holds the GIL this thread cannot start its
    timestamp until the call returns; a long hold then shows only as its tail. Never use the
    "wait" figure to pass a tool whose "max ms" (window) figure fails.
    """

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.done = threading.Event()
        self.waits: list[float] = []

    def run(self) -> None:
        while not self.done.is_set():
            start = time.perf_counter()
            engine_lock.ENGINE_LOCK.acquire()
            self.waits.append(time.perf_counter() - start)
            engine_lock.ENGINE_LOCK.release()
            self.done.wait(PROBE_S)


class _Counters(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS
    _fields_: ClassVar[list[tuple[str, Any]]] = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def peak_mb() -> float:
    """Peak memory of this process so far, in MB (it never falls, so the max over runs is kept)."""
    if sys.platform == "win32":
        # Typed explicitly: the process handle is a 64-bit pseudo handle (-1), and ctypes would
        # otherwise pass it as a 32-bit int and get ERROR_INVALID_HANDLE.
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        counters = _Counters()
        counters.cb = ctypes.sizeof(_Counters)
        ok = psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        )
        return counters.PeakWorkingSetSize / 2**20 if ok else 0.0
    import resource

    scale = 1024 if sys.platform.startswith("linux") else 1024 * 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale


def _attach(doc: pymupdf.Document, count: int, size: int) -> None:
    for k in range(count):
        doc.embfile_add(f"a{k}.bin", b"x" * size)


def build_ordinary(path: Path, sizes: dict[str, int]) -> None:
    """Text on every page, two annotations per page, a text field every 10th page, attachments and
    a three-level outline with one entry per page (or per 1 when the document is small)."""
    doc = pymupdf.open()
    for i in range(sizes["pages"]):
        page = doc.new_page(width=612, height=792)
        page.insert_textbox(pymupdf.Rect(72, 72, 540, 720), TEXT, fontsize=8)
        page.add_text_annot(pymupdf.Point(100, 100), "note")
        page.add_text_annot(pymupdf.Point(200, 100), "note")
        if i % 10 == 0:
            widget = pymupdf.Widget()
            widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = f"field_{i}"
            widget.rect = pymupdf.Rect(72, 740, 300, 760)
            page.add_widget(widget)
    _attach(doc, 100, 1024)
    doc.set_toc([[1 + i % 3, f"Entry {i}", i % sizes["pages"] + 1] for i in range(sizes["pages"])])
    doc.save(path)
    doc.close()


def build_hostile_page(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages; page 5 holds the annotations, so one page fetch is one long window."""
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    page = doc[4]
    for j in range(sizes["annots"]):
        page.add_text_annot(pymupdf.Point(20 + (j % 50) * 10, 20 + (j // 50) % 60 * 10), "n")
    doc.save(path)
    doc.close()


def build_hostile_outline(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages and a flat outline of many entries: the whole tree is loaded in one call."""
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    doc.set_toc([[1, f"E{i}", i % 10 + 1] for i in range(sizes["outline"])])
    doc.save(path)
    doc.close()


def build_hostile_attachments(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages and many tiny attachments: the name tree is read in one call."""
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    _attach(doc, sizes["attachments"], 16)
    doc.save(path)
    doc.close()


def walk(core: McpCore, doc: str, tool: str) -> tuple[int, float]:
    """Follows ``nextCursor`` to the end; returns the number of calls and the wall time."""
    calls, cursor = 0, None
    start = time.perf_counter()
    while True:
        arguments: dict[str, Any] = {"doc": doc, **EXTRA_ARGS.get(tool, {})}
        if cursor is not None:
            arguments["cursor"] = cursor
        outcome = core.call_tool(tool, arguments, ClientInfo(), NO_PROGRESS, CancelToken())
        calls += 1
        cursor = dict(outcome.structured).get("nextCursor")
        if cursor is None:
            return calls, time.perf_counter() - start


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(share * (len(ordered) - 1)))] if ordered else 0.0


def measure(core: McpCore, doc: str, tool: str) -> dict[str, float]:
    """One warm-up walk, then ``RUNS`` timed ones: medians, and the max of the peaks."""
    entry = core.handles.get(doc)
    rows: list[dict[str, float]] = []
    for run in range(RUNS + 1):
        proxy = _TimedLock()
        entry.session.lock = proxy  # every engine call of the walk now goes through the proxy
        probe = _Probe()
        probe.start()
        calls, total = walk(core, doc, tool)
        probe.done.set()
        probe.join()
        if run == 0:
            continue  # the warm-up walk is not recorded
        windows = proxy.windows
        rows.append(
            {
                "calls": calls,
                "total": total,
                "windows": len(windows),
                "p50": percentile(windows, 0.5) * 1000,
                "p99": percentile(windows, 0.99) * 1000,
                "max": max(windows, default=0.0) * 1000,
                "sum": sum(windows) * 1000,
                "wait": max(probe.waits, default=0.0) * 1000,
                "peak": peak_mb(),
            }
        )
    summary = {key: statistics.median(row[key] for row in rows) for key in rows[0]}
    for key in ("max", "wait", "peak"):
        summary[key] = max(row[key] for row in rows)
    return summary


def corpus(folder: Path, quick: bool, real: Path | None) -> list[tuple[str, Path]]:
    """Builds the synthetic documents in ``folder`` and copies the optional real file there."""
    sizes = QUICK if quick else FULL
    builds = (
        ("ordinary_10k", build_ordinary),
        ("hostile_page", build_hostile_page),
        ("hostile_outline", build_hostile_outline),
        ("hostile_attachments", build_hostile_attachments),
    )
    documents = []
    for label, build in builds:
        path = folder / f"{label}.pdf"
        build(path, sizes)
        documents.append((label, path))
    if FIXTURE.is_file():
        copy = folder / "perf_mixed_1000.pdf"
        shutil.copyfile(FIXTURE, copy)
        documents.append(("perf_mixed_1000", copy))
    else:
        print(f"note: {FIXTURE} is missing; run scripts/make_fixtures.py to include it")
    if real is not None:
        copy = folder / "real.pdf"
        shutil.copyfile(real, copy)
        documents.append(("real_file", copy))  # only its page count and size are printed
    return documents


def describe(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return f"{doc.page_count} pages, {path.stat().st_size / 2**20:.1f} MB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--quick", action="store_true", help="a reduced corpus (50 pages)")
    parser.add_argument("--file", type=Path, help="a real file to add to the corpus")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args(argv)

    lines = ["MCP lock windows (#1025)"]
    if args.quick:
        lines.append(
            "QUICK RUN: not a baseline; hostile windows and the cursor walk cost are not measured."
        )
    lines.extend(machine_lines())
    lines.append(f"Corpus: {'quick' if args.quick else 'full'}; {RUNS} timed walks per tool")
    lines.append(
        f"{'document':<20}{'tool':<22}{'calls':>7}{'total s':>9}{'windows':>9}"
        f"{'p50 ms':>9}{'p99 ms':>9}{'max ms':>9}{'sum ms':>10}{'wait ms':>10}{'peak MB':>9}"
    )
    folder = Path(tempfile.mkdtemp(prefix="mcp_lock_windows_"))
    try:
        for label, path in corpus(folder, args.quick, args.file):
            core = McpCore(ServerConfig(allowed_dirs=(folder,)), catalogue_module.TOOLS)
            try:
                doc = str(core_open(core, path)["doc"])
                for tool in TOOLS:
                    s = measure(core, doc, tool)
                    lines.append(
                        f"{label:<20}{tool:<22}{s['calls']:>7.0f}{s['total']:>9.2f}"
                        f"{s['windows']:>9.0f}{s['p50']:>9.2f}{s['p99']:>9.2f}{s['max']:>9.2f}"
                        f"{s['sum']:>10.2f}{s['wait']:>10.2f}{s['peak']:>9.0f}"
                    )
            finally:
                core.close()
            if label == "real_file":  # its name and path are never printed
                lines.append(f"  (real file: {describe(path)})")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    report = "\n".join(lines)
    print(report)
    if args.out is not None:
        args.out.write_text(report + "\n", encoding="utf-8")
    return 0


def core_open(core: McpCore, path: Path) -> dict[str, Any]:
    outcome = core.call_tool(
        "open_document", {"path": str(path)}, ClientInfo(), NO_PROGRESS, CancelToken()
    )
    return dict(outcome.structured)


if __name__ == "__main__":
    raise SystemExit(main())
