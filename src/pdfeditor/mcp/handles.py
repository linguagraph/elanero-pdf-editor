"""Open documents, held by opaque handles, with an LRU and idle expiry (design m1.md 2.7).

Only the engine worker calls the table, so it needs no lock of its own. Every engine call a handle
leads to runs under the process-wide ``ENGINE_LOCK`` (the session's ``lock``).
"""

from __future__ import annotations

import logging
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pdfeditor.core.commands import Command
from pdfeditor.core.engine_lock import ENGINE_LOCK
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.registry import DEFAULT_ENGINE, get_engine
from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import FilePolicy
from pdfeditor.model.metadata import EncryptionMethod
from pdfeditor.services.text import TextIndexCache

if TYPE_CHECKING:
    from pdfeditor.mcp import ServerConfig

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 512 << 20
MAX_PAGES = 10_000
# Up to 8 handles are open at once (max_docs), each with its own text cache: 250,000 characters
# each keeps the eight caches near 560 MB together, and a cache miss only costs time (#1004).
MCP_TEXT_CACHE_CHARS = 250_000
_GONE_LIMIT = 256  # closed and expired handles remembered, so the error can say why


@dataclass(slots=True)
class Entry:
    """Page count, flags and title are read from the document when asked, not kept here: an
    edit changes them (design 908-pr903, 2.2)."""

    handle: str
    session: DocumentSession
    source: Path  # resolved, inside an allowed folder
    size: int
    last_used: float
    saved_version: int  # undo_stack.version at open or at the last save (saves come in M1.5)
    text_cache: TextIndexCache  # page text for get_text and search (M1.3a)
    leak_command: Command | None = None  # the apply whose leak report was not clean (M1.7)
    adopted: bool = False  # a session another owner holds (live mode, M4.3b): never swept or closed
    # A whole list a cursor walk reads (outline, attachments), keyed by tool name: the undo version
    # it was read at and its plain rows, never engine objects (design 1025 D10). One per tool, so
    # the memory is bounded to one list of each kind per open document.
    list_cache: dict[str, tuple[int, list[Any]]] = field(default_factory=dict)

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
        victims = self._victims(size)  # chosen now, evicted only once the open has passed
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
            except BaseException:
                document.close()
                raise
        session = DocumentSession(document, engine)
        for victim in victims:
            self._drop_quietly(victim, "expired")
        entry = Entry(
            handle=f"doc_{secrets.token_urlsafe(16)}",
            session=session,
            source=source,
            size=size,
            last_used=self._config.clock(),
            saved_version=session.undo_stack.version,
            text_cache=TextIndexCache(session, max_chars=MCP_TEXT_CACHE_CHARS),
        )
        self._open[entry.handle] = entry
        return entry

    def adopt(self, session: DocumentSession, source: Path, handle: str) -> Entry:
        """Put a session another owner holds (the window's, design m4.md 4.2) under ``handle``.
        The table never sweeps, evicts or closes it, and releasing it leaves the session open."""
        entry = Entry(
            handle=handle,
            session=session,
            source=source,
            size=source.stat().st_size,
            last_used=self._config.clock(),
            saved_version=session.undo_stack.version,
            text_cache=TextIndexCache(session, max_chars=MCP_TEXT_CACHE_CHARS),
            adopted=True,
        )
        self._open[handle] = entry
        return entry

    def release(self, handle: str) -> None:
        """Forget an adopted handle (Stop, M4.3b). Unknown handles are ignored."""
        entry = self._open.get(handle)
        if entry is not None:
            self._drop(entry, "closed")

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
            if entry.adopted:
                continue
            if not entry.unsaved and now - entry.last_used >= self._config.idle_seconds:
                self._drop_quietly(entry, "expired")

    def close_all(self) -> None:
        for entry in list(self._open.values()):
            self._drop_quietly(entry, "closed")

    def _touch(self, entry: Entry) -> Entry:
        entry.last_used = self._config.clock()
        self._open.move_to_end(entry.handle)
        return entry

    def _victims(self, size: int) -> list[Entry]:
        """The least recently used clean documents to evict so that one more of ``size`` bytes
        fits. Nothing is evicted here: the caller drops them after the open succeeds."""
        count = len(self._open)
        used = sum(entry.size for entry in self._open.values())

        def full() -> bool:
            return count >= self._config.max_docs or used + size > self._config.max_total_bytes

        victims: list[Entry] = []
        for entry in self._open.values():
            if not full():
                break
            if not entry.unsaved and not entry.adopted:  # unsaved documents are never evicted
                victims.append(entry)
                count -= 1
                used -= entry.size
        if full():  # only unsaved documents are left to evict
            raise ToolError("TOO_MANY_DOCUMENTS")
        return victims

    def _drop(self, entry: Entry, reason: str) -> None:
        del self._open[entry.handle]
        self._gone[entry.handle] = reason
        while len(self._gone) > _GONE_LIMIT:
            self._gone.popitem(last=False)
        if not entry.adopted:  # the window owns an adopted session and closes it
            entry.session.close()  # takes the engine lock itself

    def _drop_quietly(self, entry: Entry, reason: str) -> None:
        """Drop an entry whose close may fail, where no caller can act on the failure (shutdown,
        eviction, sweep). The log carries the class only: an exception's text can name a path."""
        try:
            self._drop(entry, reason)
        except Exception as exc:
            log.warning("closing %s failed: %s", entry.handle, type(exc).__name__)
