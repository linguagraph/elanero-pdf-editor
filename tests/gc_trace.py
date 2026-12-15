"""GC trace for the intermittent access violation in ``engine_lock.collect`` (issue #985).

Off by default. With ``PDFEDITOR_GC_TRACE=<file>`` set, the per-test collection in
``tests/conftest.py`` writes to that file before and after each collection:

- ``collect <node id>`` is written and fsynced before the collection starts, so the last such
  line survives a hard crash and names the test that was being torn down;
- the first pass runs with ``gc.DEBUG_SAVEALL``, which keeps the cyclic garbage in ``gc.garbage``
  instead of freeing it, and the file gets a histogram of that garbage by type name;
- the second pass frees the same objects, as a normal collection would.

Only type names are written (``type(obj).__module__`` and ``__qualname__``). No object repr,
path or document text, because a repr can call into native code and the file is kept.

Parallel runs (xdist) append to one file from several processes; use a serial run for the repro.
"""

from __future__ import annotations

import gc
import os
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from pdfeditor.core.engine_lock import ENGINE_LOCK, collect

ENV_VAR = "PDFEDITOR_GC_TRACE"


def trace_path_from_env(environ: Mapping[str, str] | None = None) -> Path | None:
    """The trace file named by ``PDFEDITOR_GC_TRACE``, or None when the trace is off."""
    value = (os.environ if environ is None else environ).get(ENV_VAR, "")
    return Path(value) if value else None


def _append(path: Path, line: str) -> None:
    """Append one line and push it to disk, so it survives a hard crash of the process."""
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def type_name(obj: Any) -> str:
    """``module.qualname`` of an object's type. Reads two attributes of the type; never repr()."""
    kind = type(obj)
    return f"{getattr(kind, '__module__', '?')}.{getattr(kind, '__qualname__', '?')}"


def garbage_histogram(objects: Iterable[Any]) -> Counter[str]:
    """Count objects by type name. The objects are not kept after this returns."""
    return Counter(type_name(obj) for obj in objects)


def traced_collect(path: Path, node_id: str) -> int:
    """Collect under ``ENGINE_LOCK`` in two passes, writing the trace to ``path``."""
    _append(path, "collect " + node_id.replace("\n", "\\n"))
    with ENGINE_LOCK:
        previous = gc.get_debug()
        gc.set_debug(previous | gc.DEBUG_SAVEALL)
        try:
            gc.collect()
            histogram = garbage_histogram(gc.garbage)
            gc.garbage.clear()
        finally:
            gc.set_debug(previous)
        lines = [f"garbage {name} {count}" for name, count in histogram.most_common()]
        _append(path, f"garbage total {sum(histogram.values())}")
        for line in lines:
            _append(path, line)
        freed = gc.collect()
    _append(path, f"freed {freed}")
    return freed


def collect_after_test(node_id: str) -> int:
    """The per-test collection: plain ``collect()`` unless the trace is on."""
    path = trace_path_from_env()
    if path is None:
        return collect()
    return traced_collect(path, node_id)
