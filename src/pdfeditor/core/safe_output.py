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


def _swap_exclusive(tmp: Path, target: Path) -> None:
    """Move ``tmp`` to ``target`` without ever replacing an existing file.

    The swap is a hard link where the filesystem has them. Where it has none (FAT, exFAT, many
    network shares) the name is first reserved with an exclusive create, which the filesystem
    honours atomically where it supports exclusive create, and the temp file then replaces that
    empty reservation. A file that exists before the swap is never replaced on either path. The
    only gap is between the reservation and the replace: a writer that deletes or replaces the
    empty reservation in that moment can lose its file (design 932, O2)."""
    try:
        os.link(tmp, target)
        return
    except FileExistsError:
        raise
    except OSError:
        pass  # no hard links here: reserve the name instead
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
    try:
        reservation = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        os.replace(tmp, target)
    except OSError:
        _release_reservation(target, reservation)
        raise


def _release_reservation(target: Path, reservation: os.stat_result) -> None:
    """Remove the empty reservation only while it is still the file this call created (same device
    and inode, size 0). Anything else at ``target`` is someone else's and is left alone."""
    with contextlib.suppress(OSError):
        now = os.stat(target)
        same_file = now.st_dev == reservation.st_dev and now.st_ino == reservation.st_ino
        if now.st_size == 0 and same_file:
            target.unlink()


@contextmanager
def replaced_atomically(target: Path, *, exclusive: bool = False) -> Iterator[Path]:
    """Yield a temp path next to ``target``. If the block finishes, write and verify it there:
    the temp file then replaces ``target`` in one step. If the block raises, ``target`` is
    untouched and the temp file is gone.

    ``exclusive`` never replaces an existing file. The swap is a hard link when the filesystem has
    them; otherwise the name is reserved with an exclusive create first (see ``_swap_exclusive``).
    A file that appears after an earlier existence check survives, and ``FileExistsError`` is
    raised for it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        yield tmp
        _flush_to_disk(tmp)  # the swap can replace an existing file: never with unwritten data
        if exclusive:
            _swap_exclusive(tmp, target)
        else:
            os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
