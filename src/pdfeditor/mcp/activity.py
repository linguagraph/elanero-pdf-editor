"""The activity log: one JSON Lines file per server process (design m4.md 3.1, 3.2; D70, D71).

Each line records one ``tools/call`` answered by ``--mcp``: the tool, the file name, the result
code, the duration, whether it was live and the host's name. No argument is ever written, so no
text of a document, a search or a path reaches the file (D71).

Each process writes its own file, so no cross-process lock is needed. Lines are only ever appended,
and a whole-file change (retention) deletes files; nothing rewrites a file. A crash mid-line leaves
one malformed last line, which the viewer skips; earlier lines are never touched.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 1 << 20  # a file stops here with one "log_truncated" line (D70)
MAX_TOTAL_BYTES = 5 << 20  # the folder is kept under this at start-up
MAX_AGE_SECONDS = 30 * 24 * 3600
_NOTICE_RESERVE = 256  # room kept free for the truncation line, which is always shorter
_CLIENT_LIMIT = 64
_NOT_NAME_CHARS = re.compile(r"[^A-Za-z0-9 ._-]")
_FILE_NAME = re.compile(r"\d{8}T\d{6}-\d+\.jsonl")
# Fixed text only: an OS error can name a path, so it is never logged.
_OFF_MESSAGE = "The activity log could not be written; it is off for this run."


def clean_client(name: str | None) -> str | None:
    """The host's name as the log keeps it: at most 64 characters of letters, digits, space, dot,
    underscore and dash, with anything else replaced by an underscore (D70, D71)."""
    if not name:
        return None
    return _NOT_NAME_CHARS.sub("_", name)[:_CLIENT_LIMIT] or None


def _utc_ms(seconds: float) -> str:
    moment = datetime.fromtimestamp(seconds, UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{moment.microsecond // 1000:03d}Z"


def prune(folder: Path, now: float) -> None:
    """Delete the log files older than 30 days, then the oldest ones until the folder holds less
    than 5 MB. Only names of this log's pattern are touched, so a foreign file is never deleted."""
    files: list[tuple[float, int, Path]] = []
    for path in folder.iterdir():
        if not _FILE_NAME.fullmatch(path.name) or not path.is_file():
            continue
        try:
            status = path.stat()
        except FileNotFoundError:  # removed by another process since the listing
            continue
        files.append((status.st_mtime, status.st_size, path))
    files.sort()  # oldest first
    kept: list[tuple[float, int, Path]] = []
    for mtime, size, path in files:
        if now - mtime > MAX_AGE_SECONDS:
            path.unlink(missing_ok=True)
        else:
            kept.append((mtime, size, path))
    total = sum(size for _, size, _ in kept)
    for _, size, path in kept:
        if total < MAX_TOTAL_BYTES:
            break
        path.unlink(missing_ok=True)
        total -= size


class ActivityLog:
    """Appends one line per call to this process's file. A failure turns the log off for the
    process and logs one WARNING; it never reaches the caller (m2.md ruling 5)."""

    def __init__(
        self,
        folder: Path,
        *,
        pid: int,
        started: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._clock = clock
        self._path = folder / f"{datetime.fromtimestamp(started, UTC):%Y%m%dT%H%M%S}-{pid}.jsonl"
        self._lock = threading.Lock()  # calls and relayed live calls finish on two threads (4.4)
        self._file: IO[str] | None = None
        self._bytes = 0
        self._truncated = False
        self._off = False

    @classmethod
    def start(cls, folder: Path, *, clock: Callable[[], float] = time.time) -> ActivityLog:
        """The log for this process, after retention has run. A folder that cannot be made or
        pruned gives a log that is off."""
        log_ = cls(folder, pid=os.getpid(), started=clock(), clock=clock)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            prune(folder, clock())
        except OSError:
            log.warning(_OFF_MESSAGE)
            log_._off = True
        return log_

    @property
    def path(self) -> Path:
        """This process's file. It may not exist until the first call is recorded."""
        return self._path

    def record(
        self,
        *,
        tool: str,
        file: str | None,
        result: str,
        ms: int,
        client: str | None,
        live: bool = False,
    ) -> None:
        """Append one line. The caller passes names and codes only; no argument value is a
        parameter here, so none can be written."""
        if self._off:
            return
        entry = {
            "t": _utc_ms(self._clock()),
            "tool": tool,
            "file": file,
            "result": result,
            "ms": ms,
            "live": live,
            "client": client,
        }
        line = json.dumps(entry, separators=(",", ":")) + "\n"
        with self._lock:
            if self._off:
                return
            try:
                self._append(line)
            except OSError:
                self._off = True
                log.warning(_OFF_MESSAGE)

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None

    def _append(self, line: str) -> None:
        if self._truncated:
            return
        if self._file is None:
            self._file = self._path.open("a", encoding="utf-8", newline="\n")
            self._bytes = self._path.stat().st_size
        if self._bytes + len(line) > MAX_FILE_BYTES - _NOTICE_RESERVE:
            self._truncated = True
            line = json.dumps({"t": _utc_ms(self._clock()), "result": "log_truncated"}) + "\n"
        self._file.write(line)
        self._file.flush()
        self._bytes += len(line)
