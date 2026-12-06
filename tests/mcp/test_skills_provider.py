"""The skills provider (design m2.md 3.2, 3.5, 6): digests, load-time refusals, traversal misses,
paging and directories, on temporary skill trees. No SDK is needed."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pdfeditor.mcp import cursor
from pdfeditor.mcp.errors import INVALID_PARAMS, ProtocolFault
from pdfeditor.mcp.skills import MAX_BYTES, MAX_FILES, SkillCatalogue

pytestmark = pytest.mark.desktop_only

BASE = "skill://elanero"


def _header(name: str) -> dict[str, Any]:
    return {"name": name, "description": f"The {name} skill.", "license": "AGPL-3.0-or-later"}


def _skill(root: Path, name: str, files: dict[str, bytes] | None = None) -> Path:
    """A skill folder with a SKILL.md, plus ``files`` (relative paths) inside it."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_bytes(b"# " + name.encode() + b"\n")
    for relative, data in (files or {}).items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return folder


def _tree(tmp_path: Path, names: list[str]) -> tuple[Path, Path]:
    """A skills root with one plain skill per name, and the manifest that names them."""
    root = tmp_path / "skills"
    for name in names:
        _skill(root, name)
    manifest = tmp_path / "skills.json"
    manifest.write_text(
        json.dumps({f"elanero/{name}": _header(name) for name in names}), encoding="utf-8"
    )
    return root, manifest


def _load(root: Path, manifest: Path) -> SkillCatalogue:
    return SkillCatalogue.load(root, manifest)


def _uris(catalogue: SkillCatalogue) -> list[str]:
    return [entry.uri for entry in catalogue.skills]


def _code(call: Any) -> int:
    with pytest.raises(ProtocolFault) as info:
        call()
    return info.value.code


def test_a_skill_is_served_with_its_frontmatter_and_exact_digests(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    raw = b"# Title\r\nbody\n"  # bytes are served as they are, CRLF included
    (root / "pdf-basics" / "references").mkdir()
    (root / "pdf-basics" / "references" / "tool-reference.md").write_bytes(raw)

    catalogue = _load(root, manifest)

    (entry,) = catalogue.skills
    assert entry.uri == f"{BASE}/pdf-basics/SKILL.md"
    assert dict(entry.frontmatter) == _header("pdf-basics")
    by_uri = {item.uri: item for item in entry.resources}
    assert sorted(by_uri) == [
        f"{BASE}/pdf-basics/SKILL.md",
        f"{BASE}/pdf-basics/references/tool-reference.md",
    ]
    tool_reference = by_uri[f"{BASE}/pdf-basics/references/tool-reference.md"]
    assert tool_reference.digest == "sha256:" + hashlib.sha256(raw).hexdigest()
    assert tool_reference.size == len(raw)
    assert catalogue.read(tool_reference.uri) == ("text/markdown", raw.decode("utf-8"))


def test_the_wire_entry_matches_the_served_bytes(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["redaction"])
    wire = _load(root, manifest).get(f"{BASE}/redaction/SKILL.md").to_wire()
    (resource,) = wire["resources"]
    mime, text = _load(root, manifest).read(resource["uri"])
    assert mime == "text/markdown"
    assert resource["digest"] == "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    assert resource["size"] == len(text.encode())
    assert wire["frontmatter"] == _header("redaction")


def test_a_missing_root_gives_an_empty_catalogue(tmp_path: Path) -> None:
    catalogue = _load(tmp_path / "absent", tmp_path / "skills.json")
    assert catalogue.skills == ()
    assert catalogue.entry_uri is None


@pytest.mark.parametrize(
    "payload",
    [
        b'{"elanero/pdf-basics": {"name": "pdf-basics"',  # bad JSON (truncated)
        b'{"elanero/pdf-basics": "\xff\xfe secret"}',  # bad UTF-8
        b'[{"name": "pdf-basics"}]',  # a JSON list, not an object
    ],
    ids=["bad-json", "bad-utf8", "json-list"],
)
def test_a_malformed_manifest_gives_an_empty_catalogue_and_one_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, payload: bytes
) -> None:
    root = tmp_path / "skills"
    _skill(root, "pdf-basics")
    manifest = tmp_path / "skills.json"
    manifest.write_bytes(payload)

    with caplog.at_level(logging.WARNING):
        catalogue = _load(root, manifest)

    assert catalogue.skills == ()
    assert catalogue.entry_uri is None
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert errors[0].getMessage() == (
        "the skills manifest skills.json is malformed; no skill will be served"
    )
    assert "secret" not in caplog.text
    assert "pdf-basics" not in errors[0].getMessage().replace("skills.json", "")


def test_the_entry_uri_is_given_only_when_pdf_basics_loaded(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics", "redaction"])
    assert _load(root, manifest).entry_uri == f"{BASE}/pdf-basics/SKILL.md"
    (tmp_path / "other").mkdir()
    root2, manifest2 = _tree(tmp_path / "other", ["redaction"])
    assert _load(root2, manifest2).entry_uri is None


@pytest.mark.parametrize(
    "case",
    [
        "name_mismatch",
        "no_manifest_entry",
        "no_skill_file",
        "not_markdown",
        "not_utf8",
        "too_many_files",
        "too_large",
    ],
)
def test_a_skill_that_fails_a_check_is_left_out_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    if case == "name_mismatch":
        _skill(root, "bad")
        manifest.write_text(
            json.dumps(
                {"elanero/pdf-basics": _header("pdf-basics"), "elanero/bad": _header("other")}
            ),
            encoding="utf-8",
        )
    elif case == "no_manifest_entry":
        _skill(root, "bad")
    elif case == "no_skill_file":
        (root / "bad").mkdir()
        (root / "bad" / "notes.md").write_bytes(b"x")
        _write_manifest(manifest, "bad")
    elif case == "not_markdown":
        _skill(root, "bad", {"run.py": b"print(1)"})
        _write_manifest(manifest, "bad")
    elif case == "not_utf8":
        _skill(root, "bad", {"extra.md": b"\xff\xfe\x00bad"})
        _write_manifest(manifest, "bad")
    elif case == "too_many_files":
        # SKILL.md counts too: 511 more files make 512 + 1 = 513.
        _skill(root, "bad", {f"f{i:03d}.md": b"x" for i in range(MAX_FILES)})
        _write_manifest(manifest, "bad")
    elif case == "too_large":
        _skill(root, "bad", {"big.md": b"x" * (MAX_BYTES + 1)})
        _write_manifest(manifest, "bad")

    with caplog.at_level(logging.WARNING):
        catalogue = _load(root, manifest)

    assert _uris(catalogue) == [f"{BASE}/pdf-basics/SKILL.md"]
    assert any("bad" in record.getMessage() for record in caplog.records)


def _write_manifest(manifest: Path, *names: str) -> None:
    data = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    for name in names:
        data[f"elanero/{name}"] = _header(name)
    manifest.write_text(json.dumps(data), encoding="utf-8")


def test_a_skill_at_the_limits_is_kept(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, [])
    _skill(root, "full", {f"f{i:03d}.md": b"x" for i in range(MAX_FILES - 1)})
    _write_manifest(manifest, "full")
    (entry,) = _load(root, manifest).skills
    assert len(entry.resources) == MAX_FILES


def test_a_symbolic_link_leaves_the_skill_out(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, [])
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"secret")
    folder = _skill(root, "linked")
    _write_manifest(manifest, "linked")
    try:
        os.symlink(outside, folder / "link.md")
    except OSError:
        pytest.skip("creating a symbolic link needs developer mode on Windows")
    assert _load(root, manifest).skills == ()


@pytest.mark.skipif(sys.platform != "win32", reason="mklink /J makes a Windows junction")
def test_a_junction_leaves_the_skill_out(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, [])
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_bytes(b"secret")
    folder = _skill(root, "linked")
    _write_manifest(manifest, "linked")
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(folder / "j"), str(outside)],
        check=True,
        capture_output=True,
    )
    catalogue = _load(root, manifest)
    assert catalogue.skills == ()
    assert _code(lambda: catalogue.read(f"{BASE}/linked/j/secret.md")) == INVALID_PARAMS


def test_a_file_that_cannot_be_read_leaves_only_its_skill_out(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    _skill(root, "bad", {"broken.md": b"x"})
    _write_manifest(manifest, "bad")
    original = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == "broken.md":
            raise OSError(f"cannot read {self}")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    with caplog.at_level(logging.WARNING):
        catalogue = _load(root, manifest)

    assert _uris(catalogue) == [f"{BASE}/pdf-basics/SKILL.md"]
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].getMessage() == ("agent skill bad is left out: a file could not be read")
    assert "broken.md" not in caplog.text


def test_empty_directories_count_against_the_file_limit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    folder = _skill(root, "bad")
    for index in range(MAX_FILES):  # SKILL.md plus 512 folders is 513 entries
        (folder / f"d{index:03d}").mkdir()
    _write_manifest(manifest, "bad")

    with caplog.at_level(logging.WARNING):
        catalogue = _load(root, manifest)

    assert _uris(catalogue) == [f"{BASE}/pdf-basics/SKILL.md"]
    assert any("bad is left out" in record.getMessage() for record in caplog.records)


def test_traversal_uris_only_miss(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    catalogue = _load(root, manifest)
    bad = [
        f"{BASE}/pdf-basics/../pdf-basics/SKILL.md",
        f"{BASE}/pdf-basics/%2e%2e/SKILL.md",
        f"{BASE}/pdf-basics\\SKILL.md",
        "skill:///etc/passwd",
        f"{BASE}/../../etc/passwd",
    ]
    for uri in bad:
        assert _code(lambda uri=uri: catalogue.read(uri)) == INVALID_PARAMS
        assert _code(lambda uri=uri: catalogue.get(uri)) == INVALID_PARAMS
        assert _code(lambda uri=uri: catalogue.directory(uri, None)) == INVALID_PARAMS


def test_get_and_read_refuse_the_wrong_kind_of_uri(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    catalogue = _load(root, manifest)
    # A folder is not a file, and a file that is not SKILL.md is not a skill.
    assert _code(lambda: catalogue.get(f"{BASE}/pdf-basics")) == INVALID_PARAMS
    assert _code(lambda: catalogue.read(f"{BASE}/pdf-basics")) == INVALID_PARAMS
    assert _code(lambda: catalogue.directory(f"{BASE}/pdf-basics/SKILL.md", None)) == (
        INVALID_PARAMS
    )


def test_directories_list_their_children_with_inode_directory(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics", "redaction"])
    (root / "pdf-basics" / "references").mkdir()
    (root / "pdf-basics" / "references" / "tool-reference.md").write_bytes(b"x")
    catalogue = _load(root, manifest)

    top, next_token = catalogue.directory(BASE, None)
    assert next_token is None
    assert [child.to_wire() for child in top] == [
        {"uri": f"{BASE}/pdf-basics", "name": "pdf-basics", "mimeType": "inode/directory"},
        {"uri": f"{BASE}/redaction", "name": "redaction", "mimeType": "inode/directory"},
    ]
    skill, _ = catalogue.directory(f"{BASE}/pdf-basics", None)
    assert [child.to_wire() for child in skill] == [
        {"uri": f"{BASE}/pdf-basics/SKILL.md", "name": "SKILL.md", "mimeType": "text/markdown"},
        {
            "uri": f"{BASE}/pdf-basics/references",
            "name": "references",
            "mimeType": "inode/directory",
        },
    ]
    nested, _ = catalogue.directory(f"{BASE}/pdf-basics/references", None)
    assert [child.name for child in nested] == ["tool-reference.md"]


def test_directory_children_page_with_a_signed_cursor(tmp_path: Path) -> None:
    files = {f"refs/r{i:03d}.md": b"x" for i in range(105)}
    root, manifest = _tree(tmp_path, [])
    _skill(root, "pdf-basics", files)
    _write_manifest(manifest, "pdf-basics")
    catalogue = _load(root, manifest)
    uri = f"{BASE}/pdf-basics/refs"

    first, token = catalogue.directory(uri, None)
    second, token2 = catalogue.directory(uri, token)

    assert len(first) == 100
    assert [child.name for child in second] == [f"r{i:03d}.md" for i in range(100, 105)]
    assert token2 is None


def test_skills_page_through_all_entries_in_order(tmp_path: Path) -> None:
    names = [f"skill{i:02d}" for i in range(55)]
    root, manifest = _tree(tmp_path, names)
    catalogue = _load(root, manifest)

    first, token = catalogue.list_skills(None)
    second, token2 = catalogue.list_skills(token)

    assert len(first) == 50 and token is not None
    assert [entry.uri for entry in first + second] == [
        f"{BASE}/{name}/SKILL.md" for name in sorted(names)
    ]
    assert token2 is None


def test_bad_and_foreign_cursors_are_invalid_params(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, [f"s{i:02d}" for i in range(55)])
    catalogue = _load(root, manifest)
    _, token = catalogue.list_skills(None)
    assert token is not None

    forged = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
    assert _code(lambda: catalogue.list_skills(forged)) == INVALID_PARAMS
    assert _code(lambda: catalogue.list_skills("not-a-cursor")) == INVALID_PARAMS
    # A cursor from the skills list is not a cursor for a directory, and the reverse.
    assert _code(lambda: catalogue.directory(BASE, token)) == INVALID_PARAMS
    directory_token = cursor.sign({"m": "resources/directory/read", "o": 100, "u": BASE})
    assert _code(lambda: catalogue.list_skills(directory_token)) == INVALID_PARAMS
    negative = cursor.sign({"m": "skills/list", "o": -1})
    assert _code(lambda: catalogue.list_skills(negative)) == INVALID_PARAMS


def test_unknown_uris_are_invalid_params(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, ["pdf-basics"])
    catalogue = _load(root, manifest)
    assert _code(lambda: catalogue.get(f"{BASE}/missing/SKILL.md")) == INVALID_PARAMS
    assert _code(lambda: catalogue.read(f"{BASE}/missing/SKILL.md")) == INVALID_PARAMS


def test_the_message_does_not_echo_the_uri(tmp_path: Path) -> None:
    root, manifest = _tree(tmp_path, [])
    with pytest.raises(ProtocolFault) as info:
        _load(root, manifest).get("skill://elanero/secret-name/SKILL.md")
    assert "secret-name" not in info.value.message
