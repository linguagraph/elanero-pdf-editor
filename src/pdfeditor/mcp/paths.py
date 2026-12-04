"""The file policy: which paths the server may read and write (design m1.md 2.8, D12).

Folders are fixed at start-up (:class:`~pdfeditor.mcp.core.ServerConfig`); no tool can add or widen
them. A path is refused before the engine sees it when it is relative, leaves its folder, names a
device, a UNC share or a stream, or passes through a symbolic link or a junction. A refusal carries
a fixed ``reason`` token and never the path itself.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pdfeditor.mcp.errors import ToolError

MAX_PATH_CHARS = 1024
_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\", "\\??\\")
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)
_BAD_CHARS = re.compile(r'[<>"|?*\x00-\x1f]')
_SHORT_NAME = re.compile(r"~\d")  # a Windows 8.3 alias such as PROGRA~1


def _refuse(reason: str) -> ToolError:
    return ToolError("PATH_NOT_ALLOWED", reason)


def _inside(key: str, folder: str) -> bool:
    """Whether ``key`` is ``folder`` or lies below it. Both are already normcased."""
    return key == folder or key.startswith(folder.rstrip(os.sep) + os.sep)


def _is_junction(path: str) -> bool:
    # os.path.isjunction exists from Python 3.12 on Windows; getattr keeps mypy quiet elsewhere.
    return bool(getattr(os.path, "isjunction", lambda _path: False)(path))


def _checked_text(raw: object) -> str:
    """The lexical checks: everything decidable from the text alone (design 2.8, reasons)."""
    if not isinstance(raw, str) or not raw:
        raise ToolError("INVALID_ARGS", "path")
    if len(raw) > MAX_PATH_CHARS:
        raise _refuse("too_long")
    if "\x00" in raw:
        raise _refuse("invalid_char")
    if raw.startswith(_DEVICE_PREFIXES):
        raise _refuse("device")
    if raw.startswith(("\\\\", "//")):
        raise _refuse("unc")
    _, tail = os.path.splitdrive(raw)
    if ":" in tail:
        raise _refuse("stream")
    if not os.path.isabs(raw):
        raise _refuse("relative")
    for part in tail.replace("\\", "/").split("/"):
        if part == "":
            continue
        if part == "..":
            raise _refuse("outside")
        if part == "." or part.rstrip(" .") != part:
            raise _refuse("bad_name")
        if _BAD_CHARS.search(part):
            raise _refuse("invalid_char")
        if part.split(".")[0].upper() in _RESERVED_NAMES:
            raise _refuse("reserved_name")
        if os.name == "nt" and _SHORT_NAME.search(part):
            raise _refuse("short_name")
    return os.path.normpath(raw)


@dataclass(frozen=True, slots=True)
class _Root:
    """An allowed folder: how the host configured it, and where it really is."""

    given: str  # normcased absolute path, as configured
    real: str  # normcased, with links and junctions resolved

    @classmethod
    def of(cls, folder: Path) -> _Root:
        text = str(folder)
        if text.startswith(("\\\\", "//")):
            raise ValueError("UNC folders are not allowed")
        real = os.path.realpath(folder, strict=True)
        if not os.path.isdir(real):
            raise ValueError("an allowed folder must be a directory")
        return cls(os.path.normcase(os.path.abspath(text)), os.path.normcase(real))


@dataclass(frozen=True, slots=True)
class WriteTarget:
    path: Path  # resolved: the real folder plus the file name
    exists: bool  # True only when the folder allows replacing files (D1)


class FilePolicy:
    """Resolves the paths tools receive. Stateless apart from the folders it was built with."""

    def __init__(self, allowed: Sequence[Path], overwrite: Sequence[Path]) -> None:
        self._roots = tuple(_Root.of(folder) for folder in allowed)
        self._overwrite = tuple(_Root.of(folder) for folder in overwrite)
        for folder in self._overwrite:  # each overwrite folder must be an allowed folder too
            if not any(_inside(folder.real, root.real) for root in self._roots):
                raise ValueError("an overwrite folder must also be an allowed folder")

    def folder_texts(self) -> tuple[tuple[int, str], ...]:
        """(index, normcased path) for every allowed folder, for the log filter (logs.py)."""
        return tuple(
            (index, text)
            for index, root in enumerate(self._roots)
            for text in dict.fromkeys((root.given, root.real))
        )

    def resolve_read(self, raw: object, *, suffixes: tuple[str, ...] | None = (".pdf",)) -> Path:
        """An existing file inside an allowed folder, with its links resolved."""
        root, text = self._locate(raw, suffixes)
        real = os.path.realpath(text)
        if not _inside(os.path.normcase(real), root.real):
            raise _refuse("outside")
        if not os.path.isfile(real):
            raise ToolError("OPEN_FAILED", "missing")
        return Path(real)

    def recheck_opened(self, source: Path) -> None:
        """After the engine opened ``source``: it must still resolve to itself, inside an allowed
        folder, with no link on the way. A link swapped in after the check is refused (design m1.md
        2.8, the realpath fallback of the post-open recheck)."""
        key = os.path.normcase(str(source))
        real = os.path.normcase(os.path.realpath(source))
        if real != key:
            raise _refuse("link")
        for root in self._roots:
            if _inside(real, root.real):
                _refuse_links(root.real, real)
                return
        raise _refuse("outside")

    def read_bytes(self, raw: object, *, max_bytes: int) -> bytes:
        """The bytes of a file inside an allowed folder, at most ``max_bytes`` (see read_file)."""
        return self.read_file(raw, max_bytes=max_bytes)[1]

    def read_file(
        self, raw: object, *, max_bytes: int, suffixes: tuple[str, ...] | None = None
    ) -> tuple[Path, bytes]:
        """The resolved path and the bytes of a file inside an allowed folder, at most
        ``max_bytes``. The size is checked again after opening, so a file that grows between the
        check and the read is still refused. Any suffix is accepted unless ``suffixes`` is given:
        an image or an XFDF file is an action's input too, and the action checks its format."""
        path = self.resolve_read(raw, suffixes=suffixes)
        if path.stat().st_size > max_bytes:
            raise ToolError("FILE_TOO_LARGE")
        with path.open("rb") as handle:
            if os.fstat(handle.fileno()).st_size > max_bytes:
                raise ToolError("FILE_TOO_LARGE")
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ToolError("FILE_TOO_LARGE")
        return path, data

    def resolve_write(self, raw: object, *, suffixes: tuple[str, ...]) -> WriteTarget:
        """A file to create, or to replace when its folder is an overwrite folder."""
        root, text = self._locate(raw, suffixes)
        parent = os.path.realpath(os.path.dirname(text))
        if not os.path.isdir(parent):
            raise _refuse("missing_parent")
        if not _inside(os.path.normcase(parent), root.real):
            raise _refuse("outside")
        target = Path(parent) / os.path.basename(text)
        if not os.path.lexists(target):
            return WriteTarget(target, exists=False)
        if not self._overwritable(parent):
            raise ToolError("TARGET_EXISTS")
        return WriteTarget(target, exists=True)

    def resolve_dir(self, raw: object) -> Path:
        """An existing folder inside an allowed folder (split and page image outputs)."""
        root, text = self._locate(raw, None)
        real = os.path.realpath(text)
        if not _inside(os.path.normcase(real), root.real):
            raise _refuse("outside")
        if not os.path.isdir(real):
            raise ToolError("INVALID_ARGS", "not_dir")
        return Path(real)

    def may_overwrite(self, path: Path) -> bool:
        """Whether the folder of ``path`` is an overwrite folder (save over the source, D1)."""
        return self._overwritable(os.path.realpath(path.parent))

    def _overwritable(self, folder: str) -> bool:
        key = os.path.normcase(folder)
        return any(_inside(key, root.real) for root in self._overwrite)

    def _locate(self, raw: object, suffixes: tuple[str, ...] | None) -> tuple[_Root, str]:
        """The allowed folder that holds ``raw``, with no link on the way down to it."""
        if not self._roots:
            raise _refuse("no_allowed_folders")
        text = _checked_text(raw)
        if suffixes is not None and Path(text).suffix.lower() not in suffixes:
            raise ToolError("INVALID_ARGS", "suffix")
        key = os.path.normcase(text)
        for root in self._roots:
            for base in (root.given, root.real):
                if _inside(key, base):
                    _refuse_links(base, key)
                    return root, text
        raise _refuse("outside")


def _refuse_links(base: str, key: str) -> None:
    """Refuse a symbolic link or junction between ``base`` and ``key``. The folder itself may be
    one (the host chose it); anything below it may not, so a link cannot lead out."""
    current = base
    for part in filter(None, key[len(base) :].split(os.sep)):
        current = os.path.join(current, part)
        if os.path.islink(current) or _is_junction(current):
            raise _refuse("link")
