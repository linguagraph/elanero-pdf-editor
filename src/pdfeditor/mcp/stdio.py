"""The stdio transport: ``Elanero.exe --mcp`` and ``python -m pdfeditor --mcp`` (design m3.md 2.1 to
2.5, D38 to D43). Exit codes: 0 after EOF or a parent's exit, 1 fatal, 2 usage (D42).

Nothing here imports the SDK, the engine or Qt at module level: the SDK is checked for first, and
the engine is imported only after the SDK has claimed stdin and stdout (D38).
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import os
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING

from pdfeditor import mcp_settings
from pdfeditor.core.crash_report import write_crash_report
from pdfeditor.core.engine_lock import install_manual_gc
from pdfeditor.core.paths import data_dir
from pdfeditor.mcp import ServerConfig, build_core
from pdfeditor.mcp.activity import ActivityLog
from pdfeditor.mcp.logs import install_logging
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.mcp_config import check_folder

if TYPE_CHECKING:
    from pdfeditor.mcp.core import McpCore

log = logging.getLogger(__name__)

SHUTDOWN_SECONDS = 10.0  # D43: a close that outlives this is abandoned with exit 1
_EXIT_FATAL = 1
_EXIT_USAGE = 2
_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Elanero.exe --mcp",
        description="Serve the Elanero PDF tools to an MCP host over stdin and stdout.",
        allow_abbrev=False,
    )
    parser.add_argument("--mcp", action="store_true", help=argparse.SUPPRESS)
    for option, help_text in (
        ("--allow-dir", "A folder the server may read and write (repeatable)."),
        ("--allow-overwrite", "A folder where save_as may replace files (repeatable)."),
    ):
        # None, not [], so "given" is visible: a bare option with no values still counts (D68).
        parser.add_argument(
            option, nargs="*", action="extend", default=None, metavar="DIR", help=help_text
        )
    parser.add_argument(
        "--mcp-max-docs", type=int, metavar="N", help="Most documents open at once (default 8)."
    )
    parser.add_argument(
        "--mcp-idle-minutes",
        type=float,
        metavar="M",
        help="Idle minutes before a clean document is closed (default 30).",
    )
    parser.add_argument("--mcp-watch-parent", action="store_true", help=argparse.SUPPRESS)
    return parser


def _folders(option: str, values: Sequence[str]) -> list[Path] | None:
    """The usable folders among ``values`` (design 2.1), or None on a usage error. Problems are
    named by option, never by value, except a missing folder's last segment."""
    folders: list[Path] = []
    for value in values:
        if value.startswith("${"):  # an unexpanded host placeholder (D40)
            log.warning("%s: an unexpanded placeholder was ignored", option)
        elif (problem := check_folder(value)) is not None:
            log.error("%s: a folder is %s", option, problem)
            return None
        elif not os.path.isdir(value):
            log.warning("%s: folder %r does not exist; skipped", option, Path(value).name)
        else:
            folders.append(Path(value))
    return folders


def _preference_folders() -> tuple[list[Path], list[Path], bool]:
    """The folders Preferences shares, and whether agent access is on (D68). A folder that fails
    the rules, or is missing now (a disconnected drive, say), is skipped with a WARNING that names
    only the rule; the settings file keeps it."""
    settings = mcp_settings.load()
    if not settings.enabled:
        log.warning("Agent access is off in Preferences; every path tool will refuse its path.")
        return [], [], False
    allowed: list[Path] = []
    overwrite: list[Path] = []
    for folder in settings.folders:
        problem = mcp_settings.folder_problem(folder.path)
        if problem is None and not os.path.isdir(folder.path):
            problem = "the folder does not exist"
        if problem is not None:
            log.warning("A folder in Preferences was skipped: %s.", problem)
            continue
        allowed.append(Path(folder.path))
        if folder.overwrite:
            overwrite.append(Path(folder.path))
    return allowed, overwrite, True


def _config(options: argparse.Namespace) -> ServerConfig | None:
    """The server's configuration from the options, or None on a usage error. Command-line folders
    win wholesale; without any, the Preferences folders apply when the switch is on (D68)."""
    given = options.allow_dir is not None or options.allow_overwrite is not None
    if given:
        allowed = _folders("--allow-dir", options.allow_dir or [])
        overwrite = _folders("--allow-overwrite", options.allow_overwrite or [])
        if allowed is None or overwrite is None:
            return None
    else:
        allowed, overwrite, switched_on = _preference_folders()
    # An overwrite folder is also allowed, so the host need not name it twice (D40).
    allowed = list(dict.fromkeys([*allowed, *overwrite]))
    if not allowed and (given or switched_on):
        log.warning("No allowed folder: every path tool will refuse its path.")
    defaults = ServerConfig()
    max_docs = options.mcp_max_docs if options.mcp_max_docs is not None else defaults.max_docs
    idle = options.mcp_idle_minutes
    idle_seconds = defaults.idle_seconds if idle is None else idle * 60
    return ServerConfig(
        allowed_dirs=tuple(allowed),
        overwrite_dirs=tuple(overwrite),
        max_docs=max_docs,
        idle_seconds=idle_seconds,
    )


def _overdue(core: McpCore) -> None:
    log.error(
        "The server did not finish shutting down within %d s; exiting. Running tool: %s",
        SHUTDOWN_SECONDS,
        core.running_tool() or "none",
    )
    os._exit(_EXIT_FATAL)


def _close(core: McpCore) -> None:
    """Close the core, but no longer than the deadline (D43). A running action cannot be
    interrupted, so the deadline is the only way out of a stuck close."""
    timer = threading.Timer(SHUTDOWN_SECONDS, _overdue, args=(core,))
    timer.daemon = True
    timer.start()
    try:
        core.close()
    finally:
        timer.cancel()


def _excepthook(
    exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
) -> None:
    """Log and write the crash report, with no Qt dialog: the wire is the only user (D41)."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc, tb)
        return
    log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))
    try:
        log.critical("A crash report was saved to %s", write_crash_report(exc_type, exc, tb))
    except OSError:
        log.exception("The crash report could not be written")


def main(args: Sequence[str]) -> int:
    """Run the stdio server with ``args`` (the command line after the executable's name)."""
    options = _parser().parse_args(list(args))  # a usage error exits 2 on stderr (argparse)
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)  # stderr only: stdout is the wire (D41)
    handler.setFormatter(logging.Formatter(_FORMAT))
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    config = _config(options)
    if config is None:
        return _EXIT_USAGE
    try:
        policy = FilePolicy(config.allowed_dirs, config.overwrite_dirs)
    except (OSError, ValueError):
        log.error("An allowed folder could not be opened; check the --allow options.")
        return _EXIT_USAGE
    install_logging(policy)
    sys.excepthook = _excepthook
    install_manual_gc()

    try:
        import mcp  # noqa: F401 - the SDK is the one thing the stdio server cannot run without
    except ImportError:
        sys.stderr.write('The MCP server needs the mcp extra: pip install "pdfeditor[mcp]"\n')
        return _EXIT_FATAL

    from pdfeditor.mcp import parent_watch

    if parent_watch.is_one_file_child():  # one line on stderr only (m3.md 11.1, D86)
        log.warning(
            "Running from the one-file build, which is not supported for agent access; see the "
            "guide, 'Which copy of Elanero to use'."
        )
    cores: list[McpCore] = []

    def parent_gone() -> None:  # on the watcher thread, or at once when the parent is gone
        log.info("The parent process ended; shutting down.")
        for core in cores:
            _close(core)
        os._exit(0)  # the host's pipes may stay open, so the process is ended here (D39)

    parent_watch.arm(parent_gone, forced=options.mcp_watch_parent)
    # The activity log is on for every --mcp process (D70). A folder that cannot be used turns it
    # off with one WARNING; the server still starts (3.2).
    try:
        activity = ActivityLog.start(data_dir() / "mcp" / "activity")
    except OSError:
        log.warning("The activity log could not be set up; it is off for this run.")
    else:
        config = dataclasses.replace(config, activity=activity)

    def make_core() -> McpCore:  # after the SDK's claim, so the engine cannot write to the wire
        core = build_core(config)
        cores.append(core)
        return core

    import anyio

    from pdfeditor.mcp import sdk

    anyio.run(sdk.run_stdio, make_core, _close, SHUTDOWN_SECONDS)
    return 0
