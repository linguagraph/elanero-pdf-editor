"""Drives the stdio server the way a host does: a child process, newline-delimited JSON-RPC on its
pipes, stderr drained on its own thread (design m3.md 2.6).

It runs as a module (``tests.mcp.stdio_driver``) for the tests, and as a script for the by-hand
frozen runs: ``python tests/mcp/stdio_driver.py --command <exe> [args]``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import queue
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from types import TracebackType
from typing import Any

PROTOCOL = "2026-07-28"  # the modern era; server/discover and every request carry the envelope
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "driver", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
_READ_TIMEOUT = 30.0


class StdioServer:
    """A running server process. Use as a context manager; the exit closes stdin and waits."""

    def __init__(self, args: Sequence[str] = (), command: Sequence[str] | None = None) -> None:
        self._argv = [*(command or [sys.executable, "-m", "pdfeditor"]), "--mcp", *args]
        self.proc: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._stderr: list[bytes] = []
        self.raw: list[bytes] = []  # every stdout line as sent, for the stray-output check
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
        assert answer.get("id") == self._next_id, answer
        return answer

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request(
            "tools/call", {"_meta": ENVELOPE, "name": name, "arguments": arguments or {}}
        )

    def discover(self) -> dict[str, Any]:
        return self.request("server/discover", {"_meta": ENVELOPE})

    def close_stdin(self) -> None:
        if self.proc is not None and self.proc.stdin is not None and not self.proc.stdin.closed:
            with contextlib.suppress(BrokenPipeError):
                self.proc.stdin.close()

    def wait(self, timeout: float = 30.0) -> int:
        assert self.proc is not None
        return self.proc.wait(timeout=timeout)


def cold_start_median(
    args: Sequence[str] = (), runs: int = 5, command: Sequence[str] | None = None
) -> float:
    """Median seconds from spawn to the first ``server/discover`` answer (printed, not gated)."""
    samples: list[float] = []
    for _ in range(runs):
        began = time.perf_counter()
        with StdioServer(args, command) as server:
            server.discover()
            samples.append(time.perf_counter() - began)
    return statistics.median(samples)


def main() -> int:
    parser = argparse.ArgumentParser(description="Drive the stdio server by hand.")
    parser.add_argument("--command", nargs="+", help="the executable to run, with --mcp appended")
    parser.add_argument("--runs", type=int, default=5, help="cold-start runs (median is printed)")
    parser.add_argument("rest", nargs="*", help="further arguments for the server")
    options = parser.parse_args()
    median = cold_start_median(options.rest, options.runs, options.command)
    print(f"cold start median: {median:.2f} s over {options.runs} runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
