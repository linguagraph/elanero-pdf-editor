"""The Pyodide wheel is attested on main and verified before use (W8.6 F14).

The builder steps attest the wheel only on main, with the write grants on that job alone; the
deploy and perf jobs verify the attestation with ``gh attestation verify`` before they use it.
These scan the workflow text, indentation-aware, so they run on every PR with no PySide6, PyMuPDF
or YAML parser (PyYAML is not in the Pyodide set, and the file must collect there).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ATTEST = "actions/attest-build-provenance@"
MAIN_ONLY = "github.ref == 'refs/heads/main'"
PINNED_ATTEST = re.compile(r"^actions/attest-build-provenance@[0-9a-f]{40}$")
JOB_HEADER = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
STEP_START = re.compile(r"^      - ")
KEY = re.compile(r"^(\s*)([A-Za-z0-9_-]+):(.*)$")


class Step(NamedTuple):
    fields: dict[str, str]  # scalar keys at the step's own level (name, uses, if, ...)
    text: str  # the step's raw lines without comments, for the substring checks


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_comment_or_blank(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def _block(lines: list[str], key: str, indent: int) -> list[str]:
    """The lines under ``key:`` at ``indent``: the later lines indented deeper than it."""
    header = " " * indent + key + ":"
    for start, line in enumerate(lines):
        if line.rstrip() == header:
            body: list[str] = []
            for later in lines[start + 1 :]:
                if not _is_comment_or_blank(later) and _indent(later) <= indent:
                    break
                body.append(later)
            return body
    return []


def _scalar(raw: str) -> str:
    value = re.sub(r"\s+#.*$", "", raw).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def _mapping(lines: list[str]) -> dict[str, str]:
    """The scalar keys of a mapping: the keys at the indentation of its first line."""
    content = [line for line in lines if not _is_comment_or_blank(line)]
    if not content:
        return {}
    indent = _indent(content[0])
    found: dict[str, str] = {}
    for line in content:
        match = KEY.match(line)
        if match and _indent(line) == indent:
            found[match.group(2)] = _scalar(match.group(3))
    return found


def _jobs(text: str) -> dict[str, list[str]]:
    jobs: dict[str, list[str]] = {}
    current: str | None = None
    for line in _block(text.splitlines(), "jobs", 0):
        header = JOB_HEADER.match(line)
        if header:
            current = header.group(1)
            jobs[current] = []
        elif current is not None:
            jobs[current].append(line)
    return jobs


def _permissions(lines: list[str], indent: int) -> dict[str, str]:
    return _mapping(_block(lines, "permissions", indent))


def _steps(job_lines: list[str]) -> list[Step]:
    chunks: list[list[str]] = []
    for line in _block(job_lines, "steps", 4):
        if STEP_START.match(line):
            # Re-indent "      - key: value" so the first key sits at the others' column (8).
            chunks.append([" " * 8 + line[8:]])
        elif chunks and not line.lstrip().startswith("#"):
            chunks[-1].append(line)
    return [Step(_mapping(chunk), "\n".join(chunk)) for chunk in chunks]


def _jobs_granting_attestations_write(text: str) -> set[str]:
    return {
        name
        for name, lines in _jobs(text).items()
        if _permissions(lines, 4).get("attestations") == "write"
    }


def _attest_steps(text: str) -> list[tuple[str, int, Step]]:
    found: list[tuple[str, int, Step]] = []
    for job_name, job_lines in _jobs(text).items():
        for index, step in enumerate(_steps(job_lines)):
            if step.fields.get("uses", "").startswith(ATTEST):
                found.append((job_name, index, step))
    return found


def _verify_index(steps: list[Step]) -> int:
    for index, step in enumerate(steps):
        if "gh attestation verify" in step.text:
            assert "--signer-workflow" in step.text
            return index
    raise AssertionError("no gh attestation verify step")


def _text(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def _job_steps(file_name: str, job_name: str) -> list[Step]:
    return _steps(_jobs(_text(file_name))[job_name])


def test_attest_step_only_in_the_builders_and_only_on_main() -> None:
    expected = {"web-pytest.yml": "web-pytest", "web-deploy.yml": "web-site"}
    for file_name, job_name in expected.items():
        attests = _attest_steps(_text(file_name))
        assert attests, file_name
        assert {job for job, _, _ in attests} == {job_name}, file_name
        for _, _, step in attests:
            assert MAIN_ONLY in step.fields.get("if", ""), file_name
            assert PINNED_ATTEST.match(step.fields["uses"]), step.fields["uses"]
    # No other workflow attests anything.
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name in expected:
            continue
        assert not _attest_steps(_text(path.name)), path.name


def test_attest_step_runs_after_the_wheel_build() -> None:
    for file_name, build in (
        ("web-pytest.yml", "Build the PyMuPDF wasm wheel (route 3)"),
        ("web-deploy.yml", "Build the PyMuPDF wasm wheel (route 3)"),
    ):
        for steps in (_steps(lines) for lines in _jobs(_text(file_name)).values()):
            names = [step.fields.get("name") for step in steps]
            if build not in names:
                continue
            attest = next(
                i for i, step in enumerate(steps) if step.fields.get("uses", "").startswith(ATTEST)
            )
            assert names.index(build) < attest, file_name


def test_write_grants_sit_on_the_attesting_job_and_its_callers_only() -> None:
    assert _jobs_granting_attestations_write(_text("web-pytest.yml")) == {"web-pytest"}
    assert _jobs_granting_attestations_write(_text("web-deploy.yml")) == {"web-site"}
    # A called workflow cannot widen its caller's grants, so each caller grants the same.
    assert _jobs_granting_attestations_write(_text("ci.yml")) == {"web-tests"}
    assert _jobs_granting_attestations_write(_text("docs.yml")) == {"deploy"}
    assert _jobs_granting_attestations_write(_text("release.yml")) == {"ci"}
    for file_name in ("web-pytest.yml", "web-deploy.yml", "ci.yml", "docs.yml", "release.yml"):
        top = _permissions(_text(file_name).splitlines(), 0)
        assert top.get("attestations") != "write", file_name
        assert top.get("id-token") != "write", file_name
    for file_name in ("web-pytest.yml", "web-deploy.yml"):
        for lines in _jobs(_text(file_name)).values():
            perms = _permissions(lines, 4)
            if perms.get("attestations") == "write":
                assert perms.get("id-token") == "write"


def test_perf_reads_attestations_without_write() -> None:
    text = _text("web-perf.yml")
    assert _permissions(_jobs(text)["web-perf"], 4) == {
        "contents": "read",
        "attestations": "read",
    }
    assert _permissions(text.splitlines(), 0) == {"contents": "read"}


def test_web_deploy_verifies_the_wheel_before_it_is_used() -> None:
    steps = _job_steps("web-deploy.yml", "web-site")
    verify = _verify_index(steps)
    use = next(i for i, step in enumerate(steps) if "build_web_wheel.py" in step.text)
    assert verify < use
    assert "--repo" in steps[verify].text


def test_web_perf_verifies_the_wheel_before_it_is_used() -> None:
    steps = _job_steps("web-perf.yml", "web-perf")
    verify = _verify_index(steps)
    use = next(i for i, step in enumerate(steps) if "stage_engine_assets.mjs" in step.text)
    assert verify < use
    assert "--repo" in steps[verify].text
