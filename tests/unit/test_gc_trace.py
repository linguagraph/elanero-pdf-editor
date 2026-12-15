"""The GC trace helper (tests/gc_trace.py, issue #985): off by default, types only, fsynced."""

from __future__ import annotations

import gc
import weakref
from pathlib import Path

import pytest

from tests import gc_trace
from tests.gc_trace import (
    ENV_VAR,
    collect_after_test,
    garbage_histogram,
    trace_path_from_env,
    traced_collect,
)


class _Cycle:
    """A cycle of two objects of this type, so the trace has a known count to find."""

    def __init__(self) -> None:
        self.other: _Cycle | None = None


class _Loud:
    """Its repr fails: the trace must never call it."""

    def __init__(self) -> None:
        self.self_ref: _Loud | None = None

    def __repr__(self) -> str:
        raise RuntimeError("repr must not be called by the trace")


def _make_cycle() -> weakref.ref[_Cycle]:
    a, b = _Cycle(), _Cycle()
    a.other, b.other = b, a
    return weakref.ref(a)


def test_trace_is_off_unless_the_env_var_names_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert trace_path_from_env() is None
    monkeypatch.setenv(ENV_VAR, "")
    assert trace_path_from_env() is None
    monkeypatch.setenv(ENV_VAR, "trace.log")
    assert trace_path_from_env() == Path("trace.log")


def test_collect_after_test_does_not_trace_when_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)

    def refuse(*args: object) -> int:
        raise AssertionError("the trace must not run when PDFEDITOR_GC_TRACE is unset")

    monkeypatch.setattr(gc_trace, "traced_collect", refuse)
    ref = _make_cycle()
    collect_after_test("tests/unit/test_gc_trace.py::off")
    assert ref() is None
    assert gc.get_debug() == 0


def test_traced_collect_writes_node_id_then_type_histogram(tmp_path: Path) -> None:
    trace = tmp_path / "trace.log"
    ref = _make_cycle()
    traced_collect(trace, "tests/x.py::test_y")
    lines = trace.read_text(encoding="utf-8").splitlines()

    assert lines[0] == "collect tests/x.py::test_y"
    assert "garbage total 2" in lines
    assert f"garbage {__name__}._Cycle 2" in lines
    assert lines[-1].startswith("freed ")
    # The first pass kept the garbage; the second pass freed it.
    assert ref() is None
    assert gc.get_debug() == 0
    assert gc.garbage == []


def test_histogram_never_calls_repr(tmp_path: Path) -> None:
    trace = tmp_path / "trace.log"
    loud = _Loud()
    loud.self_ref = loud  # a cycle, so the trace sees it
    del loud
    freed = traced_collect(trace, "tests/x.py::test_repr")
    assert freed >= 1
    assert "repr must not be called" not in trace.read_text(encoding="utf-8")


def test_garbage_histogram_counts_by_type_name_only() -> None:
    counts = garbage_histogram([_Cycle(), _Cycle(), _Loud(), 1, "text"])
    assert counts[f"{__name__}._Cycle"] == 2
    assert counts[f"{__name__}._Loud"] == 1
    assert counts["builtins.int"] == 1
    assert counts["builtins.str"] == 1


def test_every_trace_line_is_fsynced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[int] = []
    real_fsync = gc_trace.os.fsync

    def spy(fd: int) -> None:
        synced.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(gc_trace.os, "fsync", spy)
    trace = tmp_path / "trace.log"
    traced_collect(trace, "tests/x.py::test_sync")
    lines = trace.read_text(encoding="utf-8").splitlines()
    assert len(synced) == len(lines)  # every trace line is appended and synced
