"""The parent watcher (design m3.md 2.5, D39): an orphaned server ends when its parent is killed.

The orphan cases need Windows (the watcher is Windows only). The source-run checks run everywhere.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import IO

import pytest

from pdfeditor.mcp import parent_watch
from tests.mcp.stdio_driver import ENVELOPE

pytestmark = pytest.mark.desktop_only

# The base interpreter, not the venv's python.exe: a venv launcher runs the real interpreter as its
# child, and that child dies with the launcher (a job object), which would hide the orphan case.
_BASE = getattr(sys, "_base_executable", sys.executable)
# The venv's .pth files add paths (pywin32, the editable source) that only the parent knows, so
# the child gets this process's whole sys.path.
_ENV = {**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)}

# An intermediate process that starts the server with the same inherited pipes and then waits, so
# killing it leaves the server orphaned, as a host that kills only its bootloader would (D39).
_INTERMEDIATE = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.argv[1], '-m', 'pdfeditor', '--mcp', *sys.argv[2:]])\n"
    "time.sleep(600)\n"
)


def test_a_source_run_is_not_a_one_file_child() -> None:
    assert parent_watch.is_one_file_child() is False


def test_the_watcher_is_not_armed_for_a_source_run() -> None:
    assert parent_watch.arm(lambda: None) is False


def _pump(stream: IO[bytes], lines: queue.Queue[bytes | None]) -> None:
    for line in iter(stream.readline, b""):
        lines.put(line)
    lines.put(None)  # EOF on stdout: every writer is gone


def _start_orphan_case(
    extra: list[str],
) -> tuple[subprocess.Popen[bytes], queue.Queue[bytes | None]]:
    """Start the server under an intermediate process, wait for its first answer, and return
    the intermediate and the queue of the server's stdout lines (``None`` at EOF)."""
    intermediate = subprocess.Popen(
        [_BASE, "-c", _INTERMEDIATE, _BASE, *extra],
        env=_ENV,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert intermediate.stdout is not None and intermediate.stdin is not None
    lines: queue.Queue[bytes | None] = queue.Queue()
    threading.Thread(target=_pump, args=(intermediate.stdout, lines), daemon=True).start()
    discover = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "server/discover",
        "params": {"_meta": ENVELOPE},
    }
    intermediate.stdin.write(json.dumps(discover).encode() + b"\n")
    intermediate.stdin.flush()
    answer = lines.get(timeout=120)  # the first start imports the engine: allow for it
    assert answer is not None and json.loads(answer)["id"] == 1
    return intermediate, lines


@pytest.mark.skipif(sys.platform != "win32", reason="the parent watcher is Windows only")
def test_parent_kill_ends_server() -> None:
    intermediate, lines = _start_orphan_case(["--mcp-watch-parent"])
    try:
        intermediate.kill()  # TerminateProcess: the server's stdin stays open, as a host's would
        # Every writer of the pipe must be gone: the server exits, so stdout reaches EOF.
        assert lines.get(timeout=5) is None
    finally:
        intermediate.kill()
        intermediate.wait(timeout=30)


@pytest.mark.skipif(sys.platform != "win32", reason="the parent watcher is Windows only")
def test_without_the_flag_a_source_run_does_not_arm() -> None:
    intermediate, lines = _start_orphan_case([])
    try:
        intermediate.kill()
        time.sleep(3)  # longer than the watcher would need, were it armed
        assert lines.empty()  # no EOF: the orphaned server is still running and holds stdout
    finally:
        if intermediate.stdin is not None:
            intermediate.stdin.close()  # the server reads EOF and exits
