"""The build-job stdio checks (scripts/mcp_stdio_check.py, design m3.md 3.3, M3-1), source tree.

The frozen builds run the same script in CI; here it runs against ``python -m pdfeditor --mcp``, so
a break in the checks themselves shows up on the desktop before a build. The pure logic (argument
parsing, the stream classifiers, the results file) runs without any build; the process checks are
Windows only and skip elsewhere.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import textwrap
from collections.abc import Callable, Sequence
from pathlib import Path

import mcp_stdio_check
import pytest
from mcp_stdio_check import (
    FAIL,
    PASS,
    SKIP,
    Check,
    CheckFailed,
    _host_kill_check,
    _kill_checks,
    _kill_survivors,
    _left_running,
    _parser,
    _snapshot,
    _stderr_checks,
    _tree,
    _wait_none_left,
    main,
    separation_problems,
    target_record,
    usage_problems,
    write_results,
)

pytestmark = pytest.mark.desktop_only

WINDOWS = sys.platform == "win32"
JSON_LINE = b'{"jsonrpc": "2.0", "id": 1, "result": {}}\n'


def _fake(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / name
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return script


@pytest.mark.slow
def test_the_checks_pass_against_the_source_tree(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--source", "--runs", "1"]) == 0
    out = capsys.readouterr().out
    assert "RESULT: OK" in out
    assert "[FAIL]" not in out
    assert "cold start median" in out
    # The stderr checks, discover, round trips, 1 MiB, EOF, stdout, kill and cold start pass
    # everywhere; the host-kill check passes on Windows (the process check is skipped for source).
    assert out.count("[PASS]") == (10 if WINDOWS else 9)


def test_the_quick_checks_open_and_save_the_fixture(
    tmp_path: Path, fixture_pdf: Callable[[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    pdf = fixture_pdf("text_multipage")
    assert main(["--source", "--quick", "--pdf", str(pdf)]) == 0
    out = capsys.readouterr().out
    assert "RESULT: OK" in out
    assert "open_document, then save_as to a real path" in out
    assert "round trips" not in out  # the 1,000 trips are not in the quick run


def test_the_results_file_records_each_check(
    tmp_path: Path, fixture_pdf: Callable[[str], Path]
) -> None:
    results = tmp_path / "out" / "results.json"
    pdf = fixture_pdf("text_multipage")
    assert main(["--source", "--quick", "--pdf", str(pdf), "--results", str(results)]) == 0
    record = json.loads(results.read_text(encoding="utf-8"))
    assert record["mode"] == "quick"
    assert set(record) >= {"generated", "commit", "windows", "node", "targets"}
    (target,) = record["targets"]
    assert target["name"] == "source (python -m pdfeditor)"
    assert target["passed"] is True
    names = [check["name"] for check in target["checks"]]
    assert names[:2] == ["stderr warning", "usage error"]
    assert "open and save" in names
    assert all(check["status"] in (PASS, SKIP) for check in target["checks"])


def test_a_missing_build_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--exe", str(tmp_path / "missing.exe")]) == 1
    out = capsys.readouterr().out
    assert "no such file" in out
    assert "RESULT: FAILED" in out


def test_a_run_needs_a_target() -> None:
    with pytest.raises(SystemExit) as stop:
        main([])
    assert stop.value.code == 2


def test_quick_needs_a_pdf_that_exists(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--source", "--quick", "--pdf", str(tmp_path / "absent.pdf")])
    assert stop.value.code == 2


def test_argument_parsing() -> None:
    options = _parser().parse_args(
        ["--exe", "a.exe", "--exe", "b.exe", "--quick", "--pdf", "x.pdf", "--results", "r.json"]
    )
    assert options.exe == ["a.exe", "b.exe"]
    assert options.quick is True
    assert str(options.pdf) == "x.pdf"
    assert str(options.results) == "r.json"
    defaults = _parser().parse_args(["--source"])
    assert defaults.quick is False and defaults.results is None and defaults.runs == 5
    assert defaults.pdf.name == "text_multipage.pdf"


def test_separation_is_clean_when_stdout_is_json_and_the_marker_is_on_stderr() -> None:
    assert separation_problems([JSON_LINE], "warning: 'x' does not exist; skipped", "skipped") == []


def test_a_stray_stdout_line_is_a_problem() -> None:
    problems = separation_problems([JSON_LINE, b"stray print\n"], "", None)
    assert problems == ["1 stdout line(s) are not JSON-RPC"]


def test_a_missing_marker_on_stderr_is_a_problem() -> None:
    assert separation_problems([JSON_LINE], "", "skipped") == ["stderr does not carry 'skipped'"]


def test_a_usage_error_needs_exit_two_a_message_and_no_stdout() -> None:
    assert usage_problems(2, [], "a folder is relative") == []
    assert usage_problems(1, [], "message") == ["exit code 1, expected 2"]
    assert usage_problems(2, [], "  ") == ["stderr is empty"]
    assert usage_problems(2, [JSON_LINE], "message") == ["stdout is not empty"]


def test_the_process_tree_follows_parents_and_not_siblings() -> None:
    procs = {10: (1, "a"), 11: (10, "a"), 12: (11, "a"), 13: (99, "a")}
    assert _tree(10, procs) == {10, 11, 12}


def test_a_target_record_is_failed_by_one_failed_check(tmp_path: Path) -> None:
    exe = tmp_path / "Elanero.exe"
    exe.write_bytes(b"x" * (2 << 20))
    passed = target_record("t", str(exe), [Check("a", PASS, "ok")])
    failed = target_record("t", str(exe), [Check("a", PASS, "ok"), Check("b", FAIL, "no")])
    assert passed["passed"] is True and failed["passed"] is False
    assert passed["size_mb"] == 2.0
    assert passed["checks"] == [{"name": "a", "status": PASS, "detail": "ok", "data": {}}]
    assert "size_mb" not in target_record("t", str(tmp_path / "gone.exe"), [])


def test_the_results_file_has_its_header(tmp_path: Path) -> None:
    target = target_record("t", None, [Check("a", SKIP, "skipped")])
    results = tmp_path / "nested" / "r.json"
    write_results(results, "full", [target])
    record = json.loads(results.read_text(encoding="utf-8"))
    assert record["mode"] == "full"
    assert record["windows"] and "generated" in record and "node" in record
    assert record["targets"][0]["checks"][0]["status"] == SKIP


def test_a_build_without_the_warning_fails_the_stderr_check(tmp_path: Path) -> None:
    fake = _fake(tmp_path, "silent.py", "import sys\n")  # exits at once, no warning
    with pytest.raises(CheckFailed, match="does not carry"):
        _stderr_checks([sys.executable, str(fake)], tmp_path)


def test_a_build_that_writes_stray_stdout_fails_the_stderr_check(tmp_path: Path) -> None:
    fake = _fake(
        tmp_path,
        "stray.py",
        """
        import sys
        sys.stderr.write("'missing-folder' does not exist; skipped\\n")
        print("not a protocol line", flush=True)
        """,
    )
    with pytest.raises(CheckFailed, match="not JSON-RPC"):
        _stderr_checks([sys.executable, str(fake)], tmp_path)


def test_a_reused_pid_is_not_killed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A fake process table: pid 4242 is still running, but Windows has reused it, so its creation
    # time (222) differs from the one this check recorded when it first saw the pid (111).
    killed: list[int] = []
    creation: dict[int, int] = {4242: 222}
    monkeypatch.setattr("mcp_stdio_check._left_running", lambda tree, image: set(tree))
    monkeypatch.setattr("mcp_stdio_check._creation_time", lambda pid: creation.get(pid))
    monkeypatch.setattr("mcp_stdio_check.os.kill", lambda pid, sig: killed.append(pid))

    _kill_survivors({4242}, {4242: 111})
    assert killed == []
    assert "was reused" in capsys.readouterr().err

    creation[4242] = 111  # the same process as first seen: it is this check's own, so it dies
    _kill_survivors({4242}, {4242: 111})
    assert killed == [4242]


@pytest.mark.skipif(not WINDOWS, reason="the process check reads the Windows process table")
def test_the_process_check_finds_a_child_and_none_after_it_ends() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        procs = _snapshot()
        tree = _tree(child.pid, procs)
        assert child.pid in _left_running(tree, sys.executable)
        child.kill()
        child.wait()
        assert _wait_none_left({child.pid}, sys.executable, 5.0) == set()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


@pytest.mark.skipif(not WINDOWS, reason="the process check reads the Windows process table")
def test_a_build_that_leaves_a_child_fails_the_kill_check(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    fake = _fake(
        tmp_path,
        "leaky.py",
        """
        import json, subprocess, sys
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # no pipes: only the process check may fail, not the EOF check
        with open(sys.argv[1], "w", encoding="utf-8") as handle:
            handle.write(str(child.pid))
        for line in sys.stdin:
            request = json.loads(line)
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": {}}), flush=True)
        """,
    )
    try:
        with pytest.raises(CheckFailed, match="still run after the kill"):
            # The whole tree counts (no image filter): the leaked child's image is not assumed.
            _kill_checks([sys.executable, str(fake), str(pidfile)], tmp_path, filter_by_image=False)
    finally:
        if pidfile.exists():
            with contextlib.suppress(OSError):
                os.kill(int(pidfile.read_text(encoding="utf-8")), signal.SIGTERM)


@pytest.mark.skipif(not WINDOWS, reason="the host-kill check reads the Windows process table")
def test_a_host_whose_build_never_starts_fails_the_host_kill_check(tmp_path: Path) -> None:
    host = _fake(
        tmp_path,
        "idle_host.py",
        """
        import time
        print("started", flush=True)
        time.sleep(3600)  # says started but never starts a child
        """,
    )
    with pytest.raises(CheckFailed, match="did not appear"):
        _host_kill_check(host, [], sys.executable, expected=1, child_seconds=1.0)


@pytest.mark.skipif(not WINDOWS, reason="the host-kill check reads the Windows process table")
def test_a_host_that_starts_its_build_passes_the_host_kill_check(tmp_path: Path) -> None:
    host = _fake(
        tmp_path,
        "spawning_host.py",
        """
        import subprocess, sys, time
        print("started", flush=True)
        time.sleep(0.5)  # the build's child appears a moment after "started"
        child = subprocess.Popen(  # kept referenced: a dropped pipe would end the child at once
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # its stdin is the host's pipe: it exits when the host is killed
        time.sleep(3600)
        """,
    )
    check = _host_kill_check(host, [], sys.executable, expected=1, child_seconds=5.0)
    assert check.status == PASS


def test_a_relative_exe_is_resolved_to_an_absolute_path_before_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The build sits under a relative path, as in the CI command (dist/Elanero.exe). The spawn
    # step is replaced by a recorder, so no real exe is needed and the path it receives is seen.
    build = tmp_path / "dist" / "Elanero.exe"
    build.parent.mkdir()
    build.write_bytes(b"x")
    monkeypatch.chdir(tmp_path)
    seen: list[list[str]] = []

    def record(
        command: Sequence[str] | None, folder: Path, node: bool, runs: int, report: list[Check]
    ) -> None:
        assert command is not None
        seen.append(list(command))
        report.append(Check("spawn", PASS, "recorded"))

    monkeypatch.setattr(mcp_stdio_check, "_check_build", record)
    assert main(["--exe", "dist/Elanero.exe"]) == 0
    (command,) = seen
    assert Path(command[0]).is_absolute()
    assert Path(command[0]) == build.resolve()
