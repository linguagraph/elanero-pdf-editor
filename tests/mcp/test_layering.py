"""The MCP core imports without the SDK; the architecture contracts hold (design m1.md 2.1)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.desktop_only

REPO = Path(__file__).resolve().parents[2]


def _run_python(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, check=False
    )


def test_lint_imports_passes() -> None:
    # The venv's own script, found next to the interpreter, so the test never depends on PATH.
    name = "lint-imports.exe" if sys.platform == "win32" else "lint-imports"
    linter = Path(sys.executable).with_name(name)
    assert linter.exists(), f"{linter} is missing; install the dev extra"

    result = subprocess.run([str(linter)], cwd=REPO, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("blocked", ["mcp", "PySide6", "pymupdf", "pyhanko"])
def test_core_modules_import_with_the_module_blocked(blocked: str) -> None:
    # Only sdk.py needs the SDK; the core, the errors and the catalogue never import it. Qt, PyMuPDF
    # and the signing libraries stay out of the MCP import graph as well.
    code = (
        f"import sys; sys.modules[{blocked!r}] = None\n"
        "import pdfeditor.mcp, pdfeditor.mcp.core, pdfeditor.mcp.errors, pdfeditor.mcp.catalogue\n"
        "print('imported')\n"
    )

    result = _run_python(code)

    assert result.returncode == 0, result.stderr
    assert "imported" in result.stdout
