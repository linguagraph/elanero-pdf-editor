"""Generate ``src/pdfeditor/data/mcp/skills.json``: the frontmatter of each agent skill.

Design m2.md 3.3, D58.

Each ``src/pdfeditor/data/skills/<name>/SKILL.md`` starts with a YAML header between ``---`` lines.
The header is parsed here, at development time, with PyYAML (a dev dependency), and written as JSON
under the skill's path ``elanero/<name>``. The server reads only this file, so it needs no YAML
parser when frozen. Digests and sizes are not stored: the server computes them from the bytes it
serves, so this file cannot disagree with them. Nothing is hand-edited; run:

    uv run python scripts/make_mcp_skills.py          # rewrite the file
    uv run python scripts/make_mcp_skills.py --check  # exit 1 when it is out of date
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "src" / "pdfeditor" / "data" / "skills"
OUTPUT = ROOT / "src" / "pdfeditor" / "data" / "mcp" / "skills.json"
DELIMITER = "---"


def header(text: str, source: str) -> dict[str, Any]:
    """The YAML header of one SKILL.md, as a mapping that JSON can hold."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0] != DELIMITER:
        raise ValueError(f"{source}: no frontmatter")
    try:
        end = lines.index(DELIMITER, 1)
    except ValueError:
        raise ValueError(f"{source}: frontmatter is not closed") from None
    try:
        data = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError:
        raise ValueError(f"{source}: frontmatter is not valid YAML") from None
    if not isinstance(data, dict):
        raise ValueError(f"{source}: frontmatter is not a mapping")
    try:
        json.dumps(data)
    except TypeError:
        raise ValueError(f"{source}: frontmatter holds a value JSON cannot (a date, say)") from None
    return data


def manifest(root: Path = SKILLS) -> dict[str, Any]:
    """Each skill's frontmatter, keyed by its path ``elanero/<name>``. A name that differs from
    its folder is an error: the server matches a skill by its last path segment (SEP-2640)."""
    result: dict[str, Any] = {}
    if not root.is_dir():
        return result
    for folder in sorted(path for path in root.iterdir() if path.is_dir()):
        skill = folder / "SKILL.md"
        if not skill.is_file():
            raise ValueError(f"{folder.name}: no SKILL.md")
        data = header(skill.read_text(encoding="utf-8"), folder.name)
        if data.get("name") != folder.name:
            raise ValueError(f"{folder.name}: frontmatter name must equal the folder name")
        result[f"elanero/{folder.name}"] = data
    return result


def render(root: Path = SKILLS) -> str:
    return json.dumps(manifest(root), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _read_text(path: Path) -> str:
    # Git may check the file out with CRLF on Windows; the comparison ignores line endings.
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def check(output: Path = OUTPUT, root: Path = SKILLS) -> int:
    fresh = render(root)
    if not output.exists():
        print(f"{output} is missing; run scripts/make_mcp_skills.py", file=sys.stderr)
        return 1
    if _read_text(output) != fresh:
        print(
            f"{output} is out of date with src/pdfeditor/data/skills; "
            "run `uv run python scripts/make_mcp_skills.py`",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the file is out of date")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="file to write or check")
    args = parser.parse_args(argv)
    try:
        if args.check:
            return check(args.output)
        text = render()
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(text.encode("utf-8"))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
