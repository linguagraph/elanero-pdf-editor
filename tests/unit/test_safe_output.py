"""Temp-then-swap (core/safe_output.py): the exclusive mode never replaces an existing file."""

from __future__ import annotations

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
