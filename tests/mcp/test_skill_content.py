"""The content of the bundled agent skills (design m2.md 4 and 6, D62): every skill loads, the
limits hold, every tool a skill names exists, the frontmatter is what the manifest says, and the
rules that keep skills to Markdown (no scripts, no `allowed-tools`, no URL but skill://) hold."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from pdfeditor.mcp.skills import MAX_BYTES, MAX_FILES, SkillCatalogue

pytestmark = pytest.mark.desktop_only

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / "src" / "pdfeditor" / "data" / "skills"
MANIFEST = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "skills.json"
TOOLS = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "tools.json"

EXPECTED = {
    "pdf-basics",
    "redaction",
    "page-assembly",
    "review-and-comments",
    "forms-and-signatures-safety",
    "search-ocr-export",
}
MAX_LINES = 300  # D62: each skill under 300 lines
HEADER_FIELDS = {"name", "description", "license"}  # the fields Elanero writes (m2.md 3.1)
LICENSE = "AGPL-3.0-or-later"
# A backticked lower-case token. Every one must be a tool, a skill, or a word in ARGUMENTS below.
BACKTICKED = re.compile(r"`([a-z][a-z0-9_]+)`")
URL_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")
# Argument names, option values, and field names the skills cite in backticks. None of them is a
# tool, so the tool-name check skips them. A new word in backticks that is not a tool fails the test
# until it is added here on purpose.
ARGUMENTS = frozenset(
    {
        "at",
        "areas",
        "author",
        "before",
        "bookmarks",
        "case_sensitive",
        "delta",
        "deu",
        "doc",
        "docx",
        "dpi",
        "ebook",
        "eng",
        "form_data",
        "html",
        "kind",
        "languages",
        "leak_report",
        "like_page",
        "lossless",
        "marks",
        "max_bytes",
        "mode",
        "name",
        "note",
        "options",
        "out_dir",
        "out_path",
        "page",
        "pages",
        "pages_per_file",
        "parent",
        "path",
        "preset",
        "print",
        "query",
        "ranges",
        "rect",
        "ref",
        "refs",
        "screen",
        "size",
        "source_pages",
        "text",
        "tool",
        "txt",
        "whole_word",
        "xfdf_path",
    }
)


def _skill_files() -> list[Path]:
    return sorted(path for path in SKILLS.rglob("*") if path.is_file())


def _skill_markdown() -> list[Path]:
    return [path for path in _skill_files() if path.suffix == ".md"]


def _header(path: Path) -> dict[str, Any]:
    """The YAML between the two ``---`` lines of a SKILL.md, parsed by PyYAML (not by the
    generator, so the manifest is checked against an independent reading)."""
    lines = path.read_text(encoding="utf-8").split("\n")
    assert lines[0] == "---", f"{path.parent.name}: no frontmatter"
    end = lines.index("---", 1)
    data = yaml.safe_load("\n".join(lines[1:end]))
    assert isinstance(data, dict), f"{path.parent.name}: frontmatter is not a mapping"
    return data


def _tool_names() -> set[str]:
    return {tool["name"] for tool in json.loads(TOOLS.read_text(encoding="utf-8"))["tools"]}


def test_the_six_skills_are_bundled() -> None:
    folders = {path.name for path in SKILLS.iterdir() if path.is_dir()}
    assert folders == EXPECTED


def test_every_skill_loads_from_the_bundled_tree() -> None:
    catalogue = SkillCatalogue.load(SKILLS, MANIFEST)
    uris = {entry.uri for entry in catalogue.skills}
    assert uris == {f"skill://elanero/{name}/SKILL.md" for name in EXPECTED}
    assert catalogue.entry_uri == "skill://elanero/pdf-basics/SKILL.md"


def test_each_skill_is_within_the_file_and_size_limits() -> None:
    for folder in sorted(path for path in SKILLS.iterdir() if path.is_dir()):
        files = [path for path in folder.rglob("*") if path.is_file()]
        assert len(files) <= MAX_FILES, folder.name
        assert sum(path.stat().st_size for path in files) <= MAX_BYTES, folder.name


def test_each_skill_is_under_three_hundred_lines() -> None:
    for path in _skill_markdown():
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) < MAX_LINES, f"{path.relative_to(SKILLS).as_posix()}: {len(lines)} lines"


def test_only_markdown_files_are_bundled() -> None:
    others = [
        path.relative_to(SKILLS).as_posix() for path in _skill_files() if path.suffix != ".md"
    ]
    assert others == []


def test_every_skill_has_a_skill_file_and_a_matching_name() -> None:
    for name in EXPECTED:
        header = _header(SKILLS / name / "SKILL.md")
        assert header["name"] == name
        assert set(header) == HEADER_FIELDS, name
        assert header["license"] == LICENSE, name
        assert header["description"].strip(), name


def test_no_skill_sets_allowed_tools() -> None:
    for path in _skill_markdown():
        assert "allowed-tools" not in path.read_text(encoding="utf-8"), path.name
    for name in EXPECTED:
        assert "allowed-tools" not in _header(SKILLS / name / "SKILL.md"), name


def test_every_backticked_tool_name_exists() -> None:
    tools = _tool_names()
    skills = EXPECTED
    unknown: dict[str, list[str]] = {}
    for path in _skill_markdown():
        for token in BACKTICKED.findall(path.read_text(encoding="utf-8")):
            if token in tools or token in skills or token in ARGUMENTS:
                continue
            unknown.setdefault(token, []).append(path.relative_to(SKILLS).as_posix())
    assert unknown == {}


def test_the_skills_name_at_least_the_core_tools() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in _skill_markdown())
    for tool in ("open_document", "save_as", "redaction_apply", "signature_status", "search"):
        assert f"`{tool}`" in text, tool


def test_no_url_scheme_other_than_skill() -> None:
    schemes: set[str] = set()
    for path in _skill_markdown():
        schemes.update(
            match.lower() for match in URL_SCHEME.findall(path.read_text(encoding="utf-8"))
        )
    assert schemes <= {"skill"}, schemes


def test_no_www_or_bare_web_address() -> None:
    for path in _skill_markdown():
        text = path.read_text(encoding="utf-8").lower()
        assert "www." not in text, path.name
        assert "mailto:" not in text, path.name


def test_the_manifest_frontmatter_equals_each_header_field_by_field() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert set(manifest) == {f"elanero/{name}" for name in EXPECTED}
    for name in EXPECTED:
        header = _header(SKILLS / name / "SKILL.md")
        frontmatter = manifest[f"elanero/{name}"]
        assert set(frontmatter) == set(header), name
        for field, value in header.items():
            assert frontmatter[field] == value, f"{name}.{field}"
