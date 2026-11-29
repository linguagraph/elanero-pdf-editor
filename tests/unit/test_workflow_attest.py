"""The Pyodide wheel is attested on main and verified before use (W8.6 F14).

The builder steps attest the wheel only on main, with the write grants on that job alone; the
deploy and perf jobs verify the attestation with ``gh attestation verify`` before they use it.
These read the YAML, so they run on every PR with no PySide6 or PyMuPDF.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ATTEST = "actions/attest-build-provenance@"
MAIN_ONLY = "github.ref == 'refs/heads/main'"
PINNED_ATTEST = re.compile(r"^actions/attest-build-provenance@[0-9a-f]{40}$")


def _load(name: str) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return doc


def _jobs_granting_attestations_write(doc: dict[str, Any]) -> set[str]:
    return {
        name
        for name, job in doc["jobs"].items()
        if isinstance(job.get("permissions"), dict)
        and job["permissions"].get("attestations") == "write"
    }


def _attest_steps(doc: dict[str, Any]) -> list[tuple[str, int, dict[str, Any]]]:
    found: list[tuple[str, int, dict[str, Any]]] = []
    for job_name, job in doc["jobs"].items():
        for index, step in enumerate(job.get("steps", [])):
            if str(step.get("uses", "")).startswith(ATTEST):
                found.append((job_name, index, step))
    return found


def _verify_index(steps: list[dict[str, Any]]) -> int:
    for index, step in enumerate(steps):
        if "gh attestation verify" in str(step.get("run", "")):
            assert "--signer-workflow" in str(step["run"])
            return index
    raise AssertionError("no gh attestation verify step")


def test_attest_step_only_in_the_builders_and_only_on_main() -> None:
    expected = {"web-pytest.yml": "web-pytest", "web-deploy.yml": "web-site"}
    for file_name, job_name in expected.items():
        attests = _attest_steps(_load(file_name))
        assert attests, file_name
        assert {job for job, _, _ in attests} == {job_name}, file_name
        for _, _, step in attests:
            assert MAIN_ONLY in str(step.get("if", "")), file_name
            assert PINNED_ATTEST.match(step["uses"]), step["uses"]
    # No other workflow attests anything.
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name in expected:
            continue
        assert not _attest_steps(_load(path.name)), path.name


def test_attest_step_runs_after_the_wheel_build() -> None:
    for file_name, build in (
        ("web-pytest.yml", "Build the PyMuPDF wasm wheel (route 3)"),
        ("web-deploy.yml", "Build the PyMuPDF wasm wheel (route 3)"),
    ):
        doc = _load(file_name)
        for job in doc["jobs"].values():
            names = [s.get("name") for s in job.get("steps", [])]
            if build not in names:
                continue
            attest = next(
                i for i, s in enumerate(job["steps"]) if str(s.get("uses", "")).startswith(ATTEST)
            )
            assert names.index(build) < attest, file_name


def test_write_grants_sit_on_the_attesting_job_and_its_callers_only() -> None:
    assert _jobs_granting_attestations_write(_load("web-pytest.yml")) == {"web-pytest"}
    assert _jobs_granting_attestations_write(_load("web-deploy.yml")) == {"web-site"}
    # A called workflow cannot widen its caller's grants, so each caller grants the same.
    assert _jobs_granting_attestations_write(_load("ci.yml")) == {"web-tests"}
    assert _jobs_granting_attestations_write(_load("docs.yml")) == {"deploy"}
    assert _jobs_granting_attestations_write(_load("release.yml")) == {"ci"}
    for file_name in ("web-pytest.yml", "web-deploy.yml", "ci.yml", "docs.yml", "release.yml"):
        top = _load(file_name).get("permissions", {})
        assert top.get("attestations") != "write", file_name
        assert top.get("id-token") != "write", file_name
    for file_name in ("web-pytest.yml", "web-deploy.yml"):
        for job in _load(file_name)["jobs"].values():
            perms = job.get("permissions", {})
            if perms.get("attestations") == "write":
                assert perms.get("id-token") == "write"


def test_perf_reads_attestations_without_write() -> None:
    doc = _load("web-perf.yml")
    assert doc["jobs"]["web-perf"]["permissions"] == {"contents": "read", "attestations": "read"}
    assert doc["permissions"] == {"contents": "read"}


def test_web_deploy_verifies_the_wheel_before_it_is_used() -> None:
    steps = _load("web-deploy.yml")["jobs"]["web-site"]["steps"]
    verify = _verify_index(steps)
    use = next(i for i, s in enumerate(steps) if "build_web_wheel.py" in str(s.get("run", "")))
    assert verify < use
    assert "--repo" in steps[verify]["run"]


def test_web_perf_verifies_the_wheel_before_it_is_used() -> None:
    steps = _load("web-perf.yml")["jobs"]["web-perf"]["steps"]
    verify = _verify_index(steps)
    use = next(i for i, s in enumerate(steps) if "stage_engine_assets.mjs" in str(s.get("run", "")))
    assert verify < use
    assert "--repo" in steps[verify]["run"]
