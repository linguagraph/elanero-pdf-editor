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
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pdfeditor import bundle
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
    problem = shape_problem(value)
    if problem is not None or not bundle.is_packaged():
        return problem
    if _under_app_data(value):
        return "inside AppData, which the Microsoft Store version redirects"
    if _contains_app_data(value):
        return "a parent of AppData, which the Microsoft Store version redirects"
    return None


def shape_problem(value: str) -> str | None:
    """The rules every build applies: a plain absolute local path, not a placeholder. A stored value
    that fails only the packaged AppData rule is kept by :func:`save`, and the server skips it."""
    if value.startswith(_PLACEHOLDER_PREFIX):
        return "an unexpanded placeholder"
    if "\0" in value or value.startswith(NAMESPACE_PREFIXES) or not os.path.isabs(value):
        return "not an absolute local path"
    return None


def _forms(path: str) -> set[str]:
    """Both spellings of a folder, normcased: the text as given and the real folder, with junctions,
    symbolic links and 8.3 short names resolved. A junction or ``PROGRA~1`` names the same folder
    without its text, so both are compared (m3.md D52)."""
    return {os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.realpath(path))}


def _app_data_roots() -> list[str]:
    """%LOCALAPPDATA% and %APPDATA%. When one is unset the user profile's default stands in, so the
    check never passes silently for want of a variable."""
    try:
        home = Path.home()
    except RuntimeError:  # no profile to fall back on: only the variables can answer
        home = None
    roots: list[str] = []
    for name, sub in (("LOCALAPPDATA", ("Local",)), ("APPDATA", ("Roaming",))):
        value = os.environ.get(name)
        if value:
            roots.append(value)
        elif home is not None:
            roots.append(str(home.joinpath("AppData", *sub)))
    return roots


def _under_app_data(value: str) -> bool:
    """True when ``value`` lies under %LOCALAPPDATA% or %APPDATA%, by text or by real location. The
    Store build redirects writes there into the package's own folder (core/paths.py
    ``visible_path``), so a file saved there would not appear where the host and the user look
    (m3.md 7.1, D52). %TEMP% lies under %LOCALAPPDATA%, so it is refused with it; whether Windows
    redirects Temp for packaged apps is not verified, and refusing it is the safe side."""
    targets = _forms(value)
    for root in _app_data_roots():
        for root_form in _forms(root):
            if any(Path(target).is_relative_to(root_form) for target in targets):
                return True
    return False


def _contains_app_data(value: str) -> bool:
    """True when ``value`` is a parent of AppData, such as the user profile. Sharing it would let an
    agent write into AppData below it, so it is refused too."""
    targets = _forms(value)
    for root in _app_data_roots():
        for root_form in _forms(root):
            if any(Path(root_form).is_relative_to(target) for target in targets):
                return True
    return False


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
    refuse, so a saved file always loads. A stored folder that is only refused by the packaged
    AppData rule is still written: turning the switch off must always persist, and the server skips
    that folder at start (mcp/stdio.py) with the same rule."""
    if len(settings.folders) > MAX_FOLDERS:
        raise ValueError("too many folders")
    for folder in settings.folders:
        if shape_problem(folder.path) is not None:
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


# -- The activity log viewer (M4.2b, design m4.md 3.3). The writer is pdfeditor.mcp.activity; the
# record format and the file pattern are its (D70), repeated here so the page reads the log without
# importing the MCP package.
ACTIVITY_LIMIT = 1000  # the newest records the dialog shows
ACTIVITY_MAX_AGE = timedelta(days=30)
_ACTIVITY_FILE = re.compile(r"\d{8}T\d{6}-\d+\.jsonl")


@dataclass(frozen=True)
class ActivityRecord:
    """One answered tool call. Only these fields are kept: no argument, text or path (D71)."""

    time: datetime  # UTC, from the line's ``t``
    tool: str
    file: str | None
    result: str
    client: str | None


def activity_dir() -> Path:
    """``data_dir()/mcp/activity``: the folder the ``--mcp`` processes write their logs to."""
    return data_dir() / "mcp" / "activity"


def _record(line: str) -> ActivityRecord | None:
    """The record a line holds, or None for a malformed line or a truncation notice."""
    try:
        data = json.loads(line)
    except ValueError:  # a crash can leave one partial last line (activity.py)
        return None
    if not isinstance(data, dict):
        return None
    stamp, tool, result = data.get("t"), data.get("tool"), data.get("result")
    # The "log_truncated" notice has no tool, so it is dropped here with the malformed lines.
    if not (isinstance(stamp, str) and isinstance(tool, str) and isinstance(result, str)):
        return None
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    file = data.get("file")
    client = data.get("client")
    return ActivityRecord(
        time=moment.astimezone(UTC),
        tool=tool,
        file=file if isinstance(file, str) else None,
        result=result,
        client=client if isinstance(client, str) else None,
    )


def read_activity(
    folder: Path | None = None, *, now: datetime | None = None
) -> list[ActivityRecord]:
    """The newest records across every log file, newest first, at most :data:`ACTIVITY_LIMIT`.

    Records older than 30 days are left out, as the writer's retention (D70) would delete them.
    Malformed lines are skipped; a missing folder gives an empty list. Only files with the writer's
    name pattern are read.
    """
    target = activity_dir() if folder is None else folder
    try:
        names = sorted(p.name for p in target.iterdir() if _ACTIVITY_FILE.fullmatch(p.name))
    except OSError:  # no folder yet: nothing has been logged
        return []
    cutoff = (now or datetime.now(UTC)) - ACTIVITY_MAX_AGE
    records: list[tuple[datetime, str, int, ActivityRecord]] = []
    for name in names:
        try:
            lines = (target / name).read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):  # unreadable or not UTF-8: skip the file, not the others
            continue
        for number, line in enumerate(lines):
            record = _record(line)
            if record is not None and record.time >= cutoff:
                # Name then line number break ties, so a later line in a later file sorts higher.
                records.append((record.time, name, number, record))
    records.sort(key=lambda item: item[:3], reverse=True)
    return [item[3] for item in records[:ACTIVITY_LIMIT]]


def clear_activity(folder: Path | None = None) -> int:
    """Delete every log file of the writer's pattern; return how many could not be deleted (a file
    a running assistant still has open on Windows). Other files in the folder are not touched."""
    target = activity_dir() if folder is None else folder
    failed = 0
    try:
        paths = [p for p in target.iterdir() if _ACTIVITY_FILE.fullmatch(p.name)]
    except OSError:
        return 0
    for path in paths:
        try:
            path.unlink()
        except OSError:
            failed += 1
    return failed
