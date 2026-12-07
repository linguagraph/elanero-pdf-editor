"""The Claude Desktop bundle (MCPB) built from a folder build: manifest, layout, size, determinism
(m3.md 4 and 9). The real bundle is built and size-checked by the CI build job."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.desktop_only

ROOT = Path(__file__).resolve().parents[2]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mcpb():
    return load("mcpb_package")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A fake folder build: the exe, the Python DLL and two more files, nested."""
    root = tmp_path / "Elanero"
    (root / "_internal" / "data").mkdir(parents=True)
    (root / "Elanero.exe").write_bytes(b"MZ fake exe")
    (root / "_internal" / "python312.dll").write_bytes(b"fake dll")
    (root / "_internal" / "base.pyc").write_bytes(b"pyc")
    (root / "_internal" / "data" / "x.bin").write_bytes(b"x" * 1000)
    return root


def read_manifest(bundle: Path) -> dict[str, Any]:
    with zipfile.ZipFile(bundle) as zf:
        return json.loads(zf.read("manifest.json").decode("utf-8"))


def test_manifest_has_the_required_fields_and_types(mcpb, folder, tmp_path) -> None:
    bundle = mcpb.pack(folder, tmp_path / "out" / "Elanero-1.0-x64.mcpb", "1.0")
    data = read_manifest(bundle)
    assert data["manifest_version"] == "0.3"
    assert data["name"] == "elanero"
    assert data["version"] == "1.0"
    assert isinstance(data["description"], str)
    assert data["author"]["name"] == "Elanero"
    assert data["icon"] == "icon.png"
    assert data["server"]["type"] == "binary"
    assert data["server"]["entry_point"] == "server/Elanero.exe"
    assert data["compatibility"] == {"platforms": ["win32"]}
    assert data["tools_generated"] is False
    mcpb.check_manifest(data)  # the rules the verify step applies


def test_server_args_keep_their_order_and_placeholders(mcpb, folder, tmp_path) -> None:
    data = read_manifest(mcpb.pack(folder, tmp_path / "a.mcpb", "1.0"))
    config = data["server"]["mcp_config"]
    assert config["args"] == [
        "--mcp",
        "--allow-dir",
        "${user_config.allowed_directories}",
        "--allow-overwrite",
        "${user_config.overwrite_directories}",
    ]
    assert config["platform_overrides"]["win32"]["command"] == "${__dirname}/server/Elanero.exe"


def test_user_config_has_both_folder_entries(mcpb, folder, tmp_path) -> None:
    config = read_manifest(mcpb.pack(folder, tmp_path / "a.mcpb", "1.0"))["user_config"]
    allowed = config["allowed_directories"]
    assert allowed["type"] == "directory" and allowed["multiple"] is True
    assert allowed["required"] is True and "default" not in allowed
    overwrite = config["overwrite_directories"]
    assert overwrite["type"] == "directory" and overwrite["multiple"] is True
    assert overwrite["required"] is False


def test_tool_names_equal_the_shipped_tool_list(mcpb, folder, tmp_path) -> None:
    shipped = json.loads(mcpb.TOOLS.read_text(encoding="utf-8"))["tools"]
    tools = read_manifest(mcpb.pack(folder, tmp_path / "a.mcpb", "1.0"))["tools"]
    names = [tool["name"] for tool in tools]
    assert names == sorted(tool["name"] for tool in shipped)
    assert len(names) == len(set(names)) > 0


def test_zip_layout(mcpb, folder, tmp_path) -> None:
    bundle = mcpb.pack(folder, tmp_path / "a.mcpb", "1.0")
    with zipfile.ZipFile(bundle) as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "icon.png"} <= names
        assert "server/Elanero.exe" in names
        assert "server/_internal/python312.dll" in names
        assert "server/_internal/data/x.bin" in names
        # Everything but the two root files is under server/, and nothing else is added.
        assert all(name.startswith("server/") for name in names - {"manifest.json", "icon.png"})
        assert zf.read("icon.png") == mcpb.ICON.read_bytes()
        assert zf.read("server/Elanero.exe") == b"MZ fake exe"


def test_every_entry_is_deflated(mcpb, folder, tmp_path) -> None:
    bundle = mcpb.pack(folder, tmp_path / "a.mcpb", "1.0")
    with zipfile.ZipFile(bundle) as zf:
        assert {info.compress_type for info in zf.infolist()} == {zipfile.ZIP_DEFLATED}


def test_two_packs_of_the_same_folder_are_identical(mcpb, folder, tmp_path) -> None:
    first = mcpb.pack(folder, tmp_path / "one" / "a.mcpb", "1.0")
    second = mcpb.pack(folder, tmp_path / "two" / "a.mcpb", "1.0")
    assert first.read_bytes() == second.read_bytes()


def test_the_size_check_refuses_an_oversized_bundle(mcpb, folder, tmp_path) -> None:
    out = tmp_path / "big.mcpb"
    with pytest.raises(mcpb.BundleError, match="over the"):
        mcpb.pack(folder, out, "1.0", budget_mb=0.0001)
    assert not out.exists()  # nothing is left behind when the check fails
    assert not (tmp_path / "big.mcpb.tmp").exists()


def test_a_folder_without_the_exe_is_refused(mcpb, tmp_path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(mcpb.BundleError, match="build the folder first"):
        mcpb.pack(empty, tmp_path / "a.mcpb", "1.0")


def test_a_folder_without_the_python_dll_is_refused(mcpb, folder, tmp_path) -> None:
    (folder / "_internal" / "python312.dll").unlink()
    with pytest.raises(mcpb.BundleError, match="python3NN"):
        mcpb.pack(folder, tmp_path / "a.mcpb", "1.0")


def test_the_stable_abi_stub_alone_is_refused(mcpb, folder, tmp_path) -> None:
    (folder / "_internal" / "python312.dll").unlink()
    (folder / "_internal" / "python3.dll").write_bytes(b"stub")
    with pytest.raises(mcpb.BundleError, match="python3NN"):
        mcpb.pack(folder, tmp_path / "a.mcpb", "1.0")


@pytest.mark.parametrize(
    "change",
    [
        ("manifest_version", "0.2"),
        ("name", None),
        ("server", "type", "node"),
        ("user_config", "allowed_directories", "default", "C:/Users"),
        ("user_config", "allowed_directories", "required", False),
        ("user_config", "overwrite_directories", "required", True),
        ("compatibility", "platforms", ["win32", "darwin"]),
    ],
)
def test_the_manifest_rules_refuse_a_broken_manifest(mcpb, change) -> None:
    data = mcpb.manifest("1.0", mcpb.tools())
    if change[0] == "manifest_version":
        data["manifest_version"] = change[1]
    elif change[0] == "name":
        data["name"] = None
    elif change[0] == "server":
        data["server"]["type"] = change[2]
    elif change[0] == "user_config":
        data["user_config"][change[1]][change[2]] = change[3]
    else:
        data["compatibility"]["platforms"] = change[2]
    with pytest.raises(mcpb.BundleError):
        mcpb.check_manifest(data)


def test_the_generated_manifest_passes_its_own_rules(mcpb) -> None:
    mcpb.check_manifest(mcpb.manifest("1.0", mcpb.tools()))


def test_build_exe_refuses_mcpb_with_onedir() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_exe.py"), "--mcpb", "--onedir"],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 2
    assert "--mcpb packs the folder build" in result.stderr


def test_the_packaging_script_is_in_the_install_test_list() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import ci_changes

        assert ci_changes.classify(["scripts/mcpb_package.py"])["packaging"] is True
    finally:
        sys.path.remove(str(ROOT / "scripts"))
