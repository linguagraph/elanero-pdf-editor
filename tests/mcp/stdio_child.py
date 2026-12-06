"""The stray-output child (design m3.md 2.6): the server, with ``list_documents`` also writing to
stdout by three routes. The test checks that every stdout line is still JSON-RPC and that all three
markers reach stderr.

Run by the test as ``python tests/mcp/stdio_child.py --mcp [options]``.
"""

from __future__ import annotations

import logging
import os
import sys

import pdfeditor.mcp.lifecycle as lifecycle

_handler = lifecycle.list_documents


def _noisy(ctx: object) -> object:
    print("stray-print", flush=True)  # the sys.stdout route
    os.write(1, b"stray-fd\n")  # the file-descriptor route (a C-level write lands here too)
    logging.getLogger("pdfeditor.mcp").info("stray-log")
    return _handler(ctx)  # type: ignore[arg-type]


lifecycle.list_documents = _noisy  # type: ignore[assignment]

if __name__ == "__main__":
    from pdfeditor.app import run

    sys.exit(run(["pdfeditor", *sys.argv[1:]]))
