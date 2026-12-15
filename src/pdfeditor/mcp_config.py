"""Config snippets for MCP hosts: ``Elanero.exe --mcp-config HOST`` (design m3.md 5).

A top-level module outside the layers (m0.md 2.1). It imports the standard library, ``bundle``
(how this copy was installed) and the agent-access folder rules, and nothing that needs Qt, the
engine or the SDK, so Preferences can build the same snippet (M4.1) and the windowed exe can print
it with no console attached.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import struct
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO, NoReturn, TextIO

from pdfeditor import bundle, mcp_settings

log = logging.getLogger(__name__)

HOSTS = ("claude-desktop", "claude-code", "vscode")
SERVER_NAME = "elanero"
_EXIT_OK = 0
_EXIT_FAILED = 1
_EXIT_USAGE = 2
_ATTACH_PARENT_PROCESS = 0xFFFFFFFF  # the DWORD -1 of AttachConsole
_STORE_ALIAS = Path("Microsoft") / "WindowsApps" / "Elanero.exe"  # under %LOCALAPPDATA% (D50)


class _UsageError(Exception):
    """A bad option or folder; the message names the option, never a folder's full path."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message)


def _parser() -> _Parser:
    parser = _Parser(
        prog="Elanero.exe --mcp-config", description="Print an MCP host's config.", add_help=False
    )
    parser.add_argument("--mcp-config", required=True, choices=HOSTS, metavar="HOST")
    for option in ("--allow-dir", "--allow-overwrite"):
        # None, not [], so "given" is visible: a bare option means the Documents default (2.1).
        parser.add_argument(option, nargs="*", action="extend", default=None, metavar="DIR")
    return parser


def check_folder(value: str) -> str | None:
    """Why ``value`` cannot be a folder the server may use, or None (design m3.md 2.1). Shared by
    ``--mcp-config`` and the server's own ``--allow`` options, so both refuse the same values."""
    return mcp_settings.folder_problem(value)


# FOLDERID_Documents, {FDD39AD0-238F-46AF-ADB4-6C85480369C7}, as the 16 bytes of a GUID.
_DOCUMENTS_ID = struct.pack(
    "<IHH8B", 0xFDD39AD0, 0x238F, 0x46AF, 0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7
)


def _documents_folder() -> Path:
    """The user's Documents folder (D50), or ``~/Documents`` when the shell cannot say."""
    if sys.platform != "win32":
        return Path.home() / "Documents"
    out = ctypes.c_wchar_p()
    result = ctypes.windll.shell32.SHGetKnownFolderPath(
        ctypes.byref(ctypes.create_string_buffer(_DOCUMENTS_ID, 16)), 0, None, ctypes.byref(out)
    )
    if result != 0 or not out.value:
        return Path.home() / "Documents"
    try:
        return Path(out.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def _one_file(exe: Path) -> bool:
    """True for PyInstaller's one-file build: its unpacked folder is not beside the exe (D53)."""
    unpacked = getattr(sys, "_MEIPASS", None)
    if unpacked is None:
        return False
    return not Path(unpacked).resolve().is_relative_to(exe.resolve().parent)


_ONE_FILE_NOTICE = (
    "This is the portable one-file Elanero.exe, which is not supported for agent access: it takes "
    "about 5 s to start for each connection and can leave about 240 MB in %TEMP% when a host stops "
    "it. Use the installed Elanero (installer or Microsoft Store) or the Claude Desktop bundle."
)


def one_file_notice() -> str | None:
    """The note for the one-file build, which is not supported for agent access (D86), or None.

    Shown wherever a user takes the config: the log of ``--mcp-config`` and Preferences."""
    if not bundle.is_frozen() or bundle.channel() != "Portable":
        return None
    if not _one_file(Path(sys.executable)):
        return None
    return _ONE_FILE_NOTICE


def _launch() -> tuple[str, list[str]]:
    """The command a host runs and the arguments that come before ``--mcp`` (design 5.2, D50).

    The Store copy uses its execution alias, because the install folder is versioned; a source
    run uses ``python.exe`` (not ``pythonw``) with ``-m pdfeditor``."""
    if not bundle.is_frozen():
        return sys.executable, ["-m", "pdfeditor"]
    exe = Path(sys.executable)
    channel = bundle.channel()
    if channel == "Microsoft Store":
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        alias = Path(local) / _STORE_ALIAS
        if not alias.exists():
            log.warning(
                "The Elanero execution alias is missing; turn it on under Settings > Apps > "
                "Advanced app settings > App execution aliases, or the config will not start."
            )
        return str(alias), []
    notice = one_file_notice()
    if notice is not None:
        log.warning("%s", notice)
    return str(exe), []


def snippet(
    host: str,
    allowed: Sequence[str] = (),
    overwrite: Sequence[str] = (),
    *,
    from_preferences: bool = False,
) -> dict[str, object]:
    """The config object for ``host``, with the folders already checked (design 5.1).

    ``from_preferences`` gives ``--mcp`` alone, so the server follows the Preferences page (D69)
    and the folders are not written into the host's config."""
    if from_preferences:
        allowed, overwrite = (), ()
    command, prefix = _launch()
    args = [*prefix, "--mcp"]
    for folder in allowed:
        args += ["--allow-dir", folder]
    for folder in overwrite:  # an overwrite folder is also allowed; the server adds it (D40)
        args += ["--allow-overwrite", folder]
    if host == "claude-desktop":
        return {"mcpServers": {SERVER_NAME: {"command": command, "args": args}}}
    if host == "claude-code":
        entry = {"type": "stdio", "command": command, "args": args, "env": {}}
        return {"mcpServers": {SERVER_NAME: entry}}
    if host == "vscode":
        return {"servers": {SERVER_NAME: {"type": "stdio", "command": command, "args": args}}}
    raise ValueError(f"unknown host {host!r}")


def _checked(option: str, values: Sequence[str]) -> list[str]:
    """The folders among ``values`` that pass the rules (2.1). A missing folder is kept with a
    warning: the drive may be connected later, and the server skips it until then."""
    folders: list[str] = []
    for value in values:
        problem = check_folder(value)
        if problem is not None:
            raise _UsageError(f"{option}: a folder is {problem}")
        if not os.path.isdir(value):
            log.warning("%s: folder %r does not exist yet", option, Path(value).name)
        folders.append(value)
    return folders


def _attach_parent_console() -> bool:
    """Attach to the console that started this process, for a windowed exe run from a shell."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.kernel32.AttachConsole(_ATTACH_PARENT_PROCESS))
    except OSError:
        return False


def _open_console() -> BinaryIO | None:
    """The parent's console output (``CONOUT$``) once attached, or None (design 5.3)."""
    if not _attach_parent_console():
        return None
    try:
        fd = os.open("CONOUT$", os.O_WRONLY | getattr(os, "O_BINARY", 0))
        return os.fdopen(fd, "wb")
    except OSError:
        return None


class _Output:
    """The run's two destinations: a stream when it exists, else the parent's console (5.3).

    The console is attached only when a stream is missing or refuses a write. Output is written
    as UTF-8, so a non-ASCII folder name survives any console code page."""

    def __init__(self) -> None:
        self._console: BinaryIO | None = None
        self._tried = False

    def _console_file(self) -> BinaryIO | None:
        if not self._tried:
            self._tried = True
            self._console = _open_console()
        return self._console

    def write(self, stream: TextIO | None, data: bytes) -> bool:
        if stream is not None:
            try:
                buffer = getattr(stream, "buffer", None)
                if buffer is not None:
                    buffer.write(data)
                    buffer.flush()
                else:
                    stream.write(data.decode("utf-8"))
                    stream.flush()
                return True
            except (OSError, ValueError):
                pass  # a broken or closed stream: the console is the next choice
        target = self._console_file()
        if target is None:
            return False
        try:
            target.write(data)
            target.flush()
        except OSError:
            return False
        return True

    def close(self) -> None:
        if self._console is not None:
            self._console.close()


class _Collect(logging.Handler):
    """Keeps this run's warnings and errors, to print once the output destinations are known."""

    def __init__(self, lines: list[str]) -> None:
        super().__init__(logging.WARNING)
        self._lines = lines

    def emit(self, record: logging.LogRecord) -> None:
        self._lines.append(record.getMessage())


def _run(args: Sequence[str]) -> tuple[int, str | None]:
    """The exit code and the JSON text (None when the run failed before printing it)."""
    try:
        options = _parser().parse_args(list(args))
        if options.allow_dir:
            allowed = _checked("--allow-dir", options.allow_dir)
        else:
            documents = _documents_folder()
            log.warning(
                "No --allow-dir was given, so Elanero may use your Documents folder: %s",
                documents,
            )
            allowed = _checked("--allow-dir", [str(documents)])  # the same rules as a given folder
        overwrite = _checked("--allow-overwrite", options.allow_overwrite or [])
    except _UsageError as error:
        log.error("%s", error)
        return _EXIT_USAGE, None
    text = json.dumps(snippet(options.mcp_config, allowed, overwrite), indent=2, ensure_ascii=False)
    return _EXIT_OK, text + "\n"


def main(args: Sequence[str]) -> int:
    """Print the config for ``--mcp-config HOST`` (``args`` is the command line after the exe).

    Warnings and errors go to stderr, and the JSON to stdout; a missing stream is replaced by the
    parent's console. When a needed destination is missing too, nothing is printed and the exit
    code is 1 (design 5.3)."""
    lines: list[str] = []
    collector = _Collect(lines)
    log.addHandler(collector)
    try:
        code, text = _run(args)
    finally:
        log.removeHandler(collector)
    output = _Output()
    try:
        if lines:
            notes = "".join(f"{line}\n" for line in lines).encode("utf-8")
            if not output.write(sys.stderr, notes):
                return _EXIT_FAILED
        if text is not None and not output.write(sys.stdout, text.encode("utf-8")):
            return _EXIT_FAILED
        return code
    finally:
        output.close()
