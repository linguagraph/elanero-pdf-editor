"""MCP performance numbers on this machine (M6.4; recorded in docs/mcp/perf.md).

It measures and prints, with no budget (the owner sets that later):

- cold start: spawn of ``python -m pdfeditor --mcp`` to the first ``server/discover`` answer,
  median of 5 runs (the driver of ``mcp_stdio_check.py``, design m3.md 2.6);
- ``render_page`` at 150 dpi and ``get_text`` on page 0 of the 1000-page fixture, through the
  headless server: one untimed warm-up call, then the median of 5 timed calls.

The fixture is copied into a temporary folder that is the server's only allowed folder; that
folder is the only thing written, and it is removed at the end. Run it from the repo root::

    uv run python scripts/mcp_perf.py
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp_stdio_check import StdioServer, cold_start_median

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "generated" / "perf_mixed_1000.pdf"
RUNS = 5
DPI = 150


class _MemoryStatus(ctypes.Structure):
    _fields_: ClassVar[list[tuple[str, Any]]] = [  # MEMORYSTATUSEX
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def total_ram_gb() -> str:
    """Installed physical memory; the OS API on Windows, sysconf elsewhere."""
    if sys.platform == "win32":
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return f"{status.ullTotalPhys / 2**30:.1f} GB"
        return "unknown"
    try:
        pages = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        return "unknown"
    return f"{pages / 2**30:.1f} GB"


def cpu_name() -> str:
    """The marketing CPU name (registry on Windows); ``platform.processor()`` as the fallback."""
    if sys.platform == "win32":
        import winreg

        key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
            name, _ = winreg.QueryValueEx(key, "ProcessorNameString")
        return str(name).strip()
    return platform.processor() or "unknown"


def machine_lines() -> list[str]:
    return [
        f"- OS: {platform.platform()}",
        f"- CPU: {cpu_name()}, {os.cpu_count()} logical processors",
        f"- RAM: {total_ram_gb()}",
        f"- Python: {platform.python_version()}",  # not sys.executable: it holds the user name
    ]


def timed_calls(server: StdioServer, name: str, arguments: dict[str, Any]) -> list[float]:
    """Seconds for ``RUNS`` calls after one untimed warm-up; a failed call stops the run."""
    server.call(name, arguments)  # warm-up: the first call pays for lazy imports and caches
    samples: list[float] = []
    for _ in range(RUNS):
        began = time.perf_counter()
        answer = server.call(name, arguments)
        samples.append(time.perf_counter() - began)
        if answer["result"]["isError"]:
            raise RuntimeError(f"{name} failed: {answer['result']['content']}")
    return samples


def row(label: str, samples: list[float]) -> str:
    ms = [s * 1000 for s in samples]
    return f"| {label} | {statistics.median(ms):.1f} | {min(ms):.1f} | {max(ms):.1f} | {len(ms)} |"


def main() -> int:
    if not FIXTURE.is_file():
        print(f"missing fixture {FIXTURE}; run: uv run python scripts/make_fixtures.py")
        return 1
    with tempfile.TemporaryDirectory(prefix="mcp-perf-") as tmp:
        folder = Path(tmp)
        pdf = folder / FIXTURE.name
        shutil.copyfile(FIXTURE, pdf)
        args = ["--allow-dir", str(folder)]
        cold = cold_start_median(args, RUNS)
        with StdioServer(args) as server:
            server.discover()
            opened = server.call("open_document", {"path": str(pdf)})
            doc = opened["result"]["structuredContent"]["doc"]
            render = timed_calls(server, "render_page", {"doc": doc, "page": 0, "dpi": DPI})
            text = timed_calls(server, "get_text", {"doc": doc, "pages": [0]})

    print("Machine")
    print("\n".join(machine_lines()))
    print()
    print(f"Cold start (spawn to server/discover, median of {RUNS}): {cold:.2f} s")
    print()
    print("| Call | Median (ms) | Min (ms) | Max (ms) | Runs |")
    print("| --- | ---: | ---: | ---: | ---: |")
    print(row(f"render_page, page 1, {DPI} dpi", render))
    print(row("get_text, page 1", text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
