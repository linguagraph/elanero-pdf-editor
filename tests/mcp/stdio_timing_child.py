"""The timing child (design m3.md 2.3 steps 8 and 9): the server with ``list_documents`` held for a
while, so a request can be in flight when stdin closes.

``slow`` answers after half a second. ``stuck`` never returns, and the shutdown deadline is cut to
one second, so the test sees the deadline line without waiting ten.

Run by the test as ``python tests/mcp/stdio_timing_child.py <slow|stuck> --mcp [options]``.
"""

from __future__ import annotations

import sys
import threading

import pdfeditor.mcp.lifecycle as lifecycle
import pdfeditor.mcp.stdio as stdio

MODE = sys.argv.pop(1)
_handler = lifecycle.list_documents
_held = threading.Event()  # never set: the stuck call outlives the close


def _held_call(ctx: object) -> object:
    if MODE == "stuck":
        _held.wait()
    else:
        _held.wait(0.5)
    return _handler(ctx)  # type: ignore[arg-type]


lifecycle.list_documents = _held_call  # type: ignore[assignment]

if __name__ == "__main__":
    if MODE == "stuck":
        stdio.SHUTDOWN_SECONDS = 1.0
    from pdfeditor.app import run

    sys.exit(run(["pdfeditor", *sys.argv[1:]]))
