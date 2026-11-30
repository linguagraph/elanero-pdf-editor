"""THROWAWAY M0.4 spike probe (released mcp 2.3.0 from PyPI). Never merged."""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from typing import Any


def build_server() -> Any:
    from mcp.server.mcpserver import MCPServer

    srv = MCPServer("elanero-spike")

    @srv.tool(description="Echo the text back (M0.4 probe).")
    def echo(text: str) -> str:
        return text

    return srv


async def _probe() -> dict[str, Any]:
    import importlib.metadata as md

    from mcp import Client

    out: dict[str, Any] = {}
    try:
        out["mcp_version"] = md.version("mcp")
    except Exception as exc:  # the frozen-metadata issue shows up here without copy_metadata
        out["mcp_version"] = f"ERROR {exc!r}"
    async with Client(build_server()) as c:
        disc = await c.session.discover()
        out["discover_supported_versions"] = list(getattr(disc, "supported_versions", []))
        tools = await c.list_tools()
        out["tools"] = [t.name for t in tools.tools]
        res = await c.call_tool("echo", {"text": "hi"})
        out["echo"] = str(getattr(res.content[0], "text", ""))
    out["RESULT"] = "OK"
    return out


def serve_http(port: int) -> int:
    """Streamable HTTP server for the conformance suite (127.0.0.1 only)."""
    build_server().run("streamable-http", host="127.0.0.1", port=port)
    return 0


def main(argv: list[str]) -> int:
    import asyncio

    if "--mcp-probe-http" in argv:
        return serve_http(int(argv[argv.index("--mcp-probe-http") + 1]))
    i = argv.index("--mcp-probe")
    outfile = argv[i + 1]
    try:
        result = asyncio.run(_probe())
    except BaseException as exc:
        import traceback

        result = {"RESULT": "FAIL", "error": repr(exc), "tb": traceback.format_exc()}
    Path(outfile).write_text(json.dumps(result, indent=2), encoding="utf-8")
    with contextlib.suppress(AttributeError):  # windowed exe: sys.stdout is None
        sys.stdout.write(json.dumps(result) + "\n")
    return 0 if result["RESULT"] == "OK" else 1
