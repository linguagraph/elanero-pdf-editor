"""The stdio checks of the MCP server, run against a build (design m3.md 2.6, 3.3, D45).

The build job runs it on both frozen builds after the ``--all`` build::

    uv run python scripts/mcp_stdio_check.py --node \
        --exe dist/Elanero.exe --exe dist/Elanero/Elanero.exe

Each target gets the carried checks: discover and ``tools/list``, 1,000 round trips, a 1 MiB line,
stdout carrying only JSON-RPC, EOF exit 0, the kill check (stdout reaches EOF within 5 s after the
process is killed with stdin still open), the process check (no process of the build left after
the kill), the host-kill check (the host that started the build is killed; its build tree ends
within 10 s), the stderr separation check (a warning and a usage error go to stderr, stdout stays
JSON-RPC) and the Node spawn (with ``--node``). It also prints the cold start, which is measured and
not gated. ``--source`` checks ``python -m pdfeditor``. ``--quick`` runs the checks that the
installed copies need: no 1,000 trips, no 1 MiB line, no kill cases, and one open and save. The
desktop tests import :class:`StdioServer` from here, so one driver serves both.

``--results <file.json>`` writes one record per target (each check's status and numbers, the exe's
size and time, the commit, Windows and Node). The printed output is the same with or without it.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import queue
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, ClassVar

PROTOCOL = "2026-07-28"  # the modern era; server/discover and every request carry the envelope
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "driver", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
ROOT = Path(__file__).resolve().parent.parent
NODE_CHECK = ROOT / "tests" / "mcp" / "node_spawn.mjs"  # a test tool, kept with the tests
HOST_CHECK = ROOT / "tests" / "mcp" / "exe_host.py"  # the host of the host-kill check
QUICK_PDF = ROOT / "tests" / "fixtures" / "generated" / "text_multipage.pdf"
ROUND_TRIPS = 1000
ROUND_TRIP_SECONDS = 60  # the budget of the round trips (test_thousand_requests_in_order)
EOF_SECONDS = 5.0  # the kill check: stdout reaches EOF this soon after the kill
PROCESS_SECONDS = 5.0  # the process check: no process of the build left this soon after the kill
HOST_SECONDS = 10.0  # the host-kill check: the build tree ends this soon after the host is killed
CHILD_SECONDS = 10.0  # the host-kill check: the build's processes appear this soon after "started"
MIB = 1 << 20
_READ_TIMEOUT = 30.0
_WARNING = "does not exist; skipped"  # the log line of stdio.py for a missing --allow-dir
_EXIT_USAGE = 2  # stdio.py: a usage error (the same code argparse uses)
PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


class CheckFailed(Exception):
    """One check of one build failed; the message says which and why."""


@dataclass
class Check:
    """One check's outcome: PASS, FAIL or SKIP, a line for the console, and its measured numbers."""

    name: str
    status: str
    detail: str
    data: dict[str, Any] = field(default_factory=dict)


class StdioServer:
    """A running server process. Use as a context manager; the exit closes stdin and waits."""

    def __init__(self, args: Sequence[str] = (), command: Sequence[str] | None = None) -> None:
        self._argv = [*(command or [sys.executable, "-m", "pdfeditor"]), "--mcp", *args]
        self.proc: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._stderr: list[bytes] = []
        self.raw: list[bytes] = []  # every stdout line as sent, for the stdout-only check
        self._threads: list[threading.Thread] = []
        self._next_id = 0

    def __enter__(self) -> StdioServer:
        self.proc = subprocess.Popen(
            self._argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self.proc.stdout is not None and self.proc.stderr is not None
        for target, stream in (
            (self._pump_stdout, self.proc.stdout),
            (self._drain_stderr, self.proc.stderr),
        ):
            thread = threading.Thread(target=target, args=(stream,), daemon=True)
            thread.start()
            self._threads.append(thread)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close_stdin()
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        for thread in self._threads:  # the pipes are read to their end, so the checks see it all
            thread.join(timeout=10)

    def _pump_stdout(self, stream: Any) -> None:
        for line in iter(stream.readline, b""):
            self.raw.append(line)
            self._lines.put(line)
        self._lines.put(None)  # EOF: every writer is gone

    def _drain_stderr(self, stream: Any) -> None:
        for line in iter(stream.readline, b""):
            self._stderr.append(line)

    @property
    def stderr(self) -> str:
        return b"".join(self._stderr).decode("utf-8", errors="replace")

    def send(self, message: dict[str, Any]) -> None:
        self.send_raw(json.dumps(message).encode("utf-8") + b"\n")

    def send_raw(self, data: bytes) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def read(self, timeout: float = _READ_TIMEOUT) -> dict[str, Any]:
        """The next stdout line as JSON. Raises ``EOFError`` once stdout has closed."""
        line = self._lines.get(timeout=timeout)
        if line is None:
            raise EOFError("stdout closed")
        return json.loads(line)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send one request and return its answer (the next line; the driver never pipelines)."""
        self._next_id += 1
        self.send({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params or {}})
        answer = self.read()
        if answer.get("id") != self._next_id:
            raise CheckFailed(f"answer {answer.get('id')} to request {self._next_id}")
        return answer

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request(
            "tools/call", {"_meta": ENVELOPE, "name": name, "arguments": arguments or {}}
        )

    def discover(self) -> dict[str, Any]:
        return self.request("server/discover", {"_meta": ENVELOPE})

    def kill(self) -> None:
        assert self.proc is not None
        self.proc.kill()

    def expect_eof(self, timeout: float) -> bool:
        """True when stdout reaches EOF within ``timeout`` seconds: every writer is gone."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self._lines.get(timeout=max(deadline - time.monotonic(), 0.0))
            except queue.Empty:
                return False
            if line is None:
                return True

    def close_stdin(self) -> None:
        if self.proc is not None and self.proc.stdin is not None and not self.proc.stdin.closed:
            with contextlib.suppress(BrokenPipeError):
                self.proc.stdin.close()

    def wait(self, timeout: float = 30.0) -> int:
        assert self.proc is not None
        return self.proc.wait(timeout=timeout)


def cold_start_samples(
    args: Sequence[str] = (), runs: int = 5, command: Sequence[str] | None = None
) -> list[float]:
    """Seconds from spawn to the first ``server/discover`` answer, one per process (M6.4)."""
    samples: list[float] = []
    for _ in range(runs):
        began = time.perf_counter()
        with StdioServer(args, command) as server:
            server.discover()
            samples.append(time.perf_counter() - began)
    return samples


def cold_start_median(
    args: Sequence[str] = (), runs: int = 5, command: Sequence[str] | None = None
) -> float:
    """Median seconds from spawn to the first ``server/discover`` answer (printed, not gated)."""
    return statistics.median(cold_start_samples(args, runs, command))


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailed(message)


def _is_jsonrpc(line: bytes) -> bool:
    try:
        return bool(json.loads(line).get("jsonrpc") == "2.0")
    except (ValueError, AttributeError):
        return False


def separation_problems(stdout: Sequence[bytes], stderr: str, marker: str | None) -> list[str]:
    """Why a run breaks the stream rule (D41): stdout carries only JSON-RPC lines, and a log line
    or a warning (``marker``, when given) is on stderr. An empty list means the run is clean."""
    problems: list[str] = []
    stray = [line for line in stdout if not _is_jsonrpc(line)]
    if stray:
        problems.append(f"{len(stray)} stdout line(s) are not JSON-RPC")
    if marker is not None and marker not in stderr:
        problems.append(f"stderr does not carry {marker!r}")
    return problems


def usage_problems(code: int, stdout: Sequence[bytes], stderr: str) -> list[str]:
    """Why a usage error is not the right answer: exit 2, a message on stderr, nothing on stdout."""
    problems = [] if code == _EXIT_USAGE else [f"exit code {code}, expected {_EXIT_USAGE}"]
    if not stderr.strip():
        problems.append("stderr is empty")
    if stdout:
        problems.append("stdout is not empty")
    return problems


def _stderr_checks(command: Sequence[str] | None, folder: Path) -> list[Check]:
    """Check (c): the warning for a missing folder and the usage error for a relative one. Each
    run's stdout is JSON-RPC only and its messages are on stderr."""
    missing = folder / "missing-folder"
    with StdioServer(["--allow-dir", str(folder), "--allow-dir", str(missing)], command) as server:
        server.close_stdin()  # the warning comes at start-up; no request is needed to see it
        code = server.wait(timeout=30)
    problems = separation_problems(server.raw, server.stderr, _WARNING)
    _require(not problems and code == 0, f"missing folder: {problems or f'exit {code}'}")
    warning = Check("stderr warning", PASS, f"'{missing.name}' {_WARNING} on stderr; stdout clean")

    base = list(command or [sys.executable, "-m", "pdfeditor"])
    run = subprocess.run(
        [*base, "--mcp", "--allow-dir", "relative-folder"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    problems = usage_problems(run.returncode, run.stdout.splitlines(True), run.stderr.decode())
    _require(not problems, f"relative folder: {problems}")
    usage = Check("usage error", PASS, "relative --allow-dir: exit 2, message on stderr, no stdout")
    return [warning, usage]


def _image_path(kernel: Any, pid: int) -> str:
    """The full image path of a process, normalised, or "" when Windows will not say."""
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        import ctypes

        size = ctypes.c_ulong(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return os.path.normcase(buffer.value)
        return ""
    finally:
        kernel.CloseHandle(handle)


def _snapshot() -> dict[int, tuple[int, str]]:
    """Every process as pid -> (parent pid, image path). Windows only, through ctypes (the script
    has no dependency); on other systems it is empty and the process checks are skipped."""
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_: ClassVar[list[tuple[str, Any]]] = [  # PROCESSENTRY32W
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.OpenProcess.restype = wintypes.HANDLE
    snap = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, ctypes.c_void_p(-1).value):
        raise OSError("CreateToolhelp32Snapshot failed")
    procs: dict[int, tuple[int, str]] = {}
    entry = ProcessEntry()
    entry.dwSize = ctypes.sizeof(ProcessEntry)
    more = kernel.Process32FirstW(snap, ctypes.byref(entry))
    while more:
        pid = entry.th32ProcessID
        procs[pid] = (entry.th32ParentProcessID, _image_path(kernel, pid))
        more = kernel.Process32NextW(snap, ctypes.byref(entry))
    kernel.CloseHandle(snap)
    return procs


def _tree(root: int, procs: dict[int, tuple[int, str]]) -> set[int]:
    """The root and every process it started (a child keeps its pid after its parent ends)."""
    tree = {root}
    grew = True
    while grew:
        grew = False
        for pid, (parent, _) in procs.items():
            if parent in tree and pid not in tree:
                tree.add(pid)
                grew = True
    return tree


def _left_running(tree: set[int], image: str | None) -> set[int]:
    """The processes of ``tree`` still running. With an ``image`` (a build), only those running
    that exe count, so a copy of the build the owner runs by hand is never counted; a source run
    (``image`` None) counts every process of the tree."""
    wanted = None if image is None else os.path.normcase(os.path.abspath(image))
    procs = _snapshot()
    return {pid for pid in tree if pid in procs and (wanted is None or procs[pid][1] == wanted)}


def _wait_none_left(tree: set[int], image: str | None, seconds: float) -> set[int]:
    """Poll until no process of ``tree`` runs (see :func:`_left_running`), for up to ``seconds``."""
    deadline = time.monotonic() + seconds
    left = _left_running(tree, image)
    while left and time.monotonic() < deadline:
        time.sleep(0.2)
        left = _left_running(tree, image)
    return left


def _creation_time(pid: int) -> int | None:
    """The creation time of ``pid`` as a FILETIME integer, or None when Windows will not say (the
    process has ended, or it cannot be opened). With the pid it identifies one process: a pid that
    Windows reuses for another process has a different creation time."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        ok = kernel.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        )
        if not ok:
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def _remember(tree: set[int], started: dict[int, int]) -> None:
    """Record the creation time of each process of ``tree`` not yet in ``started``, at the first
    sight of it. A process whose time cannot be read is left out, so it is never killed."""
    for pid in tree:
        if pid not in started:
            created = _creation_time(pid)
            if created is not None:
                started[pid] = created


def _kill_survivors(tree: set[int], started: dict[int, int]) -> None:
    """Kill what a failed check left running. Only the processes of ``tree``, which this check
    started (its own server or host and their children), are touched; nothing else is. A pid is
    killed only when it still has the creation time recorded when this check first saw it, so a
    pid reused by an unrelated process is left alone."""
    for pid in _left_running(tree, None):
        created = _creation_time(pid)
        if pid not in started or created is None:
            sys.stderr.write(f"warning: not killing pid {pid}: its start time is unknown\n")
            continue
        if created != started[pid]:
            sys.stderr.write(f"warning: not killing pid {pid}: the pid was reused\n")
            continue
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)  # on Windows this is TerminateProcess


def _counted(tree: set[int], procs: dict[int, tuple[int, str]], image: str | None) -> set[int]:
    """The processes of ``tree`` that run ``image`` (normalised); every process when it is None.
    A venv launcher starts the real interpreter as a child with another image, so a source run
    counts the tree, while a build (one image for its bootloader and child) counts its own exe."""
    wanted = None if image is None else os.path.normcase(os.path.abspath(image))
    return {pid for pid in tree if pid in procs and (wanted is None or procs[pid][1] == wanted)}


def _wait_for_children(
    root: int, expected: int, seconds: float, image: str | None, started: dict[int, int]
) -> set[int]:
    """The tree of ``root`` once it holds ``expected`` processes below it that run ``image``, or
    the last tree seen when ``seconds`` pass first. A one-file bootloader starts its child a moment
    after it starts, so the tree is polled rather than read once. Each process is recorded in
    ``started`` at the poll that first sees it."""
    deadline = time.monotonic() + seconds
    procs = _snapshot()
    tree = _tree(root, procs)
    _remember(tree, started)
    while _below(root, tree, procs, image) < expected and time.monotonic() < deadline:
        time.sleep(0.2)
        procs = _snapshot()
        tree = _tree(root, procs)
        _remember(tree, started)
    return tree


def _below(root: int, tree: set[int], procs: dict[int, tuple[int, str]], image: str | None) -> int:
    """How many processes below ``root`` in ``tree`` run ``image`` (every one when it is None)."""
    return len(_counted(tree - {root}, procs, image))


def _host_kill_check(
    host_script: Path,
    argv: Sequence[str],
    image: str | None,
    expected: int,
    child_seconds: float = CHILD_SECONDS,
) -> Check:
    """Check (e), host kill: the host starts the build named by ``argv`` and says ``started``. Its
    tree must hold ``expected`` processes below the host (the build's tree after discover) within
    ``child_seconds``; only then is the host killed, and its build tree must end within 10 s. A
    host whose build never starts fails the check, so a missing child cannot pass it."""
    host = subprocess.Popen(
        [sys.executable, str(host_script), *argv],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    tree: set[int] = set()
    started: dict[int, int] = {}
    try:
        assert host.stdout is not None
        _require(host.stdout.readline().strip() == b"started", "the host did not start the build")
        tree = _wait_for_children(host.pid, expected, child_seconds, image, started)
        seen = _below(host.pid, tree, _snapshot(), image)
        _require(
            seen >= expected,
            f"the build's processes did not appear within {child_seconds:g} s "
            f"(expected {expected}, saw {seen})",
        )
        host.kill()  # TerminateProcess on Windows: the host's pipes close with it
        host.wait(timeout=30)
        left = _wait_none_left(tree, image, HOST_SECONDS)
        _require(not left, f"the build outlived its killed host: {sorted(left)}")
        return Check("host-kill", PASS, "the build tree ended within 10 s of its host's kill")
    finally:
        if host.poll() is None:
            host.kill()
            host.wait()
        _kill_survivors(tree, started)


def _kill_checks(
    command: Sequence[str] | None, folder: Path, *, filter_by_image: bool = True
) -> list[Check]:
    """Check (e): the kill of the build (stdout EOF within 5 s, no process left), then the host
    kill (the host that started the build is killed; its build tree ends within 10 s). Process
    checks are Windows only, and a source run is not listed by image: its interpreter may be a
    venv launcher that starts the real one as a child, so the tree is checked instead.
    ``filter_by_image`` False counts the whole tree of a build too (used by the desktop tests)."""
    args = ["--allow-dir", str(folder)]
    windows = sys.platform == "win32"
    image = command[0] if command is not None and filter_by_image else None
    tree: set[int] = set()
    procs: dict[int, tuple[int, str]] = {}
    started: dict[int, int] = {}
    try:
        with StdioServer(args, command) as server:
            server.discover()
            assert server.proc is not None
            procs = _snapshot()
            tree = _tree(server.proc.pid, procs)
            _remember(tree, started)
            server.kill()  # stdin stays open: the host's pipes keep the child's stdout alive
            _require(server.expect_eof(EOF_SECONDS), "stdout still open 5 s after the kill")
        eof = Check("kill", PASS, "stdout reached EOF within 5 s")
        if not windows:
            direct = Check("process check", SKIP, "process check skipped (Windows only)")
        elif command is None:
            direct = Check("process check", SKIP, "process check skipped (source run: no image)")
        else:
            left = _wait_none_left(tree, image, PROCESS_SECONDS)
            _require(not left, f"{len(left)} process(es) still run after the kill: {sorted(left)}")
            direct = Check("process check", PASS, "no process of the build left after the kill")

        if not windows:
            return [eof, direct, Check("host-kill", SKIP, "host-kill skipped (Windows only)")]
        target = command or [sys.executable, "-m", "pdfeditor"]
        # The source run arms the parent watch, as the design's test line does; a build runs with
        # its own default, so the host-kill result is the build's behaviour and not the flag's.
        flags = ["--mcp-watch-parent"] if command is None else []
        # The build's processes the direct run saw (bootloader and child, one image): the host must
        # start that many before it is killed. At least one, so an unread image cannot pass.
        expected = max(1, len(_counted(tree, procs, image)))
        hosted = _host_kill_check(HOST_CHECK, [*target, "--mcp", *flags, *args], image, expected)
        return [eof, direct, hosted]
    finally:
        _kill_survivors(tree, started)


def _node_check(command: Sequence[str] | None, args: Sequence[str]) -> Check:
    node = shutil.which("node")
    if node is None:
        return Check("node spawn", SKIP, "Node spawn skipped (node is not on PATH)")
    base = list(command or [sys.executable, "-m", "pdfeditor"])
    result = subprocess.run(
        [node, str(NODE_CHECK), *base, "--mcp", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    lines = result.stdout.strip().splitlines()
    report = json.loads(lines[-1]) if lines else {}
    _require(report.get("ok") is True and result.returncode == 0, f"Node spawn: {result.stderr}")
    return Check(
        "node spawn",
        PASS,
        f"Node spawn: discover and tools/list answered, exit 0 ({report['tools']} tools)",
    )


def _discover(server: StdioServer, report: list[Check]) -> None:
    answer = server.discover()
    _require("result" in answer, f"server/discover failed: {answer}")
    tools = len(server.request("tools/list", {"_meta": ENVELOPE})["result"]["tools"])
    _require(tools > 0, "tools/list is empty")
    report.append(Check("discover", PASS, f"discover + tools/list ({tools} tools)"))


def _quick_trip(server: StdioServer, folder: Path, pdf: Path, report: list[Check]) -> None:
    """One open and one save_as of ``pdf`` (copied into the allowed folder) to a real path."""
    source = folder / "quick-input.pdf"
    shutil.copyfile(pdf, source)
    target = folder / "quick-saved.pdf"
    opened = server.call("open_document", {"path": str(source)})
    _require(opened["result"]["isError"] is False, f"open_document failed: {opened}")
    doc = opened["result"]["structuredContent"]["doc"]
    saved = server.call("save_as", {"doc": doc, "path": str(target)})
    _require(saved["result"]["isError"] is False, f"save_as failed: {saved}")
    _require(target.is_file() and target.read_bytes()[:5] == b"%PDF-", "save_as wrote no PDF")
    report.append(
        Check(
            "open and save",
            PASS,
            "open_document, then save_as to a real path",
            {"bytes": target.stat().st_size},
        )
    )


def _cold_start(
    command: Sequence[str] | None, folder: Path, runs: int, report: list[Check]
) -> None:
    samples = cold_start_samples(["--allow-dir", str(folder)], runs, command)
    median = statistics.median(samples)
    report.append(
        Check(
            "cold start",
            PASS,
            f"cold start median {median:.2f} s over {runs} runs (not gated)",
            {"samples": samples, "median": median},
        )
    )


def _check_build(
    command: Sequence[str] | None, folder: Path, node: bool, runs: int, report: list[Check]
) -> None:
    """Every full check against one build, appended to ``report``; raises :class:`CheckFailed`."""
    args = ["--allow-dir", str(folder)]
    report.extend(_stderr_checks(command, folder))
    with StdioServer(args, command) as server:
        _discover(server, report)

        began = time.perf_counter()
        for _ in range(ROUND_TRIPS):
            answer = server.call("list_documents")
            _require("error" not in answer, f"round trip failed: {answer}")
            _require(answer["result"]["isError"] is False, f"list_documents failed: {answer}")
        elapsed = time.perf_counter() - began
        _require(elapsed < ROUND_TRIP_SECONDS, f"{ROUND_TRIPS} round trips took {elapsed:.1f} s")
        report.append(
            Check(
                "round trips",
                PASS,
                f"{ROUND_TRIPS} round trips in {elapsed:.1f} s",
                {"seconds": elapsed},
            )
        )

        big = server.call("list_documents", {"pad": "x" * MIB})
        _require(big["result"]["isError"] is True, "the 1 MiB line was not refused")
        _require("INVALID_ARGS" in json.dumps(big["result"]), "the 1 MiB line: not INVALID_ARGS")
        _require(server.call("list_documents")["result"]["isError"] is False, "no answer after it")
        report.append(
            Check(
                "1 MiB line",
                PASS,
                "1 MiB line refused with INVALID_ARGS; the next request answered",
            )
        )

        server.close_stdin()
        code = server.wait(timeout=10)
        _require(code == 0, f"exit code {code} after stdin closed (expected 0)")
        report.append(Check("EOF", PASS, "EOF exits 0"))

    problems = separation_problems(server.raw, server.stderr, None)
    _require(not problems, f"stdout: {problems}")
    report.append(Check("stdout", PASS, f"stdout carried only JSON-RPC ({len(server.raw)} lines)"))

    report.extend(_kill_checks(command, folder))
    if node:
        report.append(_node_check(command, args))
    _cold_start(command, folder, runs, report)


def _check_quick(
    command: Sequence[str] | None,
    folder: Path,
    pdf: Path,
    node: bool,
    runs: int,
    report: list[Check],
) -> None:
    """The quick checks for the installed copies (design m3.md 7.2); raises :class:`CheckFailed`."""
    args = ["--allow-dir", str(folder)]
    report.extend(_stderr_checks(command, folder))
    with StdioServer(args, command) as server:
        _discover(server, report)
        _quick_trip(server, folder, pdf, report)
        server.close_stdin()
        code = server.wait(timeout=30)
    _require(code == 0, f"exit code {code} after stdin closed (expected 0)")
    problems = separation_problems(server.raw, server.stderr, None)
    _require(not problems, f"stdout: {problems}")
    report.append(Check("EOF", PASS, "EOF exits 0; stdout carried only JSON-RPC"))
    if node:
        report.append(_node_check(command, args))
    _cold_start(command, folder, runs, report)


def _git_head() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return result.stdout.strip() or "unknown"


def _node_version() -> str | None:
    node = shutil.which("node")
    if node is None:
        return None
    result = subprocess.run([node, "--version"], capture_output=True, text=True, check=False)
    return result.stdout.strip() or None


def target_record(name: str, exe: str | None, checks: Sequence[Check]) -> dict[str, Any]:
    """One target's entry in the results file: its build's size and time, and its checks."""
    record: dict[str, Any] = {
        "name": name,
        "passed": all(check.status != FAIL for check in checks),
        "checks": [asdict(check) for check in checks],
    }
    if exe is not None and Path(exe).is_file():
        stat = Path(exe).stat()
        record["size_mb"] = round(stat.st_size / MIB, 1)
        record["modified"] = datetime.fromtimestamp(stat.st_mtime, UTC).isoformat()
    return record


def write_results(path: Path, mode: str, targets: Sequence[dict[str, Any]]) -> None:
    """Write the results file: the commit, Windows and Node versions, then one record per target."""
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "mode": mode,
        "generated": datetime.now(UTC).isoformat(),
        "commit": _git_head(),
        "windows": platform.platform(),
        "node": _node_version(),
        "targets": list(targets),
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the MCP stdio checks against builds.")
    parser.add_argument("--exe", action="append", default=[], help="a build to check (repeatable)")
    parser.add_argument("--source", action="store_true", help="also check python -m pdfeditor")
    parser.add_argument("--node", action="store_true", help="run the Node spawn check (if found)")
    parser.add_argument("--runs", type=int, default=5, help="cold-start runs (median is printed)")
    parser.add_argument("--quick", action="store_true", help="the installed-copy checks only")
    parser.add_argument(
        "--pdf",
        type=Path,
        default=QUICK_PDF,
        help="the PDF --quick opens and saves (default: the text_multipage fixture)",
    )
    parser.add_argument(
        "--results",
        type=Path,
        metavar="FILE",
        help="also write one record per target to this JSON file",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    options = parser.parse_args(argv)
    # Resolve each build to an absolute path before anything is spawned: a relative path such as
    # dist/Elanero.exe fails with [WinError 2] on Windows once a child runs from another folder.
    targets: list[tuple[str, list[str] | None]] = [
        (exe, [str(Path(exe).resolve())]) for exe in options.exe
    ]
    if options.source:
        targets.append(("source (python -m pdfeditor)", None))
    if not targets:
        parser.error("give at least one --exe, or --source")
    if options.quick and not options.pdf.is_file():
        parser.error(f"--quick needs a PDF; {options.pdf} is missing (make_fixtures.py)")

    failed = 0
    records: list[dict[str, Any]] = []
    for name, command in targets:
        print(f"== {name}")
        if command is not None and not Path(command[0]).is_file():
            print(f"[FAIL] {name}: no such file")
            failed += 1
            records.append(target_record(name, None, [Check("file", FAIL, "no such file")]))
            continue
        # A fresh folder for each build: RUNNER_TEMP on CI, the system temp folder otherwise.
        folder = Path(tempfile.mkdtemp(prefix="mcp-stdio-", dir=os.environ.get("RUNNER_TEMP")))
        report: list[Check] = []
        try:
            if options.quick:
                _check_quick(command, folder, options.pdf, options.node, options.runs, report)
            else:
                _check_build(command, folder, options.node, options.runs, report)
        except (
            CheckFailed,
            AssertionError,
            EOFError,
            queue.Empty,
            OSError,
            ValueError,
            subprocess.SubprocessError,
        ) as error:
            report.append(Check("build", FAIL, str(error) or type(error).__name__))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        for check in report:
            print(f"[{check.status}] {check.detail}")
        failed += any(check.status == FAIL for check in report)
        records.append(target_record(name, command[0] if command else None, report))
    print("RESULT: OK" if failed == 0 else f"RESULT: FAILED ({failed} build(s))")
    if options.results is not None:
        write_results(options.results, "quick" if options.quick else "full", records)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
