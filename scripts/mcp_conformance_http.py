"""Serve the MCP server over Streamable HTTP for the MCP conformance suite (M6.3).

The suite's server scenarios connect to a URL, and the server speaks stdio only. This script is the
test-only adapter that docs/mcp/plan.md allows: it builds the same server object that
``python -m pdfeditor --mcp`` runs (``build_core`` and ``sdk.create_server``) and exposes it through
the SDK's own Streamable HTTP app on 127.0.0.1. Nothing under ``src/`` imports it and it is not
shipped; it adds no runtime dependency (uvicorn comes with the ``mcp`` extra).

Usage (CI runs it in ``.github/workflows/mcp-conformance.yml``)::

    uv run --no-sync python scripts/mcp_conformance_http.py --port 8765 --allow-dir <folder>

The process runs until it is stopped; the workflow stops it after the suite finishes.
"""

from __future__ import annotations

import argparse
import logging
import tempfile
from collections.abc import Sequence
from pathlib import Path

HOST = "127.0.0.1"  # loopback only: the adapter is a test harness, never a network service


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Serve the MCP server over HTTP for conformance.")
    parser.add_argument("--port", type=int, default=8765, help="the loopback port (default 8765)")
    parser.add_argument(
        "--allow-dir",
        default=None,
        help="the folder the server may read and write (default: a new temporary folder)",
    )
    options = parser.parse_args(argv)

    import uvicorn

    from pdfeditor.mcp import ServerConfig, build_core, bundled_skills
    from pdfeditor.mcp.sdk import create_server

    folder = Path(options.allow_dir) if options.allow_dir else Path(tempfile.mkdtemp(prefix="mcp-"))
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING)  # stderr only; the HTTP body is the wire

    core = build_core(ServerConfig(allowed_dirs=(folder,), overwrite_dirs=(folder,)))
    try:
        app = create_server(core, bundled_skills()).streamable_http_app(host=HOST)
        uvicorn.run(app, host=HOST, port=options.port, log_level="warning")
    finally:
        core.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
