"""Lock windows of the MCP's multi-step reads (#1025; design docs/mcp/design/issue-1025.md 2.2).

Dev script, run by hand from the repo root, never in CI. For each corpus document and each walking
tool it opens the document through the in-process MCP core, follows ``nextCursor`` to the end and
records, after one untimed warm-up and ``RUNS`` timed walks:

- calls, total wall time and the lock windows (outermost holds of ``session.lock``, timed by a
  proxy that wraps ``ENGINE_LOCK``): count, p50, p99, max and their sum;
- the probe thread's waits for ``ENGINE_LOCK`` (max): what a renderer waiting on the lock sees,
  including holds the proxy cannot see;
- a ``gc`` row per document: the holds of ``engine_lock.collect()`` that the server runs during
  the walks (its own collections take ``ENGINE_LOCK`` directly, so the proxy cannot see them);
- peak working set of the process (Windows; ``ru_maxrss`` elsewhere).

Automatic cyclic GC is turned off as the app and the server turn it off (``install_manual_gc``),
so only the server's own collections run during the timed walks.

Each (document, tool) result is appended to a JSON-lines file as soon as it is measured, so a run
that fails part way keeps its finished rows. ``--resume`` continues such a run from the first row
that is not recorded yet. The corpus is built once into a persistent work folder and reused.

Run it from the repo root::

    uv run python scripts/mcp_lock_windows.py --quick          # 50 pages, a few seconds
    uv run python scripts/mcp_lock_windows.py --out report.txt  # the full corpus, hours
    uv run python scripts/mcp_lock_windows.py --resume --out report.txt  # continue a failed run
    uv run python scripts/mcp_lock_windows.py --file real.pdf   # plus a real file (only its
                                                                # page count and size are printed)
    uv run python scripts/mcp_lock_windows.py --scale 2 --workdir <other folder>  # rule 2's growth
                                                                # check: double the hostile counts
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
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
DEFAULT_WORKDIR = Path(tempfile.gettempdir()) / "mcp_lock_windows"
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
# Realistic large office document. The outline stays under the engine's MAX_OUTLINE_VISITS
# (100,000), so every tool's open succeeds and its walks can be timed.
FULL = {"pages": 2_000, "annots": 2_000, "outline": 20_000, "attachments": 2_000, "widgets": 2_000}
QUICK = {"pages": 50, "annots": 500, "outline": 1_000, "attachments": 500, "widgets": 500}
# The counts that --scale multiplies (rule 2's growth check, D12); the page count stays.
HOSTILE_KEYS = ("annots", "outline", "attachments", "widgets")
STAT_KEYS = ("calls", "total", "windows", "p50", "p99", "max", "sum", "wait", "peak")
GC_TOOL = "gc"  # the row for the server's own collections, one per document

Entry = tuple[str, Path, Callable[[], None]]  # label, file, makes the file if it is missing

# Every ``engine_lock.collect()`` seen while the timer is installed, in seconds (see timed_collect).
GC_HOLDS: list[float] = []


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


@contextlib.contextmanager
def timed_collect() -> Iterator[None]:
    """Times each ``engine_lock.collect()`` the server makes into ``GC_HOLDS``.

    The server calls it through the module attribute after tool calls (``McpCore``), so replacing
    the attribute times those holds. Its lock is taken inside ``collect``, which the session proxy
    cannot see, so this is the only record of them.
    """
    real = engine_lock.collect

    def timed() -> int:
        start = time.perf_counter()
        try:
            return real()
        finally:
            GC_HOLDS.append(time.perf_counter() - start)

    engine_lock.collect = timed
    try:
        yield
    finally:
        engine_lock.collect = real


def _attach(doc: pymupdf.Document, count: int, size: int) -> None:
    for k in range(count):
        doc.embfile_add(f"a{k}.bin", b"x" * size)


def _tmp_of(path: Path) -> Path:
    """The name a corpus file is written under; it gets its final name only when complete."""
    return path.with_name(path.name + ".tmp")


def _save(doc: pymupdf.Document, path: Path) -> None:
    """Saves to a temporary name and renames it: a build killed or cut short by a full disk
    leaves a ``.tmp`` file, never a partial file under the name --resume would reuse."""
    tmp = _tmp_of(path)
    tmp.unlink(missing_ok=True)
    doc.save(tmp)
    doc.close()
    os.replace(tmp, path)


def _copy(src: Path, path: Path) -> None:
    tmp = _tmp_of(path)
    tmp.unlink(missing_ok=True)
    shutil.copyfile(src, tmp)
    os.replace(tmp, path)


def _intact(path: Path, pages: int) -> bool:
    """True when the file opens without repair and holds ``pages`` pages. Cheap: no text is read.

    A file that MuPDF had to repair, or that opens with fewer pages, would silently measure a
    different document, so it is rebuilt rather than reused.
    """
    try:
        with pymupdf.open(path) as doc:
            return doc.page_count == pages and not doc.is_repaired
    except Exception:
        return False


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
    _save(doc, path)


def _attach_in_one_pass(doc: pymupdf.Document, count: int, size: int) -> None:
    """Same files as ``_attach``, written as objects and one name tree: ``embfile_add`` rebuilds
    the tree on every call, which takes minutes at 20,000 entries."""
    names = []
    for k in range(count):
        name = f"a{k}.bin"
        stream = doc.get_new_xref()
        doc.update_object(stream, "<< /Type /EmbeddedFile >>")
        doc.update_stream(stream, b"x" * size)
        spec = doc.get_new_xref()
        doc.update_object(
            spec, f"<< /Type /Filespec /F ({name}) /UF ({name}) /EF << /F {stream} 0 R >> >>"
        )
        names.append((name, spec))
    names.sort()  # a name tree must be sorted by key
    entries = " ".join(f"({name}) {spec} 0 R" for name, spec in names)
    doc.xref_set_key(doc.pdf_catalog(), "Names", f"<< /EmbeddedFiles << /Names [{entries}] >> >>")


def _text_annots_in_one_pass(
    doc: pymupdf.Document, page: pymupdf.Page, count: int, point: Callable[[int], tuple[int, int]]
) -> None:
    """Writes ``count`` text annotations (contents "n", 16 pt icons as ``add_text_annot``) and
    sets the page's /Annots once: ``add_text_annot`` is quadratic in the annotations on the page."""
    height = page.rect.height
    refs = []
    for j in range(count):
        x, y = point(j)
        xref = doc.get_new_xref()
        doc.update_object(
            xref,
            f"<< /Type /Annot /Subtype /Text /Rect [{x} {height - y - 16} {x + 16} {height - y}]"
            f" /Contents (n) /Name /Note /F 4 /P {page.xref} 0 R >>",
        )
        refs.append(f"{xref} 0 R")
    doc.xref_set_key(page.xref, "Annots", "[" + " ".join(refs) + "]")


def build_hostile_page(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages; page 5 holds the annotations, so one page fetch is one long window."""
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    _text_annots_in_one_pass(
        doc,
        doc[4],
        sizes["annots"],
        lambda j: (20 + (j % 50) * 10, 20 + (j // 50) % 60 * 10),
    )
    _save(doc, path)


def build_hostile_fields(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages; page 5 holds the widgets (text fields), so one page read is one long window.

    Written as objects in one pass, as the annotations are: ``add_widget`` rebuilds the page's
    annotations on every call.
    """
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    page = doc[4]
    height = page.rect.height
    refs = []
    for j in range(sizes["widgets"]):
        x, y = 20 + (j % 40) * 14, 20 + (j // 40) % 50 * 14  # top-left, in points
        xref = doc.get_new_xref()
        doc.update_object(
            xref,
            f"<< /Type /Annot /Subtype /Widget /FT /Tx /T (f{j}) /DA (/Helv 0 Tf 0 g)"
            f" /Rect [{x} {height - y - 12} {x + 12} {height - y}] /F 4 /P {page.xref} 0 R >>",
        )
        refs.append(f"{xref} 0 R")
    doc.xref_set_key(page.xref, "Annots", "[" + " ".join(refs) + "]")
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm", "<< /Fields [" + " ".join(refs) + "] >>")
    _save(doc, path)


def build_hostile_outline(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages and a flat outline of many entries: the whole tree is loaded in one call."""
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    doc.set_toc([[1, f"E{i}", i % 10 + 1] for i in range(sizes["outline"])])
    _save(doc, path)


def build_hostile_attachments(path: Path, sizes: dict[str, int]) -> None:
    """Ten pages and many tiny attachments: the name tree is read in one call."""
    doc = pymupdf.open()
    for _ in range(10):
        doc.new_page(width=612, height=792)
    _attach_in_one_pass(doc, sizes["attachments"], 16)
    _save(doc, path)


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


def measure(
    core: McpCore, doc: str, tool: str, document: str = "", gc_timed: list[float] | None = None
) -> dict[str, float]:
    """One warm-up walk, then ``RUNS`` timed ones: medians, and the max of the peaks.

    The server's collections made during the timed walks are added to ``gc_timed``.
    """
    entry = core.handles.get(doc)
    rows: list[dict[str, float]] = []
    for run in range(RUNS + 1):
        proxy = _TimedLock()
        entry.session.lock = proxy  # every engine call of the walk now goes through the proxy
        probe = _Probe()
        probe.start()
        gc_mark = len(GC_HOLDS)
        try:
            calls, total = walk(core, doc, tool)
        finally:
            probe.done.set()  # a failed walk must not leave the probe thread contending the lock
            probe.join()
        if run == 0:
            print(f"  warm-up walk {document} {tool}: {calls} calls, {total:.1f} s", flush=True)
            continue  # the warm-up walk is not recorded
        if gc_timed is not None:
            gc_timed.extend(GC_HOLDS[gc_mark:])
        print(f"  walk {run}/{RUNS} {document} {tool}: {calls} calls, {total:.1f} s", flush=True)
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


def _when_missing(path: Path, make: Callable[[Path], None], pages: int) -> Callable[[], None]:
    """Builds the corpus file unless the work folder already holds an intact copy of it."""

    def ensure() -> None:
        if path.is_file() and _intact(path, pages):
            return
        path.unlink(missing_ok=True)
        make(path)

    return ensure


def _scale(text: str) -> int:
    """argparse type for ``--scale``: a whole number of at least 1."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("the scale must be at least 1")
    return value


def corpus_sizes(quick: bool, hostile_annots: int | None, scale: int = 1) -> dict[str, int]:
    """The corpus sizes of a run; ``hostile_annots`` replaces the annotation count of the page,
    then ``scale`` multiplies every hostile count (annotations, outline, attachments, widgets)."""
    sizes = dict(QUICK if quick else FULL)
    if hostile_annots is not None:
        sizes["annots"] = hostile_annots
    for key in HOSTILE_KEYS:
        sizes[key] *= scale
    return sizes


def corpus_kind(quick: bool, scale: int) -> str:
    """The name of a run's corpus in the results file and the banner; ``x2`` marks a scaled run."""
    kind = "quick" if quick else "full"
    return kind if scale == 1 else f"{kind} x{scale}"


def gc_row(document: str, holds: list[float]) -> dict[str, Any]:
    """The ``gc`` row of a document: its collections during the timed walks, in the same columns.

    ``wait`` is the longest collection: a renderer asking during a collection waits for all of it.
    The server collects at most once a second after a call, so a short walk has no collection; the
    row then shows zero calls rather than being left out.
    """
    ms = [hold * 1000 for hold in holds]
    longest = max(ms, default=0.0)
    return {
        "document": document,
        "tool": GC_TOOL,
        "status": "ok",
        "calls": len(holds),
        "total": sum(holds),
        "windows": len(holds),
        "p50": percentile(ms, 0.5),
        "p99": percentile(ms, 0.99),
        "max": longest,
        "sum": sum(ms),
        "wait": longest,
        "peak": peak_mb(),
    }


def corpus(
    folder: Path,
    quick: bool,
    real: Path | None,
    hostile_annots: int | None = None,
    scale: int = 1,
) -> list[Entry]:
    """The synthetic documents in ``folder``, then the optional fixture and real-file copies.

    Nothing is built here: each entry builds its file when it is first needed, so a document whose
    tools are all recorded already is never rebuilt or opened.
    """
    sizes = corpus_sizes(quick, hostile_annots, scale)
    builds = (
        ("ordinary_10k", build_ordinary, sizes["pages"]),
        ("hostile_page", build_hostile_page, 10),
        ("hostile_outline", build_hostile_outline, 10),
        ("hostile_attachments", build_hostile_attachments, 10),
        ("hostile_fields", build_hostile_fields, 10),
    )
    entries: list[Entry] = []
    for label, build, pages in builds:
        path = folder / f"{label}.pdf"
        entries.append((label, path, _when_missing(path, partial(build, sizes=sizes), pages)))
    if FIXTURE.is_file():
        path = folder / "perf_mixed_1000.pdf"
        with pymupdf.open(FIXTURE) as fixture:
            fixture_pages = fixture.page_count
        ensure = _when_missing(path, partial(_copy, FIXTURE), fixture_pages)
        entries.append(("perf_mixed_1000", path, ensure))
    else:
        print(f"note: {FIXTURE} is missing; run scripts/make_fixtures.py to include it", flush=True)
    if real is not None:
        path = folder / "real.pdf"  # a per-run copy, removed at the end of the run
        entries.append(("real_file", path, lambda: shutil.copyfile(real, path)))
    return entries


def check_sizes(workdir: Path, quick: bool, hostile_annots: int | None, scale: int) -> bool:
    """Records the corpus sizes in the work folder; refuses a folder built with other sizes."""
    current = {
        "kind": corpus_kind(quick, scale),
        "sizes": corpus_sizes(quick, hostile_annots, scale),
    }
    path = workdir / "sizes.json"
    if not path.is_file():
        path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        return True
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        existing = None
    if existing != current:
        print(
            "refused: this work folder holds a corpus built with other sizes; "
            "use another --workdir or delete the folder",
            flush=True,
        )
        return False
    return True


class Results:
    """Appends JSON lines to the results file and makes each one durable before returning."""

    def __init__(self, path: Path, header: dict[str, Any] | None) -> None:
        self._fh = None
        if path.is_file() and path.stat().st_size > 0:
            # A run killed mid-write leaves a torn last line; start the next record on a new line.
            with path.open("rb") as check:
                check.seek(-1, os.SEEK_END)
                torn = check.read(1) != b"\n"
            self._fh = path.open("a", encoding="utf-8")
            if torn:
                self._fh.write("\n")
        else:
            self._fh = path.open("a", encoding="utf-8")
            if header is not None:
                self.write(header)

    def write(self, record: dict[str, Any]) -> None:
        assert self._fh is not None
        self._fh.write(json.dumps(record) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def load_results(path: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Returns the header record (or None) and the measurement rows; torn lines are skipped."""
    header: dict[str, Any] | None = None
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue  # the torn last line of an interrupted run; its row is measured again
        if record.get("kind") == "header":
            header = record
        else:
            rows.append(record)
    return header, rows


def banner(quick: bool, hostile_annots: int, scale: int) -> list[str]:
    lines = ["MCP lock windows (#1025)"]
    if quick:
        lines.append(
            "QUICK RUN: not a baseline; hostile windows and the cursor walk cost are not measured."
        )
    lines.extend(machine_lines())
    lines.append(f"Corpus: {corpus_kind(quick, scale)}; {RUNS} timed walks per tool")
    lines.append(f"hostile annotations: {hostile_annots}; hostile counts scaled x{scale}")
    lines.append(
        f"{'document':<20}{'tool':<22}{'calls':>7}{'total s':>9}{'windows':>9}"
        f"{'p50 ms':>9}{'p99 ms':>9}{'max ms':>9}{'sum ms':>10}{'wait ms':>10}{'peak MB':>9}"
    )
    return lines


def format_row(row: dict[str, Any]) -> str:
    if row["status"] != "ok":
        return f"{row['document']:<20}{row['tool']:<22}error: {row['error_type']}"
    return (
        f"{row['document']:<20}{row['tool']:<22}{row['calls']:>7.0f}{row['total']:>9.2f}"
        f"{row['windows']:>9.0f}{row['p50']:>9.2f}{row['p99']:>9.2f}{row['max']:>9.2f}"
        f"{row['sum']:>10.2f}{row['wait']:>10.2f}{row['peak']:>9.0f}"
    )


def describe(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return f"{doc.page_count} pages, {path.stat().st_size / 2**20:.1f} MB"


def core_open(core: McpCore, path: Path) -> dict[str, Any]:
    outcome = core.call_tool(
        "open_document", {"path": str(path)}, ClientInfo(), NO_PROGRESS, CancelToken()
    )
    return dict(outcome.structured)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--quick", action="store_true", help="a reduced corpus (50 pages)")
    parser.add_argument("--file", type=Path, help="a real file to add to the corpus")
    parser.add_argument(
        "--hostile-annots",
        type=int,
        default=None,
        help="annotations on the hostile page (default: 20,000 full, 500 quick); a new workdir",
    )
    parser.add_argument(
        "--scale",
        type=_scale,
        default=1,
        help="multiply the hostile counts (annotations, outline, attachments, widgets) by N, "
        "for the growth check of rule 2; a new workdir and results file",
    )
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    parser.add_argument(
        "--workdir",
        type=Path,
        default=DEFAULT_WORKDIR,
        help="persistent folder for the corpus and results (kept after the run)",
    )
    parser.add_argument(
        "--results", type=Path, help="JSON-lines results file (default: <workdir>/results.jsonl)"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--resume", action="store_true", help="skip rows already recorded")
    group.add_argument("--fresh", action="store_true", help="delete the results file first")
    args = parser.parse_args(argv)

    workdir: Path = args.workdir
    results_path: Path = args.results or workdir / "results.jsonl"
    kind = corpus_kind(args.quick, args.scale)
    workdir.mkdir(parents=True, exist_ok=True)
    if not check_sizes(workdir, args.quick, args.hostile_annots, args.scale):
        return 2
    if args.fresh and results_path.is_file():
        results_path.unlink()

    header, rows = load_results(results_path) if results_path.is_file() else (None, [])
    if rows and not args.resume:
        print(
            "refused: the results file already has rows. Pass --resume to continue the run, "
            "or --fresh to delete it and start over.",
            flush=True,
        )
        return 2
    if header is not None and header.get("corpus") != kind:
        print(
            "refused: the results file was written for the other corpus (quick or full, and "
            "its scale); use another --results or --fresh",
            flush=True,
        )
        return 2
    done = {(row.get("document"), row.get("tool")) for row in rows}

    annots = corpus_sizes(args.quick, args.hostile_annots, args.scale)["annots"]
    for line in banner(args.quick, annots, args.scale):
        print(line, flush=True)
    new_header = {
        "kind": "header",
        "machine": machine_lines(),
        "corpus": kind,
        "runs": RUNS,
    }
    results = Results(results_path, new_header)
    measured = failed = 0
    # The server's automatic cyclic GC is off, as the app and the server run it (rule 6).
    engine_lock.install_manual_gc()
    try:
        with timed_collect():
            for label, path, ensure in corpus(
                workdir, args.quick, args.file, args.hostile_annots, args.scale
            ):
                remaining = [tool for tool in TOOLS if (label, tool) not in done]
                if not remaining:
                    continue  # every tool is recorded: the document is neither built nor opened
                core = McpCore(ServerConfig(allowed_dirs=(workdir,)), catalogue_module.TOOLS)
                gc_timed: list[float] = []
                try:
                    try:
                        ensure()
                        doc = str(core_open(core, path)["doc"])
                    except Exception as exc:
                        # Without the document no tool can run: each remaining tool gets an error.
                        for tool in remaining:
                            failed += 1
                            _record_error(results, label, tool, exc)
                        continue
                    for tool in remaining:
                        try:
                            summary = measure(core, doc, tool, label, gc_timed)
                        except Exception as exc:
                            failed += 1
                            _record_error(results, label, tool, exc)
                            continue
                        row = {"document": label, "tool": tool, "status": "ok"}
                        row.update({key: summary[key] for key in STAT_KEYS})
                        results.write(row)
                        measured += 1
                        print(format_row(row), flush=True)
                    if (label, GC_TOOL) not in done:
                        row = gc_row(label, gc_timed)
                        results.write(row)
                        print(format_row(row), flush=True)
                finally:
                    core.close()
    finally:
        results.close()
        if args.file is not None:
            (workdir / "real.pdf").unlink(missing_ok=True)

    _, all_rows = load_results(results_path)
    if args.out is not None:
        lines = banner(args.quick, annots, args.scale) + [format_row(row) for row in all_rows]
        if any(row.get("document") == "real_file" for row in all_rows) and args.file is not None:
            lines.append(f"  (real file: {describe(args.file)})")  # its name is never printed
        args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        f"done: {measured} rows measured this run, {failed} failed; "
        f"{len(all_rows)} rows in the results file"
        + ("; report written" if args.out is not None else "; no --out report requested"),
        flush=True,
    )
    return 0


def _record_error(results: Results, label: str, tool: str, exc: Exception) -> None:
    """Records one failed (document, tool) by its exception class only: never its message."""
    name = type(exc).__name__
    results.write({"document": label, "tool": tool, "status": "error", "error_type": name})
    print(f"{label} {tool}: tool failed ({name}); continuing", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
