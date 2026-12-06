"""The frontmatter manifest generator (design m2.md 3.3, D58): the committed file matches it, drift
is caught, and a header that cannot be served is an error. Skills are kept out of the web build."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import make_mcp_skills  # noqa: E402
import web_package  # noqa: E402

pytestmark = pytest.mark.desktop_only

HEADER = "---\nname: {name}\ndescription: A test skill.\nlicense: AGPL-3.0-or-later\n---\n# Body\n"


def _skill(root: Path, name: str, text: str | None = None) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text or HEADER.format(name=name), encoding="utf-8")


def test_the_committed_manifest_matches_the_generator() -> None:
    assert make_mcp_skills.check() == 0


def test_render_is_deterministic_and_keyed_by_skill_path(tmp_path: Path) -> None:
    _skill(tmp_path, "pdf-basics")
    _skill(tmp_path, "redaction")
    first = make_mcp_skills.render(tmp_path)
    assert first == make_mcp_skills.render(tmp_path)
    data = json.loads(first)
    assert list(data) == ["elanero/pdf-basics", "elanero/redaction"]
    assert data["elanero/redaction"] == {
        "name": "redaction",
        "description": "A test skill.",
        "license": "AGPL-3.0-or-later",
    }


def test_no_skills_folder_renders_an_empty_manifest(tmp_path: Path) -> None:
    assert make_mcp_skills.render(tmp_path / "absent") == "{}\n"


def test_drift_is_detected(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    _skill(root, "pdf-basics")
    output = tmp_path / "skills.json"
    output.write_text("{}\n", encoding="utf-8")
    assert make_mcp_skills.check(output, root) == 1
    output.write_text(make_mcp_skills.render(root), encoding="utf-8")
    assert make_mcp_skills.check(output, root) == 0


def test_a_missing_output_fails_the_check(tmp_path: Path) -> None:
    assert make_mcp_skills.check(tmp_path / "absent.json", tmp_path) == 1


def test_name_must_equal_the_folder(tmp_path: Path) -> None:
    _skill(tmp_path, "redaction", HEADER.format(name="other"))
    with pytest.raises(ValueError, match="must equal the folder name"):
        make_mcp_skills.manifest(tmp_path)


def test_a_missing_skill_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "redaction").mkdir()
    with pytest.raises(ValueError, match=r"no SKILL\.md"):
        make_mcp_skills.manifest(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "# No header at all\n",
        "---\nname: x\n# never closed\n",
        "---\n- a list\n- not a mapping\n---\n",
        "---\nname: x\nissued: 2026-01-01\n---\n",  # YAML dates are not JSON
    ],
)
def test_a_header_that_cannot_be_served_is_an_error(tmp_path: Path, text: str) -> None:
    _skill(tmp_path, "x", text)
    with pytest.raises(ValueError):
        make_mcp_skills.manifest(tmp_path)


def test_main_fails_without_writing_when_the_render_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> str:
        raise ValueError("bad header")

    monkeypatch.setattr(make_mcp_skills, "render", refuse)
    output = tmp_path / "out" / "skills.json"
    assert make_mcp_skills.main(["--output", str(output)]) == 1
    assert not output.exists()


def test_skills_stay_out_of_the_web_package() -> None:
    # data/skills/ is added to web_package.EXCLUDED by #880 M2.2, together with the six skills:
    # the exclusion list allows no entry for a path that does not exist yet
    # (test_excluded_entries_exist_in_the_tree). M2.2 flips this to
    # `assert web_package.is_excluded(...)`.
    assert not web_package.is_excluded("data/skills/pdf-basics/SKILL.md")
    assert web_package.is_excluded("data/mcp/skills.json")
