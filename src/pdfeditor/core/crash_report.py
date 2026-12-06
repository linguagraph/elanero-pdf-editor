"""The crash report the desktop app and the stdio server write when something goes unhandled.

It lives below the front ends (no Qt), so ``pdfeditor.mcp`` can use it without importing
``pdfeditor.app``, whose imports reach the UI (design m3.md 2.3 step 3).
"""

from __future__ import annotations

import sys
import traceback
from datetime import datetime
from pathlib import Path
from types import TracebackType

from pdfeditor import __version__
from pdfeditor.core.paths import APP_NAME, data_dir


def write_crash_report(
    exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
) -> Path:
    crash_dir = data_dir() / "crashes"
    crash_dir.mkdir(parents=True, exist_ok=True)
    path = crash_dir / f"crash-{datetime.now():%Y%m%d-%H%M%S}.txt"
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    path.write_text(f"{APP_NAME} {__version__}\nPython {sys.version}\n\n{text}", encoding="utf-8")
    return path
