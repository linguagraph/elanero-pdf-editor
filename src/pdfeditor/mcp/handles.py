"""Open documents, held by opaque handles, with an LRU and idle expiry (design m1.md 2.7).

Only the engine worker calls the table, so it needs no lock of its own. Every engine call a handle
leads to runs under the process-wide ``ENGINE_LOCK`` (the session's ``lock``).
"""

from __future__ import annotations

import secrets
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pdfeditor.core.commands import Command
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.model.metadata import DocumentInfo, EncryptionMethod
from pdfeditor.services.text import TextIndexCache

if TYPE_CHECKING:
    from pdfeditor.mcp import ServerConfig

MAX_FILE_BYTES = 512 << 20
MAX_PAGES = 10_000
_GONE_LIMIT = 256  # closed and expired handles remembered, so the error can say why


@dataclass(slots=True)
class Entry:
    handle: str
    session: DocumentSession
    source: Path  # resolved, inside an allowed folder
    size: int
    info: DocumentInfo
    title: str
    last_used: float
    saved_version: int  # undo_stack.version at open or at the last save (saves come in M1.5)
    text_cache: TextIndexCache  # page text for get_text and search (M1.3a)
    leak_command: Command | None = None  # the apply whose leak report was not clean (M1.7)

    @property
    def unsaved(self) -> bool:
        return self.session.undo_stack.version != self.saved_version


class HandleTable:
    def __init__(self, config: ServerConfig, policy: FilePolicy) -> None:
        self._config = config
        self._policy = policy
        self._open: OrderedDict[str, Entry] = OrderedDict()  # least recently used first
        self._gone: OrderedDict[str, str] = OrderedDict()  # handle -> "closed" | "expired"

    def entries(self) -> list[Entry]:
        return list(self._open.values())

    def open(self, raw: object) -> Entry:
        """Open the file at ``raw``. A file that is already open keeps its handle."""
        source = self._policy.resolve_read(raw)
        for entry in self._open.values():
            if entry.source == source:
                return self._touch(entry)
        size = source.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ToolError("FILE_TOO_LARGE")
        self._make_room(size)
        engine = get_engine(DEFAULT_ENGINE)
        with ENGINE_LOCK:
            document = engine.open(source, None)  # no password: encrypted files fail (D21)
            try:
                self._policy.recheck_opened(source)  # a link swapped in since the check (2.8)
                info = document.info()
                if info.encryption is not EncryptionMethod.NONE:
                    raise ToolError("ENCRYPTED_NOT_SUPPORTED")  # owner-only encryption too (D21)
                if info.page_count > MAX_PAGES:
                    raise ToolError("TOO_MANY_PAGES")
                title = document.metadata().title
            except BaseException:
                document.close()
                raise
        session = DocumentSession(document, engine)
        entry = Entry(
            handle=f"doc_{secrets.token_urlsafe(16)}",
            session=session,
            source=source,
            size=size,
            info=info,
            title=title,
            last_used=self._config.clock(),
            saved_version=session.undo_stack.version,
            text_cache=TextIndexCache(session),
        )
        self._open[entry.handle] = entry
        return entry

    def get(self, handle: str) -> Entry:
        entry = self._open.get(handle)
        if entry is None:
            raise ToolError("UNKNOWN_HANDLE", self._gone.get(handle, "unknown"))
        return self._touch(entry)

    def close(self, handle: str, *, discard: bool) -> None:
        entry = self.get(handle)
        if entry.unsaved and not discard:
            raise ToolError("UNSAVED_CHANGES")
        self._drop(entry, "closed")

    def sweep(self) -> None:
        """Close clean documents idle for ``idle_seconds``. Runs before every call."""
        now = self._config.clock()
        for entry in list(self._open.values()):
            if not entry.unsaved and now - entry.last_used >= self._config.idle_seconds:
                self._drop(entry, "expired")

    def close_all(self) -> None:
        for entry in list(self._open.values()):
            self._drop(entry, "closed")

    def _touch(self, entry: Entry) -> Entry:
        entry.last_used = self._config.clock()
        self._open.move_to_end(entry.handle)
        return entry

    def _make_room(self, size: int) -> None:
        """Evict least recently used clean documents until one more of ``size`` bytes fits."""

        def full() -> bool:
            used = sum(entry.size for entry in self._open.values())
            return (
                len(self._open) >= self._config.max_docs
                or used + size > self._config.max_total_bytes
            )

        while full():
            victim = next((entry for entry in self._open.values() if not entry.unsaved), None)
            if victim is None:  # only unsaved documents are open: never evict those
                raise ToolError("TOO_MANY_DOCUMENTS")
            self._drop(victim, "expired")

    def _drop(self, entry: Entry, reason: str) -> None:
        del self._open[entry.handle]
        self._gone[entry.handle] = reason
        while len(self._gone) > _GONE_LIMIT:
            self._gone.popitem(last=False)
        entry.session.close()  # takes the engine lock itself
