"""Agent skills for the MCP server (design m2.md 3.2, D60 to D63).

A skill is a folder of Markdown under ``data/skills/<name>``, served at ``skill://elanero/<name>/``.
The catalogue is read once, when the server is built, and every byte is kept in memory (D60), so
nothing here touches the disk afterwards. A URI is only ever a dictionary key, never a path, so a
traversal such as ``..`` or a backslash can only miss.

Plain Python, with no SDK, no Qt and no PyMuPDF: the protocol binding in ``sdk.py`` (M2.3) is the
only caller that speaks the wire format.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdfeditor.mcp import cursor
from pdfeditor.mcp.errors import INVALID_PARAMS, ProtocolFault

log = logging.getLogger(__name__)

SKILL_ROOT = "skill://elanero"
ENTRY_SKILL = "pdf-basics"  # the skill the instructions point to (D64)
SKILL_FILE = "SKILL.md"
MARKDOWN = "text/markdown"
DIRECTORY = "inode/directory"
MAX_FILES = 512  # per skill, SEP-2640
MAX_BYTES = 16 << 20  # per skill, SEP-2640
SKILLS_PER_PAGE = 50
CHILDREN_PER_PAGE = 100
_LIST_METHOD = "skills/list"
_DIRECTORY_METHOD = "resources/directory/read"
# A plain name: one folder or file name, no dots at the start, no separators.
_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


@dataclass(frozen=True, slots=True)
class File:
    """One file a skill serves: its exact bytes. The digest is taken over those bytes."""

    uri: str
    data: bytes
    mime_type: str

    @property
    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.data).hexdigest()

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True, slots=True)
class Child:
    """A direct child of a directory resource."""

    uri: str
    name: str
    mime_type: str

    def to_wire(self) -> dict[str, str]:
        return {"uri": self.uri, "name": self.name, "mimeType": self.mime_type}


@dataclass(frozen=True, slots=True)
class SkillEntry:
    """A skill as ``skills/list`` reports it. ``uri`` is the skill's ``SKILL.md``."""

    uri: str
    frontmatter: Mapping[str, Any]
    resources: tuple[File, ...]

    def to_wire(self) -> dict[str, Any]:
        resources = [
            {"uri": item.uri, "digest": item.digest, "size": item.size} for item in self.resources
        ]
        return {"uri": self.uri, "frontmatter": dict(self.frontmatter), "resources": resources}


class _Refused(Exception):
    """A skill that fails a check. The reason is a fixed phrase, never a file name."""


@dataclass(frozen=True, slots=True)
class _Loaded:
    entry: SkillEntry
    files: tuple[File, ...]
    dirs: tuple[str, ...]


class SkillCatalogue:
    """The loaded skills. Build it with :meth:`load`; it is immutable afterwards."""

    def __init__(
        self,
        skills: tuple[SkillEntry, ...],
        files: Mapping[str, File],
        dirs: Mapping[str, tuple[Child, ...]],
    ) -> None:
        self._skills = skills
        self._by_uri = {entry.uri: entry for entry in skills}
        self._files = dict(files)
        self._dirs = dict(dirs)

    @classmethod
    def empty(cls) -> SkillCatalogue:
        return cls((), {}, {})

    @classmethod
    def load(cls, root: Path, manifest: Path) -> SkillCatalogue:
        """Every skill folder under ``root`` that passes the checks. A folder that fails one is
        left out and logged by name; it is never served truncated (m0.md 6.2)."""
        if not root.is_dir():
            return cls.empty()
        frontmatter = _read_manifest(manifest)
        if frontmatter is None:
            return cls.empty()
        loaded: list[_Loaded] = []
        for folder in sorted(root.iterdir(), key=lambda path: path.name):
            try:
                loaded.append(_load_skill(folder, frontmatter))
            except _Refused as refusal:
                log.warning("agent skill %s is left out: %s", folder.name, refusal)
            except OSError:
                # The message is fixed: the OS error can carry a file name, so it is not logged.
                log.warning("agent skill %s is left out: a file could not be read", folder.name)
        files = {file.uri: file for item in loaded for file in item.files}
        dir_uris = {uri for item in loaded for uri in item.dirs}
        nodes = {file.uri: Child(file.uri, _leaf(file.uri), MARKDOWN) for file in files.values()}
        nodes.update({uri: Child(uri, _leaf(uri), DIRECTORY) for uri in dir_uris})
        dirs: dict[str, tuple[Child, ...]] = {uri: () for uri in dir_uris}
        if loaded:
            dirs[SKILL_ROOT] = ()
        children: dict[str, list[Child]] = {}
        for node in nodes.values():
            children.setdefault(_parent(node.uri), []).append(node)
        for parent, kids in children.items():
            dirs[parent] = tuple(sorted(kids, key=lambda child: child.name))
        skills = tuple(sorted((item.entry for item in loaded), key=lambda entry: entry.uri))
        log.info("loaded %d agent skill(s)", len(skills))
        return cls(skills, files, dirs)

    @property
    def skills(self) -> tuple[SkillEntry, ...]:
        return self._skills

    @property
    def entry_uri(self) -> str | None:
        """The ``SKILL.md`` URI of ``pdf-basics``, or None when that skill did not load (D64)."""
        uri = f"{SKILL_ROOT}/{ENTRY_SKILL}/{SKILL_FILE}"
        return uri if uri in self._by_uri else None

    def list_skills(self, token: str | None) -> tuple[list[SkillEntry], str | None]:
        """One page of ``skills/list``, and the cursor for the next page if there is one."""
        return _page(self._skills, token, SKILLS_PER_PAGE, _LIST_METHOD, None)

    def get(self, uri: str) -> SkillEntry:
        """The entry of a ``SKILL.md`` URI. Any other URI is unknown (3.5)."""
        entry = self._by_uri.get(uri)
        if entry is None:
            raise ProtocolFault(INVALID_PARAMS, "Unknown skill URI.")
        return entry

    def read(self, uri: str) -> tuple[str, str]:
        """The MIME type and the text of a skill file. The text is the exact bytes, decoded."""
        file = self._files.get(uri)
        if file is None:
            raise ProtocolFault(INVALID_PARAMS, "Unknown resource URI.")
        return file.mime_type, file.data.decode("utf-8")

    def directory(self, uri: str, token: str | None) -> tuple[list[Child], str | None]:
        """One page of a directory resource's children (``resources/directory/read``)."""
        children = self._dirs.get(uri)
        if children is None:
            raise ProtocolFault(INVALID_PARAMS, "Not a directory resource.")
        return _page(children, token, CHILDREN_PER_PAGE, _DIRECTORY_METHOD, uri)


def _page[T](
    items: Sequence[T], token: str | None, size: int, method: str, uri: str | None
) -> tuple[list[T], str | None]:
    offset = _offset(token, method, uri)
    end = offset + size
    next_token = cursor.sign(_fields(method, end, uri)) if end < len(items) else None
    return list(items[offset:end]), next_token


def _offset(token: str | None, method: str, uri: str | None) -> int:
    """Where a page starts. A cursor is bound to its method and, for a directory, its URI, so one
    cursor cannot be replayed against another call (D23's signing, as cursor.py does)."""
    if token is None:
        return 0
    payload = cursor.verify(token)
    if payload is None or payload.get("m") != method or payload.get("u") != uri:
        raise ProtocolFault(INVALID_PARAMS, "Invalid cursor.")
    offset = payload.get("o")
    if type(offset) is not int or offset < 0:
        raise ProtocolFault(INVALID_PARAMS, "Invalid cursor.")
    return offset


def _fields(method: str, offset: int, uri: str | None) -> dict[str, object]:
    fields: dict[str, object] = {"m": method, "o": offset}
    if uri is not None:
        fields["u"] = uri
    return fields


def _read_manifest(path: Path) -> dict[str, Any] | None:
    """The parsed manifest; ``{}`` when missing, ``None`` when malformed (the caller then serves
    no skill). A malformed manifest must not raise: that would stop ``build_server`` and take
    every document tool down (m2.md ruling 5). The message never includes the file's content."""
    if not path.is_file():
        log.warning("the skills manifest is missing; no skill will be served")
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        log.error("the skills manifest %s is malformed; no skill will be served", path.name)
        return None
    return data


def _is_link(path: Path) -> bool:
    """A symbolic link or, on Windows, a reparse point such as a directory junction.
    ``is_symlink`` is False for a junction, and ``rglob`` follows one, so it must be refused too.
    The reparse attribute is read directly, so this works on every supported Python."""
    if path.is_symlink():
        return True
    if sys.platform != "win32":
        return False
    attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _load_skill(folder: Path, manifest: Mapping[str, Any]) -> _Loaded:
    name = folder.name
    if _is_link(folder) or not folder.is_dir() or not _PLAIN.fullmatch(name):
        raise _Refused("not a plain folder")
    meta = manifest.get(f"elanero/{name}")
    if not isinstance(meta, dict) or meta.get("name") != name:
        raise _Refused("the manifest has no matching name")
    if not (folder / SKILL_FILE).is_file():
        raise _Refused("no SKILL.md")
    paths = sorted(folder.rglob("*"))
    relative = [path.relative_to(folder) for path in paths]
    if any(_is_link(path) for path in paths):
        raise _Refused("contains a symbolic link or junction")
    if not all(_PLAIN.fullmatch(part) for path in relative for part in path.parts):
        raise _Refused("a name is not plain")
    files = [path for path in paths if path.is_file()]
    if any(path.suffix != ".md" for path in files):
        raise _Refused("contains a file that is not Markdown")
    if len(paths) > MAX_FILES:  # directories count too, so many empty folders are bounded
        raise _Refused("has too many files or folders")
    if sum(path.stat().st_size for path in files) > MAX_BYTES:
        raise _Refused("is too large")
    base = f"{SKILL_ROOT}/{name}"
    try:
        served = tuple(
            File(f"{base}/{path.relative_to(folder).as_posix()}", path.read_bytes(), MARKDOWN)
            for path in sorted(files)
        )
        for file in served:
            file.data.decode("utf-8")
    except UnicodeDecodeError:
        raise _Refused("contains a file that is not UTF-8") from None
    dirs = tuple(f"{base}/{path.relative_to(folder).as_posix()}" for path in paths if path.is_dir())
    entry = SkillEntry(f"{base}/{SKILL_FILE}", dict(meta), served)
    return _Loaded(entry, served, (base, *dirs))


def _parent(uri: str) -> str:
    return uri.rsplit("/", 1)[0]


def _leaf(uri: str) -> str:
    return uri.rsplit("/", 1)[1]
