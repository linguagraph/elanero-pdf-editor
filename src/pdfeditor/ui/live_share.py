"""Live document mode in the window (design m4.md 4.5, 12; M4.3d2, D79): Share with agent, the
status-bar chip with Stop, and the hand-off of the agent's threads to the GUI thread.

The window only shows, asks and stops. The engine, the pipe and the frame loop are in
``pdfeditor.mcp.live``, which ``ui`` never imports: ``pdfeditor.app`` builds a link and passes a
factory to the window, so the layers stay as the import-linter contracts say.
"""

from __future__ import annotations

import itertools
import logging
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol, cast

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from pdfeditor import mcp_settings
from pdfeditor.core.session import DocumentSession
from pdfeditor.ui.dialogs.confirm import ConfirmDialog

log = logging.getLogger(__name__)

CONNECTED = "Agent connected"
EDITING = "Agent is editing…"
SHARE_FAILED = (
    "Sharing with the agent could not start. Another Elanero window may already share one."
)


class LiveHooks(Protocol):
    """What a link reports. Any thread may call these: the serve thread and the host's worker."""

    def call_started(self) -> None: ...

    def call_finished(self) -> None: ...

    def ended(self, reason: str) -> None: ...

    def ask(
        self, tool: str, arguments: Mapping[str, Any], answer: Callable[[bool], None]
    ) -> Callable[[], None]: ...


class LiveLink(Protocol):
    """One shared document. ``start`` raises when the pipe cannot be made; ``stop`` never blocks.
    :class:`pdfeditor.mcp.live.serve.LiveServe` has these."""

    def start(self) -> None: ...

    def stop(self) -> None: ...


LiveFactory = Callable[[DocumentSession, LiveHooks], LiveLink]


class _Bridge(QObject):
    """Carries the link's reports to the GUI thread. Qt queues a signal emitted from another
    thread, so the slots run on the GUI thread; the session dispatcher runs its delivery at once
    on the GUI thread and queues it from any other thread, so the window never runs on a worker."""

    editing_started = Signal()
    editing_finished = Signal()
    share_ended = Signal(str)
    delivery = Signal(object)
    ask_requested = Signal(object)  # (number, tool, arguments, answer) for the GUI thread
    close_requested = Signal(object)  # number: the question's ticket closed

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._gui_thread = threading.get_ident()
        self._numbers = itertools.count(1)
        self.delivery.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def ask(
        self, tool: str, arguments: Mapping[str, Any], answer: Callable[[bool], None]
    ) -> Callable[[], None]:
        """The host's LiveConfirm (any thread, never blocks): the dialog is made on the GUI thread,
        and the returned closer hides it there too."""
        number = next(self._numbers)
        self.ask_requested.emit((number, tool, dict(arguments), answer))
        return lambda: self.close_requested.emit(number)

    # LiveHooks, from any thread
    def call_started(self) -> None:
        self.editing_started.emit()

    def call_finished(self) -> None:
        self.editing_finished.emit()

    def ended(self, reason: str) -> None:
        self.share_ended.emit(reason)

    def deliver(self, run: Callable[[], None]) -> None:
        """The session dispatcher (``DocumentSession.set_dispatcher``)."""
        if threading.get_ident() == self._gui_thread:
            run()
        else:
            self.delivery.emit(run)

    def _run(self, run: Callable[[], None]) -> None:
        run()


class LiveChip(QWidget):
    """The status-bar chip: the sharing state and Stop. Hidden unless a document is shared."""

    stop_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.label = QLabel(self)
        self.stop_button = QToolButton(self)
        self.stop_button.setText("Stop")
        self.stop_button.setToolTip("Stop sharing this document with the agent")
        self.stop_button.setAutoRaise(True)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)
        layout.addWidget(self.stop_button)
        self.hide()

    def text(self) -> str:
        return self.label.text()

    def show_state(self, text: str) -> None:
        self.label.setText(text)
        self.label.setAccessibleName(text)
        self.setAccessibleName(text)
        self.show()


class LiveShare(QObject):
    """The window's live document state: at most one document shared at a time (design 4.1)."""

    changed = Signal()

    def __init__(self, parent: QWidget, factory: LiveFactory | None) -> None:
        super().__init__(parent)
        self._factory = factory
        self._offered = False  # read by refresh_offer, when the File menu opens
        self._link: LiveLink | None = None
        self._session: DocumentSession | None = None
        self._bridge = _Bridge(self)
        self._bridge.editing_started.connect(self._on_editing_started)
        self._bridge.editing_finished.connect(self._on_editing_finished)
        self._bridge.share_ended.connect(self._on_share_ended)
        self._bridge.ask_requested.connect(self._on_ask)
        self._bridge.close_requested.connect(self._on_close_ask)
        self._window: QWidget = parent
        self._asks: dict[int, ConfirmDialog] = {}  # the open questions (M4.4b), GUI thread only
        self.chip = LiveChip(parent)
        self.chip.stop_requested.connect(self.stop)
        self.refresh_offer()

    @property
    def offered(self) -> bool:
        """Whether Share is offered: Windows, the Preferences switch, and the code in this build."""
        return self._offered

    @property
    def active(self) -> bool:
        return self._link is not None

    def refresh_offer(self) -> None:
        """Read the Preferences switch (a small file). Called when the File menu opens, not on
        every window update."""
        self._offered = (
            self._factory is not None and sys.platform == "win32" and mcp_settings.load().enabled
        )

    def can_share(self, session: DocumentSession) -> bool:
        return self.offered and not self.active and session.path is not None

    def is_shared(self, session: DocumentSession) -> bool:
        return self._session is session

    def questions(self) -> list[ConfirmDialog]:
        """The open questions of the agent's calls, oldest first."""
        return list(self._asks.values())

    def share(self, session: DocumentSession) -> str | None:
        """Start sharing ``session``. Returns the message to show when it cannot start, or None."""
        if self._factory is None or self._link is not None:
            return SHARE_FAILED
        try:
            link = self._factory(session, self._bridge)
            link.start()
        except Exception as exc:  # the pipe's messages are fixed text; log the type only
            log.warning("live share did not start (%s)", type(exc).__name__)
            return SHARE_FAILED
        self._link = link
        self._session = session
        session.set_dispatcher(self._bridge.deliver)
        self.chip.show_state(CONNECTED)
        self.changed.emit()
        return None

    def stop(self) -> None:
        """Stop sharing (D80). The link rejects later calls and tells the agent; the window
        forgets the share at once, so the chip hides before the agent hears."""
        link = self._link
        if link is None:
            return
        link.stop()
        self._forget()

    # -- GUI thread -------------------------------------------------------------------------
    def _forget(self) -> None:
        # The dispatcher stays set: a call still running may emit one more event, and it must
        # still be queued to the GUI thread, never run on the worker.
        self._link = None
        self._session = None
        self.chip.hide()
        self.changed.emit()

    def _on_ask(self, payload: object) -> None:
        """A question from the agent (M4.4b): a non-modal dialog, Cancel the default. Yes answers
        the ticket; No, Escape or the close button declines it. The window only asks: the host
        runs the call, and its own ticket decides whether it still may (D99)."""
        number, tool, arguments, answer = _unpack_ask(payload)
        title, text, action = _question(tool, arguments, self._shared_name())
        dialog = ConfirmDialog(title, text, action, self._window)
        dialog.accepted.connect(lambda: answer(True))
        dialog.rejected.connect(lambda: answer(False))
        dialog.finished.connect(lambda _code: self._drop_ask(number))
        self._asks[number] = dialog
        dialog.open()  # not exec(): the agent's calls and the window's own work go on
        dialog.setWindowModality(Qt.WindowModality.NonModal)

    def _shared_name(self) -> str:
        """The shared file's name (never its folder), for the questions that replace it (D81)."""
        # getattr: a session without a path (an unsaved document, or a test fake) must not make the
        # lookup raise, or the question it names is lost in the Qt event loop.
        path = getattr(self._session, "path", None)
        return path.name if path is not None else ""

    def _on_close_ask(self, number: object) -> None:
        """The ticket closed (a cancel, a decline, Stop, the TTL): its dialog hides without an
        answer, so the closed ticket ignores anything later (D99)."""
        dialog = self._asks.pop(number, None) if isinstance(number, int) else None
        if dialog is not None:
            dialog.hide()
            dialog.deleteLater()

    def _drop_ask(self, number: int) -> None:
        dialog = self._asks.pop(number, None)
        if dialog is not None:
            dialog.deleteLater()

    def _on_editing_started(self) -> None:
        if self._link is not None:
            self.chip.show_state(EDITING)

    def _on_editing_finished(self) -> None:
        if self._link is not None:
            self.chip.show_state(CONNECTED)

    def _on_share_ended(self, reason: str) -> None:
        """The serve loop ended: by Stop (already forgotten), or because the agent left."""
        if self._link is not None:
            log.info("live share ended (%s)", reason)
            self._forget()


def _unpack_ask(payload: object) -> tuple[int, str, Mapping[str, Any], Callable[[bool], None]]:
    """The payload _Bridge.ask emitted, as its type says (it crosses a signal as an object)."""
    return cast(tuple[int, str, Mapping[str, Any], Callable[[bool], None]], payload)


def _pages(pages: object) -> str:
    """The pages a call names, as the window numbers them (1-based)."""
    numbers = sorted({int(p) + 1 for p in pages} if isinstance(pages, list) else set())
    if not numbers:
        return "no pages"
    if len(numbers) == 1:
        return f"page {numbers[0]}"
    return "pages " + ", ".join(str(n) for n in numbers)


def _question(tool: str, arguments: Mapping[str, Any], shared: str) -> tuple[str, str, str]:
    """The dialog's title, text and action for a call that needs the user (section 5). ``shared``
    is the shared file's name; a save_as names the file it would replace, by its name only."""
    if tool == "pages_delete":
        return (
            "Delete pages",
            f"The agent asks to delete {_pages(arguments.get('pages'))} from the document.",
            "Delete",
        )
    if tool == "save":
        return (
            f"Save over {shared}",
            f"The agent asks to save the document over {shared}. The file on disk changes.",
            "Save",
        )
    if tool == "save_as":
        target = Path(str(arguments.get("path", ""))).name
        return (
            f"Replace {target}",
            f"The agent asks to replace {target} with a copy of the document.",
            "Replace",
        )
    marks = arguments.get("marks")
    what = "every mark in the document" if marks is None else f"{len(marks)} marks"
    return (
        "Apply redactions",
        f"The agent asks to apply redactions to {what}. Redacted content is removed when "
        "the document is saved.",
        "Apply",
    )
