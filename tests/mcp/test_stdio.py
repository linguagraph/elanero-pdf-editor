"""The stdio transport, end to end in a child process (design m3.md 2.6 and section 9, M3.1).

Every test runs ``python -m pdfeditor --mcp`` (or the stray-output child) with pipes, as a
host does.
The frozen builds run the same checks by hand (the PR body) and, from M3.2, in the build job.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import pytest
from mcp_stdio_check import ENVELOPE, StdioServer

pytestmark = pytest.mark.desktop_only

HERE = Path(__file__).resolve().parent
CHILD = HERE / "stdio_child.py"
NODE_CHECK = HERE / "node_spawn.mjs"
MIB = 1 << 20


def test_thousand_requests_in_order(tmp_path: Path) -> None:
    started = time.perf_counter()
    with StdioServer(["--allow-dir", str(tmp_path)]) as server:
        for request_id in range(1, 1001):
            answer = server.call("list_documents")
            assert answer["id"] == request_id
            assert "error" not in answer, answer
            assert answer["result"]["isError"] is False
    assert time.perf_counter() - started < 60


TIMING_CHILD = HERE / "stdio_timing_child.py"


def _list_documents_request(request_id: int) -> dict[str, object]:
    params = {"_meta": ENVELOPE, "name": "list_documents", "arguments": {}}
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": params}


def test_request_sent_before_eof_is_answered(tmp_path: Path) -> None:
    # The call takes half a second, so it is still running when stdin closes (owner decision A).
    server = StdioServer(
        ["--allow-dir", str(tmp_path)], command=[sys.executable, str(TIMING_CHILD), "slow"]
    )
    with server:
        server.send(_list_documents_request(1))
        server.close_stdin()
        answer = server.read()  # the answer comes before the process ends its stdout
        assert answer["id"] == 1
        assert answer["result"]["isError"] is False
        assert server.wait(timeout=30) == 0


def test_deadline_names_the_running_tool(tmp_path: Path) -> None:
    server = StdioServer(
        ["--allow-dir", str(tmp_path)], command=[sys.executable, str(TIMING_CHILD), "stuck"]
    )
    with server:
        server.send(_list_documents_request(1))  # never answered: the call never returns
        server.close_stdin()
        assert server.wait(timeout=30) == 1  # D43: the deadline ends the process with 1
    assert "did not finish shutting down" in server.stderr
    assert "Running tool: list_documents" in server.stderr


def test_one_mebibyte_line(tmp_path: Path) -> None:
    with StdioServer(["--allow-dir", str(tmp_path)]) as server:
        answer = server.call("list_documents", {"pad": "x" * MIB})
        assert answer["id"] == 1
        assert answer["result"]["isError"] is True
        assert "INVALID_ARGS" in json.dumps(answer["result"])  # additionalProperties is false
        assert server.call("list_documents")["result"]["isError"] is False  # still answering


def test_stray_output_goes_to_stderr(tmp_path: Path) -> None:
    with StdioServer(
        ["--allow-dir", str(tmp_path)], command=[sys.executable, str(CHILD)]
    ) as server:
        server.call("list_documents")
    # The child printed to stdout, to fd 1 and through the logger: all of it must land on stderr,
    # and stdout must carry only protocol frames.
    assert server.raw
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in server.raw)
    for marker in ("stray-print", "stray-fd", "stray-log"):
        assert marker in server.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is a test tool, not a need")
def test_node_spawn(tmp_path: Path) -> None:
    node = shutil.which("node")
    assert node is not None
    result = subprocess.run(
        [
            node,
            str(NODE_CHECK),
            sys.executable,
            "-m",
            "pdfeditor",
            "--mcp",
            "--allow-dir",
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["ok"] is True
    assert report["code"] == 0
    assert report["tools"] > 0


def test_eof_exits_zero(tmp_path: Path) -> None:
    server = StdioServer(["--allow-dir", str(tmp_path)])
    with server:
        server.discover()
        server.close_stdin()
        assert server.wait(timeout=10) == 0


@pytest.mark.parametrize(
    "args",
    [
        ["--allow-dir", "relative/folder"],
        ["--allow-dir", "\\\\server\\share\\docs"],
        ["--no-such-option"],
        ["somefile.pdf"],
    ],
    ids=["relative", "unc", "unknown-option", "positional-file"],
)
def test_bad_arguments(args: list[str]) -> None:
    server = StdioServer(args)
    with server:
        code = server.wait(timeout=30)
    assert code == 2
    assert server.raw == []  # a usage error never writes to the wire
    assert server.stderr.strip()


def test_unexpanded_placeholder_ignored(tmp_path: Path) -> None:
    with StdioServer(
        ["--allow-dir", "${user_config.allowed_directories}", "--allow-dir", str(tmp_path)]
    ) as server:
        assert server.discover()["result"]["supportedVersions"] == ["2026-07-28"]
    assert "unexpanded placeholder" in server.stderr
    assert "user_config" not in server.stderr  # the option is named, the value is not


def test_missing_folder_skipped(tmp_path: Path) -> None:
    missing = tmp_path / "gone"
    with StdioServer(["--allow-dir", str(missing)]) as server:
        answer = server.call("list_documents")
        assert answer["result"]["isError"] is False  # the server starts with no folder
    assert "does not exist; skipped" in server.stderr
    assert "No allowed folder" in server.stderr


def test_arguments_not_object(tmp_path: Path) -> None:
    with StdioServer(["--allow-dir", str(tmp_path)]) as server:
        answer = server.request("tools/call", {"name": "list_documents", "arguments": 5})
        assert answer["error"]["code"] == -32602


def test_parse_error_continues(tmp_path: Path) -> None:
    with StdioServer(["--allow-dir", str(tmp_path)]) as server:
        server.send_raw(b"this is not json\n")  # the SDK may answer it (-32700) or drop it
        server.send(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "server/discover",
                "params": {"_meta": ENVELOPE},
            }
        )
        while True:  # skip any answer to the bad line; the next request must still be answered
            answer = server.read()
            if answer.get("id") == 7:
                break
        assert "result" in answer


def test_round_trip_over_stdio(tmp_path: Path, fixture_pdf: Callable[[str], Path]) -> None:
    folder = tmp_path / "allowed"
    folder.mkdir()
    source = folder / "text_multipage.pdf"
    shutil.copyfile(fixture_pdf("text_multipage"), source)
    copy = folder / "edited.pdf"

    with StdioServer(["--allow-dir", str(folder)]) as server:
        doc = server.call("open_document", {"path": str(source)})["result"]["structuredContent"][
            "doc"
        ]
        rotated = server.call("pages_rotate", {"doc": doc, "pages": [0], "delta": 90})
        assert rotated["result"]["isError"] is False
        assert server.call("save_as", {"doc": doc, "path": str(copy)})["result"]["isError"] is False
        server.call("close_document", {"doc": doc})

    with pikepdf.open(copy) as pdf:
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == 90
    rendered = pdfium.PdfDocument(str(copy))
    assert len(rendered) >= 1
    assert rendered[0].render(scale=0.5).to_pil().size[0] > 0


@pytest.mark.parametrize("one_file", [True, False], ids=["one-file", "folder"])
def test_one_file_child_warns_once_on_stderr_only(tmp_path: Path, one_file: bool) -> None:
    # The child patches the watcher's check: a test run is never a one-file child (m3.md 11.1).
    code = (
        "import sys\n"
        "from pdfeditor.mcp import parent_watch\n"
        f"parent_watch.is_one_file_child = lambda: {one_file!r}\n"
        "from pdfeditor.app import run\n"
        "sys.exit(run(['pdfeditor', '--mcp', '--allow-dir', sys.argv[1]]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        input=b"",  # EOF at once: the server exits 0 with nothing on the wire
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == b""
    warning = b"one-file build, which is not supported for agent access"
    assert result.stderr.count(warning) == (1 if one_file else 0)
