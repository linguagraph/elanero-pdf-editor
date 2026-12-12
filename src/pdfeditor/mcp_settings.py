"""The agent access preferences (design m4.md 2.1, D67): a JSON file in the per-user data folder.

The Preferences page writes it and the Qt-free ``--mcp`` process reads it, so this module imports
the standard library and ``pdfeditor.core.paths`` only (no Qt, no engine, no SDK). QSettings is not
used: its registry encoding cannot be read without Qt.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pdfeditor.core.paths import data_dir

log = logging.getLogger(__name__)

VERSION = 1
MAX_FOLDERS = 32  # m4.md 2.1
# UNC, \\?\ and \\.\ paths, and the \??\ namespace: not plain local folders (m3.md D40).
NAMESPACE_PREFIXES = ("\\\\", "//", "\\??\\")
_PLACEHOLDER_PREFIX = "${"  # an unexpanded host placeholder (m3.md D40)


@dataclass(frozen=True)
class Folder:
    """A folder the user shared with agents. ``overwrite`` also allows ``save_as`` to replace."""

    path: str
    overwrite: bool = False


@dataclass(frozen=True)
class McpSettings:
    """The agent access switch and folders. The defaults are off, with no folders."""

    enabled: bool = False
    folders: tuple[Folder, ...] = ()


def settings_path() -> Path:
    """``data_dir()/mcp/settings.json``, next to the logs and the recovery copies."""
    return data_dir() / "mcp" / "settings.json"


def folder_problem(value: str) -> str | None:
    """Why ``value`` cannot be a shared folder, or None when it can. The reason is a fixed phrase,
    never the value: the path can be a user's private folder name (m4.md 2.1)."""
    if value.startswith(_PLACEHOLDER_PREFIX):
        return "an unexpanded placeholder"
    if "\0" in value or value.startswith(NAMESPACE_PREFIXES) or not os.path.isabs(value):
        return "not an absolute local path"
    return None


def _parse(data: object) -> McpSettings:
    """The settings in a decoded file. Raises ValueError on any shape it does not know."""
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError("unsupported layout")
    enabled = data.get("enabled", False)
    raw = data.get("folders", [])
    if not isinstance(enabled, bool) or not isinstance(raw, list) or len(raw) > MAX_FOLDERS:
        raise ValueError("bad fields")
    folders: list[Folder] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("bad folder")
        path = item.get("path")
        overwrite = item.get("overwrite", False)
        if not isinstance(path, str) or not isinstance(overwrite, bool):
            raise ValueError("bad folder")
        folders.append(Folder(path=path, overwrite=overwrite))
    return McpSettings(enabled=enabled, folders=tuple(folders))


def load(path: Path | None = None) -> McpSettings:
    """The saved settings. A missing file gives the defaults. An unreadable or malformed file also
    gives the defaults, with one WARNING that never names the file (m2.md rulings 5 and 9)."""
    loaded = load_checked(path)
    return McpSettings() if loaded is None else loaded


def load_checked(path: Path | None = None) -> McpSettings | None:
    """The saved settings, or None when the file exists but cannot be read or is malformed. The
    Preferences page uses the None to say so, and keeps the file until a setting changes."""
    try:  # the data folder can fail (its mkdir), and that must not stop --mcp (R13)
        target = settings_path() if path is None else path
    except (OSError, RuntimeError):
        log.warning("The agent access settings could not be read; the defaults are used.")
        return None
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return McpSettings()
    except (OSError, ValueError, RuntimeError):  # UnicodeDecodeError is a ValueError
        log.warning("The agent access settings could not be read; the defaults are used.")
        return None
    try:
        return _parse(json.loads(text))
    except (ValueError, RecursionError):  # JSONDecodeError; RecursionError is a RuntimeError
        log.warning("The agent access settings are malformed; the defaults are used.")
        return None


def save(settings: McpSettings, path: Path | None = None) -> None:
    """Write ``settings`` with a temporary file in the same folder, then replace the old file, so a
    crash leaves either the old or the new file (m4.md 2.1). Refuses what :func:`load` would
    refuse, so a saved file always loads."""
    if len(settings.folders) > MAX_FOLDERS:
        raise ValueError("too many folders")
    for folder in settings.folders:
        if folder_problem(folder.path) is not None:
            raise ValueError("a folder is not an absolute local path")
    target = settings_path() if path is None else path
    payload = {
        "version": VERSION,
        "enabled": settings.enabled,
        "folders": [{"path": f.path, "overwrite": f.overwrite} for f in settings.folders],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".settings-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(temp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise
