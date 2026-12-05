"""Temp-then-swap for files produced outside the engine (the engine's own save has its own)."""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def _flush_to_disk(path: Path) -> None:
    fd = os.open(path, os.O_RDWR | getattr(os, "O_BINARY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def replaced_atomically(target: Path, *, exclusive: bool = False) -> Iterator[Path]:
    """Yield a temp path next to ``target``. If the block finishes, write and verify it there:
    the temp file then replaces ``target`` in one step. If the block raises, ``target`` is
    untouched and the temp file is gone.

    ``exclusive`` never replaces: the swap is a hard link, which fails with ``FileExistsError`` if
    ``target`` exists by then, so a file that appears after an earlier existence check survives."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        yield tmp
        _flush_to_disk(tmp)  # the swap can replace an existing file: never with unwritten data
        if exclusive:
            os.link(tmp, target)
        else:
            os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
