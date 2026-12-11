"""Pack the folder build into the MCPB bundle that Claude Desktop installs (m3.md section 4).

The bundle is a zip with ``manifest.json`` and ``icon.png`` at the root and the folder build under
``server/``. It is built here with Python's ``zipfile`` and no npm tool (D48). The manifest is
generated, never hand-edited (D49): its values come from the build (version, tool list).

Stdlib only, like build_exe.py, which calls ``pack`` after the folder build passed its self-test.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ICON = ROOT / "src" / "pdfeditor" / "data" / "branding" / "elanero"
ICON = ICON / "icons" / "png" / "elanero-256.png"
TOOLS = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "tools.json"
SIZE_BUDGET_MB = 150  # the same compressed budget as the MSIX, which packs the same folder
MANIFEST_VERSION = "0.3"
SERVER_EXE = "server/Elanero.exe"
# The Python runtime DLL PyInstaller copies next to the exe; its name follows the build's Python.
# The Python runtime DLL: python3NN.dll (not the stable-ABI stub python3.dll, and no subfolder).
PYTHON_DLL = re.compile(r"server/_internal/python3\d{2,}\.dll")
# A fixed timestamp, so two builds of the same folder give the same bytes (the zip format's
# earliest date, which is 1980).
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
LONG_DESCRIPTION = (
    "Elanero runs on your computer and reads, searches and edits PDF files there, with its own "
    "engine. Elanero itself makes no network calls. Elanero can only open files in the folders you "
    "choose, and it saves to new files unless you add a folder where it may replace files. What a "
    "tool returns, such as page text, is passed to Claude Desktop and from there to the AI model "
    "you use."
)


class BundleError(Exception):
    """The bundle is wrong or over budget; the message says what to fix."""


def tools() -> list[dict[str, str]]:
    """Name and description of each MCP tool, sorted by name, from the shipped tool list."""
    data = json.loads(TOOLS.read_text(encoding="utf-8"))
    listed = [{"name": tool["name"], "description": tool["description"]} for tool in data["tools"]]
    return sorted(listed, key=lambda tool: tool["name"])


def manifest(version: str, tool_list: list[dict[str, str]]) -> dict[str, Any]:
    """The MCPB manifest for this build. The argument order and both ``user_config`` entries are
    part of the install contract: an empty optional list expands to no arguments."""
    return {
        "manifest_version": MANIFEST_VERSION,
        "name": "elanero",
        "display_name": "Elanero PDF editor",
        "version": version,
        "description": "Read, search and edit PDF files on your computer with Elanero's engine.",
        "long_description": LONG_DESCRIPTION,
        "author": {"name": "Elanero", "url": "https://github.com/linguagraph/elanero-pdf-editor"},
        "license": "AGPL-3.0-or-later",
        "homepage": "https://linguagraph.github.io/elanero-pdf-editor/guide/mcp/",
        "repository": {"type": "git", "url": "https://github.com/linguagraph/elanero-pdf-editor"},
        "support": "https://github.com/linguagraph/elanero-pdf-editor/issues",
        "icon": "icon.png",
        "keywords": ["pdf", "redaction", "annotations", "ocr"],
        "server": {
            "type": "binary",
            "entry_point": SERVER_EXE,
            "mcp_config": {
                "command": "${__dirname}/server/Elanero",
                "args": [
                    "--mcp",
                    "--allow-dir",
                    "${user_config.allowed_directories}",
                    "--allow-overwrite",
                    "${user_config.overwrite_directories}",
                ],
                "env": {},
                "platform_overrides": {"win32": {"command": "${__dirname}/server/Elanero.exe"}},
            },
        },
        "user_config": {
            "allowed_directories": {
                "type": "directory",
                "multiple": True,
                "required": True,
                "title": "Folders Elanero may open and save in",
                "description": (
                    "Elanero can read PDF files in these folders and save new files to them."
                ),
            },
            "overwrite_directories": {
                "type": "directory",
                "multiple": True,
                "required": False,
                "title": "Folders where Elanero may replace files",
                "description": "Optional. Elanero still asks you before it replaces a file.",
            },
        },
        "tools": tool_list,
        "tools_generated": False,
        "compatibility": {"platforms": ["win32"]},
    }


def check_manifest(data: dict[str, Any]) -> None:
    """Raise BundleError listing every rule the manifest breaks (MANIFEST.md 0.3).

    The rules are written out here because no schema file of the MCPB repository was read."""
    problems: list[str] = []

    def need(ok: bool, text: str) -> None:
        if not ok:
            problems.append(text)

    need(data.get("manifest_version") == MANIFEST_VERSION, "manifest_version must be 0.3")
    for key in ("name", "version", "description"):
        need(isinstance(data.get(key), str) and bool(data.get(key)), f"{key} must be a text")
    author = data.get("author")
    need(isinstance(author, dict) and isinstance(author.get("name"), str), "author.name missing")
    server = data.get("server")
    need(isinstance(server, dict), "server must be an object")
    if isinstance(server, dict):
        need(server.get("type") == "binary", "server.type must be binary")
        need(server.get("entry_point") == SERVER_EXE, f"server.entry_point must be {SERVER_EXE}")
        config = server.get("mcp_config")
        need(isinstance(config, dict), "server.mcp_config must be an object")
        if isinstance(config, dict):
            need(isinstance(config.get("command"), str), "mcp_config.command must be a text")
            need(isinstance(config.get("args"), list), "mcp_config.args must be a list")
    user_config = data.get("user_config")
    need(isinstance(user_config, dict), "user_config must be an object")
    if isinstance(user_config, dict):
        allowed = user_config.get("allowed_directories", {})
        need(allowed.get("type") == "directory", "allowed_directories must be a directory")
        need(allowed.get("required") is True, "allowed_directories must be required")
        need("default" not in allowed, "allowed_directories must have no default")
        overwrite = user_config.get("overwrite_directories", {})
        need(overwrite.get("type") == "directory", "overwrite_directories must be a directory")
        need(overwrite.get("required") is False, "overwrite_directories must be optional")
    tool_list = data.get("tools")
    need(isinstance(tool_list, list), "tools must be a list")
    if isinstance(tool_list, list):
        need(all(isinstance(t.get("name"), str) for t in tool_list), "every tool needs a name")
    need(data.get("compatibility", {}).get("platforms") == ["win32"], "platforms must be win32")
    if problems:
        raise BundleError("manifest rules: " + "; ".join(problems))


def _folder_files(folder: Path) -> list[tuple[str, Path]]:
    """Every file of the folder build as (path in the bundle, file), sorted for a stable zip."""
    entries = [
        ("server/" + path.relative_to(folder).as_posix(), path)
        for path in folder.rglob("*")
        if path.is_file()
    ]
    return sorted(entries)


def _write(zf: zipfile.ZipFile, name: str, source: Path) -> None:
    info = zipfile.ZipInfo(name, date_time=FIXED_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    with source.open("rb") as src, zf.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)


def pack(folder: Path, out: Path, version: str, budget_mb: float = SIZE_BUDGET_MB) -> Path:
    """Write ``out`` from the folder build in ``folder``, then check it: the manifest, the
    required server files and the size. It is written to a temp file and replaced only when
    the check passes."""
    if not (folder / "Elanero.exe").is_file():
        raise BundleError(f"no Elanero.exe in {folder}: build the folder first")
    out.parent.mkdir(parents=True, exist_ok=True)
    temp = out.with_name(out.name + ".tmp")
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            manifest_text = json.dumps(manifest(version, tools()), indent=2, ensure_ascii=False)
            zf.writestr(
                zipfile.ZipInfo("manifest.json", date_time=FIXED_TIME),
                manifest_text + "\n",
                compress_type=zipfile.ZIP_DEFLATED,
            )
            _write(zf, "icon.png", ICON)
            for name, source in _folder_files(folder):
                _write(zf, name, source)
        verify(temp, budget_mb)
        os.replace(temp, out)
    finally:
        temp.unlink(missing_ok=True)
    return out


def verify(bundle: Path, budget_mb: float = SIZE_BUDGET_MB) -> None:
    """Reopen the bundle and check what Claude Desktop needs from it."""
    size_mb = bundle.stat().st_size / 1024 / 1024
    if size_mb > budget_mb:
        raise BundleError(f"the bundle is {size_mb:.1f} MB, over the {budget_mb} MB budget")
    with zipfile.ZipFile(bundle) as zf:
        names = set(zf.namelist())
        data = json.loads(zf.read("manifest.json").decode("utf-8"))
    check_manifest(data)
    if "icon.png" not in names:
        raise BundleError("icon.png is missing from the bundle")
    if SERVER_EXE not in names:
        raise BundleError(f"{SERVER_EXE} is missing from the bundle")
    if not any(PYTHON_DLL.fullmatch(name) for name in names):
        raise BundleError(
            "no server/_internal/python3NN.dll in the bundle: the build is incomplete"
        )
