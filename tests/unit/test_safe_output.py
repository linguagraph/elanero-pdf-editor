"""Temp-then-swap (core/safe_output.py): the exclusive mode never replaces an existing file."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from pdfeditor.core.safe_output import replaced_atomically


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_exclusive_swap_writes_a_new_file(tmp_path: Path) -> None:
    target = tmp_path / "out.png"
    with replaced_atomically(target, exclusive=True) as temp:
        temp.write_bytes(b"new")
    assert target.read_bytes() == b"new"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.desktop_only
def test_exclusive_swap_refuses_a_file_that_appeared_before_the_swap(tmp_path: Path) -> None:
    """The file is created while the block writes its temp file: the swap fails, the file that
    appeared is kept, and the temp file is removed."""
    target = tmp_path / "out.png"
    with pytest.raises(FileExistsError), replaced_atomically(target, exclusive=True) as temp:
        temp.write_bytes(b"mine")
        target.write_bytes(b"theirs")
    assert target.read_bytes() == b"theirs"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_default_swap_still_replaces(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    target.write_bytes(b"old")
    with replaced_atomically(target) as temp:
        temp.write_bytes(b"new")
    assert target.read_bytes() == b"new"


def _no_hard_links(monkeypatch: pytest.MonkeyPatch) -> None:
    """Force the filesystem-without-hard-links path (FAT, exFAT, many shares)."""

    def refuse(src: str, dst: str) -> None:
        raise OSError(errno.EPERM, "hard links are not supported here", dst)

    monkeypatch.setattr("pdfeditor.core.safe_output.os.link", refuse)


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_fallback_writes_a_new_file_without_hard_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)
    target = tmp_path / "out.png"
    with replaced_atomically(target, exclusive=True) as temp:
        temp.write_bytes(b"new")
    assert target.read_bytes() == b"new"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_fallback_refuses_a_file_that_appeared_before_the_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no hard links the name is reserved with an exclusive create: a file created while the
    block writes is kept, the swap raises FileExistsError, and the temp file is removed."""
    _no_hard_links(monkeypatch)
    target = tmp_path / "out.png"
    with pytest.raises(FileExistsError), replaced_atomically(target, exclusive=True) as temp:
        temp.write_bytes(b"mine")
        target.write_bytes(b"theirs")
    assert target.read_bytes() == b"theirs"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_fallback_removes_its_own_reservation_when_the_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)
    target = tmp_path / "out.png"

    def failing_replace(src: str | Path, dst: str | Path) -> None:
        assert Path(dst) == target
        assert target.exists()  # the empty reservation is in place
        raise OSError(errno.EIO, "disk error")

    monkeypatch.setattr("pdfeditor.core.safe_output.os.replace", failing_replace)
    with (
        pytest.raises(OSError, match="disk error"),
        replaced_atomically(target, exclusive=True) as temp,
    ):
        temp.write_bytes(b"new")
    assert not target.exists()
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_fallback_keeps_a_foreign_file_that_replaced_the_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Someone writes content into the reserved name before the replace fails: that file is not
    ours to remove, so it is kept and the error still propagates."""
    _no_hard_links(monkeypatch)
    target = tmp_path / "out.png"

    def failing_replace(src: str | Path, dst: str | Path) -> None:
        Path(dst).write_bytes(b"foreign")
        raise OSError(errno.EIO, "disk error")

    monkeypatch.setattr("pdfeditor.core.safe_output.os.replace", failing_replace)
    with (
        pytest.raises(OSError, match="disk error"),
        replaced_atomically(target, exclusive=True) as temp,
    ):
        temp.write_bytes(b"new")
    assert target.read_bytes() == b"foreign"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_link_refused_because_the_name_exists_does_not_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out.png"
    target.write_bytes(b"theirs")

    def exists(src: str, dst: str) -> None:
        raise FileExistsError(errno.EEXIST, "exists", dst)

    reserved: list[object] = []  # the reservation is the only os.open on the target name
    real_open = os.open

    def spy_open(path: object, flags: int, *args: object) -> int:
        if os.fspath(path) == os.fspath(target):  # type: ignore[arg-type]
            reserved.append(path)
        return real_open(path, flags, *args)  # type: ignore[arg-type]

    monkeypatch.setattr("pdfeditor.core.safe_output.os.link", exists)
    monkeypatch.setattr("pdfeditor.core.safe_output.os.open", spy_open)
    with pytest.raises(FileExistsError), replaced_atomically(target, exclusive=True) as temp:
        temp.write_bytes(b"mine")
    assert reserved == []
    assert target.read_bytes() == b"theirs"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.desktop_only  # the exclusive swap is a hard link; Pyodide's filesystem has no os.link
def test_fallback_block_that_raises_creates_nothing_at_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_hard_links(monkeypatch)
    target = tmp_path / "out.png"
    with pytest.raises(RuntimeError), replaced_atomically(target, exclusive=True) as temp:
        temp.write_bytes(b"partial")
        raise RuntimeError("encode failed")
    assert not target.exists()
    assert list(tmp_path.glob(".*.tmp")) == []
