"""Progress and cancellation for long tools (design m1.md 2.13, M1.8a). Qt-free.

A long tool runs on the engine worker as the job a service expects: its :class:`CancelToken` is
the one the SDK adapter sets when the client cancels, and its progress goes to a
:class:`ThrottledSink`, which forwards ``notifications/progress`` at a bounded rate.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from pdfeditor.core.inline_jobs import InlineJob
from pdfeditor.core.jobs import CancelToken
from pdfeditor.core.session import DocumentSession
from pdfeditor.mcp.core import ProgressSink

PROGRESS_INTERVAL = 0.25  # seconds between two forwarded progress notifications (design 2.13)

Forward = Callable[[float, float | None], None]


class ThrottledSink(ProgressSink):
    """Forwards progress at most every :data:`PROGRESS_INTERVAL` seconds, plus the final one.

    The clock is injected so tests can drive the throttle without sleeping. The first report
    always goes out, so a client sees the job start.
    """

    def __init__(
        self,
        forward: Forward,
        *,
        clock: Callable[[], float] = time.monotonic,
        interval: float = PROGRESS_INTERVAL,
    ) -> None:
        self._forward = forward
        self._clock = clock
        self._interval = interval
        self._last = float("-inf")

    def progress(self, done: float, total: float | None) -> None:
        now = self._clock()
        final = total is not None and done >= total
        if not final and now - self._last < self._interval:
            return
        self._last = now
        self._forward(done, total)


class JobRun:
    """One long tool's run: the job its service receives, with the adapter's cancel token and the
    progress sink. The services take ``job.token``, ``job.progress`` and ``job.status`` exactly as
    the desktop's ``ui.jobs.Job`` passes them, so the same code runs in both."""

    def __init__(self, token: CancelToken, sink: ProgressSink, label: str) -> None:
        self.job = InlineJob(label=label, on_progress=sink.progress)
        # The cancel token must be the adapter's: a notifications/cancelled sets it from outside.
        self.job.token = token

    @contextmanager
    def task(self, session: DocumentSession, label: str) -> Iterator[None]:
        """Mark the document busy while the job reads it (session.begin_task). Edits and saves
        in between are refused; the mark is always removed, even when the job is cancelled."""
        session.begin_task(label)
        try:
            yield
        finally:
            session.end_task(label)
