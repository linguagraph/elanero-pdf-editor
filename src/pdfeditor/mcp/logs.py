"""Keeps file paths out of the server's logs (design m1.md 2.15, D12).

Every path the server touches lies in an allowed folder, and anything else is refused before the
engine sees it. So replacing the allowed folders in each record covers the engine's own warnings
and the text of exceptions, which can name a path. The filter sits on the handlers, because a
filter on a logger misses records from its child loggers.
"""

from __future__ import annotations

import logging
import re
import sys

from pdfeditor.mcp.paths import FilePolicy

_SEPARATORS = re.compile(r"[\\/]+")


def _key(text: str) -> str:
    """Lower case, with each run of separators as one ``/``. A repr doubles every backslash
    (OSError text, ``%r``), so ``C:\\\\x`` and ``C:\\x`` both reduce to ``c:/x``."""
    return _SEPARATORS.sub("/", text).lower()


class AllowedPathFilter(logging.Filter):
    def __init__(self, policy: FilePolicy) -> None:
        super().__init__()
        folders = sorted(policy.folder_texts(), key=lambda item: -len(item[1]))  # longest first
        self._index = {_key(text): index for index, text in folders}
        # Each separator matches a run of backslashes or slashes, single or repr-doubled.
        pattern = "|".join(
            r"[\\/]+".join(re.escape(part) for part in key.split("/")) for key in self._index
        )
        self._pattern = re.compile(pattern, re.IGNORECASE) if folders else None

    def scrub(self, text: str) -> str:
        if self._pattern is None:
            return text
        return self._pattern.sub(lambda m: f"<allowed-{self._index[_key(m.group(0))]}>", text)

    def filter(self, record: logging.LogRecord) -> bool:
        if self._pattern is None:
            return True
        message = self.scrub(record.getMessage())
        if record.exc_info:  # keep the traceback, but scrubbed: its text can name a path
            message += "\n" + self.scrub(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
            record.exc_text = None
        record.msg = message
        record.args = ()
        return True


def install_logging(policy: FilePolicy) -> AllowedPathFilter:
    """Filter the paths out of every handler on the root logger, and keep the session's INFO
    path lines (core/session.py) out of the server's log.

    Call it after ``setup_logging``, which replaces the root handlers and their filter. With no
    root handler, a filtered stderr handler is added: otherwise WARNING records reach
    ``logging.lastResort``, which has no filter. It writes to stderr, never stdout, because the
    stdio transport carries JSON-RPC on stdout.
    """
    path_filter = AllowedPathFilter(policy)
    root = logging.getLogger()
    if not root.handlers:
        fallback = logging.StreamHandler(sys.stderr)
        fallback.setLevel(logging.WARNING)
        fallback.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(fallback)
    for handler in root.handlers:
        handler.addFilter(path_filter)
    logging.getLogger("pdfeditor.core.session").setLevel(logging.WARNING)
    return path_filter
