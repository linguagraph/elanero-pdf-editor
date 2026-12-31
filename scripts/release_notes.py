"""Write the GitHub release notes: the web engine wheel, then the Claude Desktop bundle (MCPB) with
its sha256 and the MCP tools (M6.6, issue #884).

Stdlib only, because the release job runs it on a plain Linux runner. The tool list is read from
the shipped ``tools.json``, the same file the MCPB manifest is built from, so the notes cannot
drift from the bundle. The script fails rather than write partial notes: no bundle, two bundles,
or an empty tool list all stop the release.

    python3 scripts/release_notes.py --assets assets --tools src/pdfeditor/data/mcp/tools.json \\
        --wheel-file <name.whl> --wheel-sha256 <hex> --out notes.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "tools.json"
GUIDE = "https://linguagraph.github.io/elanero-pdf-editor/guide/mcp/"
BUNDLE_GLOB = "Elanero-*-x64.mcpb"


class NotesError(Exception):
    """The release cannot be described correctly; the message says what is wrong."""


def bundle_of(assets: Path) -> Path:
    """The one MCPB bundle in the assets folder."""
    found = sorted(assets.glob(BUNDLE_GLOB))
    if len(found) != 1:
        names = ", ".join(path.name for path in found) or "none"
        raise NotesError(f"expected one {BUNDLE_GLOB} in {assets}, found: {names}")
    return found[0]


def tools_of(path: Path) -> list[dict[str, str]]:
    """Name and title of each MCP tool, sorted by name."""
    data = json.loads(path.read_text(encoding="utf-8"))
    tools = [{"name": tool["name"], "title": tool["title"]} for tool in data["tools"]]
    if not tools:
        raise NotesError(f"{path} lists no MCP tools")
    return sorted(tools, key=lambda tool: tool["name"])


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def notes(
    wheel_file: str, wheel_sha: str, bundle: Path, bundle_sha: str, tools: list[dict[str, str]]
) -> str:
    """The Markdown body: the wheel line first, as the release has always had it, then agent
    access."""
    lines = [
        f"Web engine wheel: {wheel_file}, sha256 {wheel_sha}",
        "",
        "## Agent access (MCP)",
        "",
        f"Claude Desktop bundle: `{bundle.name}`, sha256 `{bundle_sha}`.",
        f"Install it from Claude Desktop (Settings, Extensions). Guide: {GUIDE}",
        "",
        "<details>",
        f"<summary>{len(tools)} MCP tools</summary>",
        "",
    ]
    lines += [f"- `{tool['name']}`: {tool['title']}" for tool in tools]
    lines += ["", "</details>", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--assets", type=Path, required=True, help="folder with the release files")
    parser.add_argument("--tools", type=Path, default=TOOLS, help="the shipped MCP tool list")
    parser.add_argument("--wheel-file", required=True, help="web engine wheel file name")
    parser.add_argument("--wheel-sha256", required=True, help="web engine wheel sha256")
    parser.add_argument("--out", type=Path, required=True, help="Markdown file to write")
    args = parser.parse_args(argv)
    try:
        bundle = bundle_of(args.assets)
        text = notes(
            args.wheel_file,
            args.wheel_sha256,
            bundle,
            sha256_of(bundle),
            tools_of(args.tools),
        )
    except (NotesError, OSError, KeyError, json.JSONDecodeError) as err:
        print(f"release notes: {err}", file=sys.stderr)
        return 1
    args.out.write_text(text, encoding="utf-8")
    print(f"wrote {args.out} ({bundle.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
