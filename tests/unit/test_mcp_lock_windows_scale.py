"""Sizes and flags of the lock-window measurement script, without building a corpus (#1025)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "scripts"))
import mcp_lock_windows

# The module imports the dev script, which needs pdfeditor.mcp, which is not shipped to Pyodide.
pytestmark = pytest.mark.desktop_only


@pytest.mark.parametrize("quick", [True, False])
def test_scale_doubles_the_hostile_counts_and_keeps_the_pages(quick: bool) -> None:
    base = mcp_lock_windows.corpus_sizes(quick, None, 1)
    scaled = mcp_lock_windows.corpus_sizes(quick, None, 2)
    for key in mcp_lock_windows.HOSTILE_KEYS:
        assert scaled[key] == 2 * base[key]
    assert scaled["pages"] == base["pages"]


def test_scale_applies_after_the_annotation_override() -> None:
    sizes = mcp_lock_windows.corpus_sizes(False, 300, 2)
    assert sizes["annots"] == 600


def test_full_corpus_sizes_match_the_design() -> None:
    sizes = mcp_lock_windows.corpus_sizes(False, None)
    assert sizes["attachments"] == 2_000
    assert sizes["widgets"] == 2_000
    assert sizes["annots"] == 2_000
    assert sizes["outline"] == 20_000


def test_scale_parses_whole_numbers_of_at_least_one() -> None:
    assert mcp_lock_windows._scale("2") == 2
    assert mcp_lock_windows._scale("1") == 1
    with pytest.raises(argparse.ArgumentTypeError):
        mcp_lock_windows._scale("0")
    with pytest.raises(argparse.ArgumentTypeError):
        mcp_lock_windows._scale("1.5")


def test_scaled_run_has_its_own_corpus_name() -> None:
    assert mcp_lock_windows.corpus_kind(False, 1) == "full"
    assert mcp_lock_windows.corpus_kind(True, 2) == "quick x2"
