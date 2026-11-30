"""Background tile rendering: one worker thread fills the shared render cache.

The worker touches no Qt object. It renders under the session lock and hands the engine result
back through a plain queue. The GUI thread turns results into QImages, caches them and emits
``tile_ready``, a few per timer tick so painting stays within the frame budget.
"""

from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage

from pdfeditor.core.render_cache import RenderCache, TileKey
from pdfeditor.core.session import DocumentSession
from pdfeditor.engine.base import ColorMode, RenderRequest, RenderResult
from pdfeditor.model.geometry import Matrix, Rect

log = logging.getLogger(__name__)

PRIORITY_VISIBLE = 10
PRIORITY_THUMBNAIL = 0

# Results are converted on the GUI thread; stop after this much work so a tick stays in budget.
DRAIN_BUDGET_S = 0.008
DRAIN_INTERVAL_MS = 4

# (-priority, sequence, key, matrix, clip). A None key is the shutdown sentinel.
_WorkItem = tuple[float, int, TileKey | None, Matrix | None, Rect | None]


def to_qimage(result: RenderResult, invert: bool = False) -> QImage:
    fmt = {
        ColorMode.RGB: QImage.Format.Format_RGB888,
        ColorMode.RGBA: QImage.Format.Format_RGBA8888,
        ColorMode.GRAY: QImage.Format.Format_Grayscale8,
    }[result.color]
    # QImage doesn't own the buffer: copy() detaches it from the Python bytes.
    image = QImage(result.samples, result.width, result.height, result.stride, fmt).copy()
    if invert:
        image.invertPixels()
    return image


class TileRenderer(QObject):
    """Renders :class:`TileKey` requests off the GUI thread.

    One worker thread holds the session lock while touching the engine. ``tile_ready`` is always
    emitted on the GUI thread, from a timer that drains finished renders.
    """

    tile_ready = Signal(object)  # TileKey

    def __init__(self, cache: RenderCache[QImage], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.cache = cache
        # One worker keeps the queue ordered; the session lock serializes engine access anyway.
        self._work: queue.PriorityQueue[_WorkItem] = queue.PriorityQueue()
        self._results: queue.SimpleQueue[tuple[TileKey, RenderResult]] = queue.SimpleQueue()
        self._seq = itertools.count()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setInterval(DRAIN_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._pending: set[TileKey] = set()
        self._mutex = threading.Lock()
        self._sessions: dict[int, DocumentSession] = {}
        if parent is not None:
            parent.destroyed.connect(lambda *_: self.shutdown())

    def register(self, session: DocumentSession) -> None:
        self._sessions[session.id] = session

    def unregister(self, session: DocumentSession) -> None:
        self.cancel(lambda k: k.doc_id == session.id)
        self._sessions.pop(session.id, None)
        self.cache.drop_document(session.id)

    def request(
        self, key: TileKey, matrix: Matrix, clip: Rect | None, priority: int = PRIORITY_VISIBLE
    ) -> None:
        with self._mutex:
            if self._closed or key in self._pending:
                return
            self._pending.add(key)
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._work_loop, name="tile-renderer", daemon=True
            )
            self._thread.start()
        self._work.put((-priority, next(self._seq), key, matrix, clip))
        if not self._timer.isActive():
            self._timer.start()

    def is_pending(self, key: TileKey) -> bool:
        with self._mutex:
            return key in self._pending

    def cancel(self, predicate: Callable[[TileKey], bool]) -> None:
        """Forget requests matching ``predicate``: workers skip them, and finished renders for
        them are dropped instead of cached or emitted."""
        with self._mutex:
            self._pending = {k for k in self._pending if not predicate(k)}

    def wait_idle(self, msecs: int = 10_000) -> bool:
        """Wait up to ``msecs`` for queued renders, then publish every finished one now."""
        deadline = time.monotonic() + msecs / 1000
        while self._work.unfinished_tasks and not self._closed and time.monotonic() < deadline:
            time.sleep(0.001)
        idle = self._closed or self._work.unfinished_tasks == 0
        self._drain(budget=None)
        return idle

    def shutdown(self) -> None:
        """Stop the worker and the drain timer. Queued requests are abandoned; idempotent."""
        with self._mutex:
            if self._closed:
                return
            self._closed = True
        self._timer.stop()
        if self._thread is not None:
            # Sorts first, so the worker stops after its current render.
            self._work.put((float("-inf"), next(self._seq), None, None, None))
            self._thread.join(timeout=2.0)
            self._thread = None

    # Worker thread: no Qt, no signals, no QImage. Only the engine and plain queues.

    def _work_loop(self) -> None:
        while True:
            _, _, key, matrix, clip = self._work.get()
            try:
                if key is None or matrix is None:
                    return
                self._render_one(key, matrix, clip)
            finally:
                self._work.task_done()

    def _render_one(self, key: TileKey, matrix: Matrix, clip: Rect | None) -> None:
        with self._mutex:
            if key not in self._pending:
                return
        try:
            result = self._render_engine(key, matrix, clip)
        except Exception:
            log.exception("render failed for %s", key)
            result = None
        if result is None:
            with self._mutex:
                self._pending.discard(key)
            return
        self._results.put((key, result))  # put before task_done, so wait_idle sees it

    def _render_engine(
        self, key: TileKey, matrix: Matrix, clip: Rect | None
    ) -> RenderResult | None:
        session = self._sessions.get(key.doc_id)
        if session is None:
            return None
        with session.lock:
            if session.closed or key.page_index >= session.page_count:
                return None
            page = session.document.page(key.page_index)
            if page.revision != key.revision:
                return None  # page changed since the request; the view will ask again
            return page.render(RenderRequest(matrix=matrix, clip=clip, color=ColorMode.RGB))

    # GUI thread.

    def _on_tick(self) -> None:
        self._drain(budget=DRAIN_BUDGET_S)
        if self._work.unfinished_tasks == 0 and self._results.empty():
            self._timer.stop()

    def _drain(self, budget: float | None) -> None:
        start = time.perf_counter()
        while True:
            try:
                key, result = self._results.get_nowait()
            except queue.Empty:
                return
            self._publish(key, result)
            if budget is not None and time.perf_counter() - start >= budget:
                return

    def _publish(self, key: TileKey, result: RenderResult) -> None:
        with self._mutex:
            if key not in self._pending:
                return  # cancelled while rendering
            self._pending.discard(key)
        try:
            image = to_qimage(result, invert=key.variant == "night")
            self.cache.put(key, image, image.sizeInBytes())
        except Exception:
            log.exception("could not convert render for %s", key)
            return
        self.tile_ready.emit(key)
