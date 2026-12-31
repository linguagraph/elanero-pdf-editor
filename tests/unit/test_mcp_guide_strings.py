"""docs/guide/mcp.md quotes Elanero's own messages. Each quoted phrase must appear in the guide and
in the source file that produces it, so a message changed in only one place fails here.

The check compares text, not imported constants: several messages are literals inside log calls,
which have no constant to import (docs/mcp/design/m6.5.md, O7). Each phrase sits on one source
line, so a plain search finds it; whitespace is collapsed on both sides, so the guide may wrap."""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.desktop_only

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "guide" / "mcp.md"

QUOTED: tuple[tuple[str, str], ...] = (
    (
        "This is the portable one-file Elanero.exe, which is not supported for agent access:",
        "src/pdfeditor/mcp_config.py",
    ),
    (
        "Running from the one-file build, which is not supported for agent access",
        "src/pdfeditor/mcp/stdio.py",
    ),
    (
        "Agent access is off in Preferences; every path tool will refuse its path.",
        "src/pdfeditor/mcp/stdio.py",
    ),
    ("A folder in Preferences was skipped:", "src/pdfeditor/mcp/stdio.py"),
    ("the folder does not exist", "src/pdfeditor/mcp/stdio.py"),
    ("This folder can't be used:", "src/pdfeditor/ui/dialogs/preferences.py"),
    (
        "inside AppData, which the Microsoft Store version redirects",
        "src/pdfeditor/mcp_settings.py",
    ),
    (
        "a parent of AppData, which the Microsoft Store version redirects",
        "src/pdfeditor/mcp_settings.py",
    ),
    ("a folder is not an absolute local path", "src/pdfeditor/mcp_settings.py"),
    ("The path is not in an allowed folder.", "src/pdfeditor/mcp/errors.py"),
    ("Replacing files is not allowed in this folder.", "src/pdfeditor/mcp/errors.py"),
    ("No Elanero window is sharing a document with agents.", "src/pdfeditor/mcp/errors.py"),
    ("The user stopped sharing the document.", "src/pdfeditor/mcp/errors.py"),
    (
        "Confirm in the Elanero window, then call the tool again with the same arguments.",
        "src/pdfeditor/mcp/errors.py",
    ),
    ("The client must declare form elicitation for this tool.", "src/pdfeditor/mcp/save.py"),
    ("Let AI agents use Elanero (MCP)", "src/pdfeditor/ui/dialogs/preferences.py"),
    ("No allowed folder: every path tool will refuse its path.", "src/pdfeditor/mcp/stdio.py"),
    ("does not exist; skipped", "src/pdfeditor/mcp/stdio.py"),
    ("an unexpanded placeholder was ignored", "src/pdfeditor/mcp/stdio.py"),
    (
        "An allowed folder could not be opened; check the --allow options.",
        "src/pdfeditor/mcp/stdio.py",
    ),
    ("A crash report was saved to", "src/pdfeditor/mcp/stdio.py"),
    (
        "The activity log could not be set up; it is off for this run.",
        "src/pdfeditor/mcp/stdio.py",
    ),
    ("Encrypted PDFs are not supported.", "src/pdfeditor/mcp/errors.py"),
    ("Too many documents are open with unsaved changes.", "src/pdfeditor/mcp/errors.py"),
    ("A redaction left text behind. Undo it before saving.", "src/pdfeditor/mcp/errors.py"),
    ("The Elanero execution alias is missing", "src/pdfeditor/mcp_config.py"),
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_table_names_existing_files() -> None:
    assert len(QUOTED) >= 15
    for _, source in QUOTED:
        assert (ROOT / source).is_file(), source


@pytest.mark.parametrize(("phrase", "source"), QUOTED, ids=[p[:50] for p, _ in QUOTED])
def test_a_quoted_phrase_is_in_the_guide_and_its_source(phrase: str, source: str) -> None:
    guide = _flat(GUIDE.read_text(encoding="utf-8"))
    code = _flat((ROOT / source).read_text(encoding="utf-8"))
    assert phrase in guide, f"docs/guide/mcp.md does not quote {phrase!r}"
    assert phrase in code, f"{source} does not contain {phrase!r}"
