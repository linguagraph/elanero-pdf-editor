"""The stdio checks of the MCP server, run against a build (design m3.md 2.6, 3.3, D45).

The build job runs it on both frozen builds after the ``--all`` build::

    uv run python scripts/mcp_stdio_check.py --node \
        --exe dist/Elanero.exe --exe dist/Elanero/Elanero.exe

Each target gets the carried checks: discover and ``tools/list``, 1,000 round trips, a 1 MiB line,
stdout carrying only JSON-RPC, EOF exit 0, the kill check (stdout reaches EOF within 5 s after the
process is killed with stdin still open), and the Node spawn (with ``--node``). It also prints the
cold start, which is measured and not gated. ``--source`` checks ``python -m pdfeditor``. The
desktop tests import :class:`StdioServer` from here, so one driver serves both.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType
from typing import Any

PROTOCOL = "2026-07-28"  # the modern era; server/discover and every request carry the envelope
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "driver", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
ROOT = Path(__file__).resolve().parent.parent
NODE_CHECK = ROOT / "tests" / "mcp" / "node_spawn.mjs"  # a test tool, kept with the tests
ROUND_TRIPS = 1000
ROUND_TRIP_SECONDS = 60  # the budget of the round trips (test_thousand_requests_in_order)
EOF_SECONDS = 5.0  # the kill check: stdout reaches EOF this soon after the kill
MIB = 1 << 20
_READ_TIMEOUT = 30.0


class CheckFailed(Exception):
    """One check of one build failed; the message says which and why."""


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


def _node_check(command: Sequence[str] | None, args: Sequence[str]) -> str:
    node = shutil.which("node")
    if node is None:
        return "Node spawn skipped (node is not on PATH)"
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
    return f"Node spawn: discover and tools/list answered, exit 0 ({report['tools']} tools)"


def _check_build(command: Sequence[str] | None, folder: Path, node: bool, runs: int) -> list[str]:
    """Every check against one build; returns the report lines, raises :class:`CheckFailed`."""
    report: list[str] = []
    args = ["--allow-dir", str(folder)]
    with StdioServer(args, command) as server:
        answer = server.discover()
        _require("result" in answer, f"server/discover failed: {answer}")
        tools = len(server.request("tools/list", {"_meta": ENVELOPE})["result"]["tools"])
        _require(tools > 0, "tools/list is empty")
        report.append(f"discover + tools/list ({tools} tools)")

        began = time.perf_counter()
        for _ in range(ROUND_TRIPS):
            answer = server.call("list_documents")
            _require("error" not in answer, f"round trip failed: {answer}")
            _require(answer["result"]["isError"] is False, f"list_documents failed: {answer}")
        elapsed = time.perf_counter() - began
        _require(elapsed < ROUND_TRIP_SECONDS, f"{ROUND_TRIPS} round trips took {elapsed:.1f} s")
        report.append(f"{ROUND_TRIPS} round trips in {elapsed:.1f} s")

        big = server.call("list_documents", {"pad": "x" * MIB})
        _require(big["result"]["isError"] is True, "the 1 MiB line was not refused")
        _require("INVALID_ARGS" in json.dumps(big["result"]), "the 1 MiB line: not INVALID_ARGS")
        _require(server.call("list_documents")["result"]["isError"] is False, "no answer after it")
        report.append("1 MiB line refused with INVALID_ARGS; the next request answered")

        server.close_stdin()
        code = server.wait(timeout=10)
        _require(code == 0, f"exit code {code} after stdin closed (expected 0)")
        report.append("EOF exits 0")

    _require(all(_is_jsonrpc(line) for line in server.raw), "stdout carried a non-JSON-RPC line")
    report.append(f"stdout carried only JSON-RPC ({len(server.raw)} lines)")

    with StdioServer(args, command) as server:
        server.discover()
        server.kill()  # stdin stays open: the host's pipes keep the child's stdout alive
        _require(server.expect_eof(EOF_SECONDS), "stdout still open 5 s after the kill")
    report.append("kill: stdout reached EOF within 5 s")

    if node:
        report.append(_node_check(command, args))
    median = cold_start_median(args, runs, command)
    report.append(f"cold start median {median:.2f} s over {runs} runs (not gated)")
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the MCP stdio checks against builds.")
    parser.add_argument("--exe", action="append", default=[], help="a build to check (repeatable)")
    parser.add_argument("--source", action="store_true", help="also check python -m pdfeditor")
    parser.add_argument("--node", action="store_true", help="run the Node spawn check (if found)")
    parser.add_argument("--runs", type=int, default=5, help="cold-start runs (median is printed)")
    options = parser.parse_args(argv)
    targets: list[tuple[str, list[str] | None]] = [(exe, [exe]) for exe in options.exe]
    if options.source:
        targets.append(("source (python -m pdfeditor)", None))
    if not targets:
        parser.error("give at least one --exe, or --source")

    failed = 0
    for name, command in targets:
        print(f"== {name}")
        if command is not None and not Path(command[0]).is_file():
            print(f"[FAIL] {name}: no such file")
            failed += 1
            continue
        # A fresh folder for each build: RUNNER_TEMP on CI, the system temp folder otherwise.
        folder = Path(tempfile.mkdtemp(prefix="mcp-stdio-", dir=os.environ.get("RUNNER_TEMP")))
        try:
            for line in _check_build(command, folder, options.node, options.runs):
                print(f"[PASS] {line}")
        except (CheckFailed, AssertionError, EOFError, queue.Empty, OSError) as error:
            print(f"[FAIL] {error or type(error).__name__}")
            failed += 1
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    print("RESULT: OK" if failed == 0 else f"RESULT: FAILED ({failed} build(s))")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
