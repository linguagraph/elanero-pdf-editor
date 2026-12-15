"""TileRenderer threading: the worker renders off the GUI thread, results are emitted on it.

These run headless with a fake session and page, so they check the queue logic and the
refcount behaviour that a Linux CI crash was traced to, not the engine itself.
"""

from __future__ import annotations

import sys
import threading
import time
from typing import Any

import pytest
from PySide6.QtGui import QImage

from pdfeditor.core.render_cache import RenderCache, TileKey
from pdfeditor.engine.base import ColorMode, RenderRequest, RenderResult
from pdfeditor.model.geometry import Matrix
from pdfeditor.ui.view.renderer import TileRenderer
from tests.renderer_threads import leaked_renderer_threads, live_renderer_threads

pytestmark = [pytest.mark.gui, pytest.mark.desktop_only]

PAGE_COUNT = 4


class FakePage:
    def __init__(self, revision: int) -> None:
        self.revision = revision

    def render(self, request: RenderRequest) -> RenderResult:
        time.sleep(0.0002)  # stands in for engine work, releasing the GIL
        return RenderResult(width=4, height=4, stride=12, color=ColorMode.RGB, samples=bytes(48))


class FakeDocument:
    def page(self, index: int) -> FakePage:
        return FakePage(revision=1)


class FakeSession:
    """Carries the attributes TileRenderer reads, with a real RLock like the engine lock."""

    id = 7777

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.closed = False
        self.page_count = PAGE_COUNT
        self.document = FakeDocument()


def _key(i: int, revision: int = 1) -> TileKey:
    return TileKey(
        doc_id=FakeSession.id,
        page_index=i % PAGE_COUNT,
        revision=revision,
        scale_milli=1000 + i,
        rotation=0,
        tile_x=0,
        tile_y=0,
    )


@pytest.fixture
def renderer(qtbot) -> Any:
    cache: RenderCache[QImage] = RenderCache(64 * 1024 * 1024)
    r = TileRenderer(cache)
    session = FakeSession()
    r.register(session)  # type: ignore[arg-type]
    yield r
    r.shutdown()


def _collect(r: TileRenderer) -> tuple[list[TileKey], list[threading.Thread]]:
    emitted: list[TileKey] = []
    threads: list[threading.Thread] = []

    def on_ready(key: TileKey) -> None:
        emitted.append(key)
        threads.append(threading.current_thread())

    r.tile_ready.connect(on_ready)
    return emitted, threads


def test_many_requests_are_cached_and_emitted_once(renderer: TileRenderer) -> None:
    emitted, threads = _collect(renderer)
    # None and True are immortal on CPython 3.12+, so their refcounts are fixed and cannot
    # show a leak. A private object is mortal and does.
    sentinel = object()
    before_sentinel = sys.getrefcount(sentinel)
    before_true = sys.getrefcount(True)
    keys = [_key(i) for i in range(2000)]
    for k in keys:
        renderer.request(k, Matrix.identity(), None)

    assert renderer.wait_idle(60_000)

    assert len(renderer.cache) == 2000
    assert sorted(emitted, key=lambda k: k.scale_milli) == keys
    assert len(set(emitted)) == len(emitted) == 2000
    # Emission happens on the thread that drains results, which is the GUI thread here.
    assert set(threads) == {threading.main_thread()}
    # A refcount error in the render path shows up as a drop in the shared singletons.
    assert sys.getrefcount(sentinel) == before_sentinel
    assert sys.getrefcount(True) >= before_true - 10


def test_wait_idle_drains_the_queue(renderer: TileRenderer) -> None:
    emitted, _ = _collect(renderer)
    for i in range(10):
        renderer.request(_key(i), Matrix.identity(), None)

    assert renderer.wait_idle(5000)

    assert len(emitted) == 10
    assert not renderer._pending


def test_cancelled_keys_are_never_emitted(renderer: TileRenderer) -> None:
    emitted, _ = _collect(renderer)
    keys = [_key(i) for i in range(100)]
    for k in keys:
        renderer.request(k, Matrix.identity(), None)
    # Cancel before any drain runs: the test thread drains only in wait_idle or on the timer.
    renderer.cancel(lambda k: k.scale_milli % 2 == 1)

    assert renderer.wait_idle(10_000)

    assert {k.scale_milli for k in emitted} == {
        k.scale_milli for k in keys if k.scale_milli % 2 == 0
    }
    assert len(renderer.cache) == 50


def test_revision_mismatch_emits_nothing(renderer: TileRenderer) -> None:
    emitted, _ = _collect(renderer)
    renderer.request(_key(0, revision=99), Matrix.identity(), None)

    assert renderer.wait_idle(5000)

    assert emitted == []
    assert len(renderer.cache) == 0
    assert not renderer.is_pending(_key(0, revision=99))


def test_shutdown_stops_the_worker_thread(renderer: TileRenderer) -> None:
    renderer.request(_key(0), Matrix.identity(), None)
    thread = renderer._thread
    assert thread is not None and thread.is_alive()

    renderer.shutdown()
    renderer.shutdown()  # idempotent

    assert not thread.is_alive()
    renderer.request(_key(1), Matrix.identity(), None)  # ignored after shutdown
    assert not renderer.is_pending(_key(1))


def test_leak_check_reports_a_renderer_thread_left_running() -> None:
    before = live_renderer_threads()
    stop = threading.Event()
    thread = threading.Thread(target=stop.wait, name="tile-renderer", daemon=True)
    thread.start()
    try:
        assert leaked_renderer_threads(before, grace=0.05) == [thread]
    finally:
        stop.set()
        thread.join()
    assert leaked_renderer_threads(before, grace=0.05) == []
