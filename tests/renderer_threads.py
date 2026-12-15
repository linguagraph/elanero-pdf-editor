"""Find a ``TileRenderer`` worker thread that outlives the test that started it.

A worker that survives its test keeps its renderer's sessions reachable for the rest of the
run, and it is stopped only at interpreter exit, outside every lock. The autouse fixtures in
``tests/ui`` and ``tests/benchmarks`` use this to fail the test that leaked it.
"""

from __future__ import annotations

import threading

RENDERER_THREAD = "tile-renderer"


def live_renderer_threads() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == RENDERER_THREAD and t.is_alive()}


def leaked_renderer_threads(
    before: set[threading.Thread], grace: float = 2.0
) -> list[threading.Thread]:
    """Renderer threads alive now that were not alive in ``before``.

    A render in progress when the test ends may still be finishing, so each new thread gets
    ``grace`` seconds to exit (``TileRenderer.shutdown`` joins with the same budget).
    """
    new = live_renderer_threads() - before
    for thread in new:
        thread.join(timeout=grace)
    return [thread for thread in new if thread.is_alive()]
