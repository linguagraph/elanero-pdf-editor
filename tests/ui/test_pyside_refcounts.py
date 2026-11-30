"""Probe: which PySide6 call drops references to True or None (#142 refcount crash).

CI on Linux showed sys.getrefcount(True) or sys.getrefcount(None) falling by about one per call
(a drop of 1995 over 2000 tile operations). Each candidate below runs the same call N times and
checks how far the refcount of True and of None fell. A refcount that falls means a reference was
released without a matching acquire, which is the crash mechanism. Each candidate is its own test,
so one leak does not hide the others. The measured drops are in the assertion messages.

Diagnostic only: this file is not for merge. Its result is the Linux CI run on the probe branch.
"""

from __future__ import annotations

import sys

import pytest
from PySide6.QtCore import QCoreApplication, QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QImage

pytestmark = [pytest.mark.gui, pytest.mark.desktop_only]

N = 5000
MAX_DROP = 10


class _Emitter(QObject):
    sig = Signal(object)


class _NoopRunnable(QRunnable):
    def run(self) -> None:
        pass


def _noop() -> None:
    pass


def _counts() -> tuple[int, int]:
    return sys.getrefcount(True), sys.getrefcount(None)


def _check(name: str, before: tuple[int, int], after: tuple[int, int]) -> None:
    drop_true = before[0] - after[0]
    drop_none = before[1] - after[1]
    assert max(drop_true, drop_none) <= MAX_DROP, (
        f"{name}: refcount fell over {N} calls: True dropped {drop_true}, "
        f"None dropped {drop_none} (limit {MAX_DROP})"
    )


def test_1_direct_signal_emit_to_lambda(qtbot) -> None:
    """Candidate 1: Signal(object) emitted from the main thread to a lambda, direct connection."""
    emitter = _Emitter()
    emitter.sig.connect(lambda obj: None, Qt.ConnectionType.DirectConnection)
    before = _counts()
    for _ in range(N):
        emitter.sig.emit(True)
    after = _counts()
    _check("1 direct signal emit", before, after)


def test_2_queued_signal_emit_then_process_events(qtbot) -> None:
    """Candidate 2: the same emit over a queued connection, with processEvents after the loop."""
    emitter = _Emitter()
    emitter.sig.connect(lambda obj: None, Qt.ConnectionType.QueuedConnection)
    before = _counts()
    for _ in range(N):
        emitter.sig.emit(True)
    QCoreApplication.processEvents()
    after = _counts()
    _check("2 queued signal emit", before, after)


def test_3_signal_emit_without_receiver(qtbot) -> None:
    """Candidate 3: Signal emit with no receiver connected, passing None."""
    emitter = _Emitter()
    before = _counts()
    for _ in range(N):
        emitter.sig.emit(None)
    after = _counts()
    _check("3 signal emit without receiver", before, after)


def test_4_qtimer_is_active(qtbot) -> None:
    """Candidate 4: QTimer.isActive() on a started timer."""
    timer = QTimer()
    timer.start(60_000)
    before = _counts()
    try:
        for _ in range(N):
            timer.isActive()
    finally:
        timer.stop()
    after = _counts()
    _check("4 QTimer.isActive", before, after)


def test_5_thread_pool_start_python_function(qtbot) -> None:
    """Candidate 5: QThreadPool.start with a plain Python function, then waitForDone."""
    pool = QThreadPool.globalInstance()
    before = _counts()
    for _ in range(N):
        pool.start(_noop)
    pool.waitForDone()
    after = _counts()
    _check("5 QThreadPool.start(function)", before, after)


def test_6_thread_pool_start_qrunnable(qtbot) -> None:
    """Candidate 6: QThreadPool.start with a QRunnable subclass instance, then waitForDone."""
    pool = QThreadPool.globalInstance()
    before = _counts()
    for _ in range(N):
        pool.start(_NoopRunnable())
    pool.waitForDone()
    after = _counts()
    _check("6 QThreadPool.start(QRunnable)", before, after)


def test_7_qimage_copy(qtbot) -> None:
    """Candidate 7: QImage construction and copy(), on the main thread."""
    before = _counts()
    for _ in range(N):
        QImage(8, 8, QImage.Format.Format_RGB888).copy()
    after = _counts()
    _check("7 QImage(8,8,RGB888).copy()", before, after)
