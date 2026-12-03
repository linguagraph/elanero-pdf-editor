"""The file policy refuses every escape before the engine sees a path (design m1.md 2.8, M1.2)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from pdfeditor.mcp.errors import ToolError
from pdfeditor.mcp.paths import MAX_PATH_CHARS, FilePolicy

pytestmark = pytest.mark.desktop_only

WINDOWS = sys.platform == "win32"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    return allowed


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    other = tmp_path / "outside"
    other.mkdir()
    (other / "secret.pdf").write_bytes(b"%PDF-1.4 secret")
    return other


def _refusal(call: Callable[[], object], code: str, reason: str | None, folder: Path) -> None:
    with pytest.raises(ToolError) as info:
        call()
    assert info.value.code == code
    assert info.value.reason == reason
    assert str(folder) not in info.value.message  # the message never carries a path


def test_a_file_inside_the_folder_resolves_to_its_real_path(folder: Path) -> None:
    target = folder / "a.pdf"
    target.write_bytes(b"%PDF-1.4")
    policy = FilePolicy([folder], [])

    assert policy.resolve_read(str(target)) == Path(os.path.realpath(target))


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda f: f"{f}/../outside/secret.pdf", "outside"),
        (lambda f: "relative.pdf", "relative"),
        (lambda f: r"\\server\share\x.pdf", "unc"),
        (lambda f: "//server/share/x.pdf", "unc"),
        (lambda f: "\\\\?\\C:\\x.pdf", "device"),
        (lambda f: "\\\\.\\C:\\x.pdf", "device"),
        (lambda f: "\\??\\C:\\x.pdf", "device"),
        (lambda f: f"{f}/a.pdf:stream", "stream"),
        (lambda f: f"{f}/CON.pdf", "reserved_name"),
        (lambda f: f"{f}/nul.pdf", "reserved_name"),
        (lambda f: f"{f}/x.pdf.", "bad_name"),
        (lambda f: f"{f}/x.pdf ", "bad_name"),
        (lambda f: f"{f}/" + "a" * (MAX_PATH_CHARS + 1) + ".pdf", "too_long"),
        (lambda f: f"{f}/x\x00.pdf", "invalid_char"),
    ],
)
def test_escapes_and_malformed_names_are_refused_with_a_reason(
    folder: Path, outside: Path, make: Callable[[str], str], reason: str
) -> None:
    policy = FilePolicy([folder], [])
    raw = make(str(folder))

    _refusal(lambda: policy.resolve_read(raw), "PATH_NOT_ALLOWED", reason, folder)


def test_a_wrong_suffix_is_an_invalid_argument(folder: Path) -> None:
    policy = FilePolicy([folder], [])

    with pytest.raises(ToolError) as info:
        policy.resolve_read(str(folder / "a.txt"))
    assert (info.value.code, info.value.reason) == ("INVALID_ARGS", "suffix")


def test_an_empty_or_non_string_path_is_an_invalid_argument(folder: Path) -> None:
    policy = FilePolicy([folder], [])

    for raw in ("", 7, None):
        with pytest.raises(ToolError) as info:
            policy.resolve_read(raw)
        assert info.value.code == "INVALID_ARGS"


def test_with_no_allowed_folder_every_path_is_refused(folder: Path) -> None:
    policy = FilePolicy([], [])

    _refusal(
        lambda: policy.resolve_read(str(folder / "a.pdf")),
        "PATH_NOT_ALLOWED",
        "no_allowed_folders",
        folder,
    )


def test_a_symlink_inside_the_folder_pointing_outside_is_refused(
    folder: Path, outside: Path
) -> None:
    link = folder / "link.pdf"
    try:
        os.symlink(outside / "secret.pdf", link)
    except OSError:
        pytest.skip("creating symbolic links needs a privilege this session lacks")
    policy = FilePolicy([folder], [])

    _refusal(lambda: policy.resolve_read(str(link)), "PATH_NOT_ALLOWED", "link", folder)


def test_a_directory_symlink_cannot_lead_out_of_the_folder(folder: Path, outside: Path) -> None:
    try:
        os.symlink(outside, folder / "dirlink", target_is_directory=True)
    except OSError:
        pytest.skip("creating symbolic links needs a privilege this session lacks")
    policy = FilePolicy([folder], [])

    _refusal(
        lambda: policy.resolve_read(str(folder / "dirlink" / "secret.pdf")),
        "PATH_NOT_ALLOWED",
        "link",
        folder,
    )


@pytest.mark.skipif(not WINDOWS, reason="junctions are a Windows feature")
def test_a_junction_inside_the_folder_pointing_outside_is_refused(
    folder: Path, outside: Path
) -> None:
    import _winapi

    _winapi.CreateJunction(str(outside), str(folder / "junction"))
    policy = FilePolicy([folder], [])

    _refusal(
        lambda: policy.resolve_read(str(folder / "junction" / "secret.pdf")),
        "PATH_NOT_ALLOWED",
        "link",
        folder,
    )


@pytest.mark.skipif(not WINDOWS, reason="junctions are a Windows feature")
def test_an_allowed_folder_that_is_itself_a_junction_is_allowed(
    folder: Path, outside: Path, tmp_path: Path
) -> None:
    import _winapi

    target = tmp_path / "target"
    target.mkdir()
    (target / "a.pdf").write_bytes(b"%PDF-1.4")
    junction = tmp_path / "junction"
    _winapi.CreateJunction(str(target), str(junction))
    policy = FilePolicy([junction], [])

    assert policy.resolve_read(str(junction / "a.pdf")).name == "a.pdf"


@pytest.mark.skipif(not WINDOWS, reason="8.3 short names are a Windows feature")
def test_an_eight_point_three_alias_is_refused(folder: Path) -> None:
    policy = FilePolicy([folder], [])

    _refusal(
        lambda: policy.resolve_read(f"{folder}\\PROGRA~1\\a.pdf"),
        "PATH_NOT_ALLOWED",
        "short_name",
        folder,
    )


def test_a_missing_file_is_an_open_failure_without_its_path(folder: Path) -> None:
    policy = FilePolicy([folder], [])

    _refusal(
        lambda: policy.resolve_read(str(folder / "gone.pdf")), "OPEN_FAILED", "missing", folder
    )


def test_read_bytes_refuses_a_file_over_the_limit(folder: Path) -> None:
    (folder / "big.pdf").write_bytes(b"x" * 100)
    policy = FilePolicy([folder], [])

    assert policy.read_bytes(str(folder / "big.pdf"), max_bytes=100) == b"x" * 100
    with pytest.raises(ToolError) as info:
        policy.read_bytes(str(folder / "big.pdf"), max_bytes=99)
    assert info.value.code == "FILE_TOO_LARGE"


def test_a_new_file_needs_an_existing_folder(folder: Path) -> None:
    policy = FilePolicy([folder], [])

    target = policy.resolve_write(str(folder / "new.pdf"), suffixes=(".pdf",))
    assert (target.path.name, target.exists) == ("new.pdf", False)
    _refusal(
        lambda: policy.resolve_write(str(folder / "missing" / "new.pdf"), suffixes=(".pdf",)),
        "PATH_NOT_ALLOWED",
        "missing_parent",
        folder,
    )


def test_an_existing_target_is_refused_unless_its_folder_allows_overwrites(
    folder: Path, tmp_path: Path
) -> None:
    (folder / "taken.pdf").write_bytes(b"%PDF-1.4")
    refused = FilePolicy([folder], [])
    with pytest.raises(ToolError) as info:
        refused.resolve_write(str(folder / "taken.pdf"), suffixes=(".pdf",))
    assert info.value.code == "TARGET_EXISTS"

    allowed = FilePolicy([folder], [folder])
    assert allowed.resolve_write(str(folder / "taken.pdf"), suffixes=(".pdf",)).exists


def test_an_overwrite_folder_must_also_be_an_allowed_folder(folder: Path, tmp_path: Path) -> None:
    stray = tmp_path / "stray"
    stray.mkdir()

    with pytest.raises(ValueError):
        FilePolicy([folder], [stray])


@pytest.mark.skipif(not WINDOWS, reason="UNC folders are refused on Windows")
def test_a_unc_folder_is_refused_at_start_up() -> None:
    with pytest.raises(ValueError):
        FilePolicy([Path(r"\\server\share")], [])


def test_resolve_dir_needs_an_existing_folder(folder: Path) -> None:
    (folder / "a.pdf").write_bytes(b"%PDF-1.4")
    policy = FilePolicy([folder], [])

    assert policy.resolve_dir(str(folder)) == Path(os.path.realpath(folder))
    with pytest.raises(ToolError) as info:
        policy.resolve_dir(str(folder / "a.pdf"))
    assert (info.value.code, info.value.reason) == ("INVALID_ARGS", "not_dir")
