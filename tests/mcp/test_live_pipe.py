"""The live pipe (design m4.md 4.3, M4.3a): framing, access control and peer checks.

The Win32 tests run only on Windows, where CI's ``test-windows`` job runs them. The name format
is plain Python and runs everywhere.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import random
import struct
import sys
import threading
from collections.abc import Iterator
from ctypes import wintypes
from typing import Any

import pytest

from pdfeditor.mcp.live.pipe import (
    MAX_FRAME,
    FrameError,
    LivePipeServer,
    NotSupported,
    PipeClosed,
    PipeConnection,
    PipeRefused,
    PipeUnavailable,
    _process_identity,
    connect_pipe,
    pipe_name,
)

pytestmark = pytest.mark.desktop_only

WINDOWS = sys.platform == "win32"
needs_windows = pytest.mark.skipif(not WINDOWS, reason="named pipes are Windows only")


def current_user_sid() -> str:
    return _process_identity(os.getpid())[0]


def test_pipe_name_carries_user_and_session() -> None:
    name = pipe_name("S-1-5-21-1-2-3-1001", 3)
    assert name == r"\\.\pipe\elanero-live-S-1-5-21-1-2-3-1001-3"


@pytest.mark.skipif(WINDOWS, reason="only meaningful off Windows")
def test_off_windows_the_pipe_is_not_supported() -> None:
    with pytest.raises(NotSupported):
        LivePipeServer(pipe_name("S-1-5-1", 1))
    with pytest.raises(NotSupported):
        connect_pipe(pipe_name("S-1-5-1", 1))


@pytest.fixture
def name() -> Iterator[str]:
    # A fresh name per test, so tests never collide with each other or with a running app.
    yield pipe_name(current_user_sid(), random.randint(10**6, 10**9))


def _accept_in_thread(server: LivePipeServer) -> tuple[threading.Thread, dict[str, Any]]:
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["conn"] = server.accept()
        except Exception as error:  # the test inspects what the thread ended with
            box["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


@pytest.fixture
def open_pair(name: str) -> Iterator[tuple[LivePipeServer, PipeConnection, PipeConnection]]:
    """A server with one connected client; both ends are closed at the end."""
    server = LivePipeServer(name)
    server.create()
    thread, box = _accept_in_thread(server)
    client = connect_pipe(name)
    thread.join(5)
    assert "conn" in box, box
    window_end = box["conn"]
    yield server, client, window_end
    client.close()
    window_end.close()
    server.close()


@needs_windows
def test_connect_hello_and_frames_both_ways(open_pair: Any) -> None:
    _, client, window_end = open_pair
    client.send({"op": "hello", "v": 1, "client": "test-host"})
    assert window_end.recv() == {"op": "hello", "v": 1, "client": "test-host"}
    window_end.send({"v": 1, "doc": "live_abc", "pages": 3})
    assert client.recv() == {"v": 1, "doc": "live_abc", "pages": 3}
    # Unicode survives the round trip (JSON is UTF-8).
    client.send({"text": "Grüße, 文書"})
    assert window_end.recv() == {"text": "Grüße, 文書"}


@needs_windows
def test_reader_and_writer_do_not_block_each_other(open_pair: Any) -> None:
    # Overlapped I/O: a reader waiting for a frame must not stop this end from sending one.
    _, client, window_end = open_pair
    received: dict[str, Any] = {}
    reader = threading.Thread(target=lambda: received.update(f=window_end.recv()), daemon=True)
    reader.start()
    window_end.send({"op": "ended", "reason": "stopped"})
    client.send({"id": 1, "op": "call"})
    reader.join(5)
    assert received["f"] == {"id": 1, "op": "call"}
    assert client.recv() == {"op": "ended", "reason": "stopped"}


def _recv_within(conn: PipeConnection, seconds: float = 5) -> dict[str, Any]:
    """``recv`` with a bound: if it never returns (a missing size check), the test fails
    instead of hanging. The pending read is cancelled by closing the connection."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["frame"] = conn.recv()
        except Exception as error:
            box["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        conn.close()
        thread.join(5)
        pytest.fail("recv did not return within the bound")
    if "error" in box:
        raise box["error"]
    return box["frame"]


@needs_windows
def test_oversize_frame_closes_the_connection(open_pair: Any) -> None:
    _, client, window_end = open_pair
    client.write_bytes(struct.pack(">I", MAX_FRAME + 1))
    with pytest.raises(FrameError):
        _recv_within(window_end)
    with pytest.raises(PipeClosed):  # the connection is closed for good
        _recv_within(window_end)


@needs_windows
def test_frame_at_the_limit_is_read(open_pair: Any) -> None:
    # A body of exactly MAX_FRAME bytes, valid JSON, is accepted.
    _, client, window_end = open_pair
    prefix, suffix = b'{"t":"', b'"}'
    body = prefix + b"a" * (MAX_FRAME - len(prefix) - len(suffix)) + suffix
    assert len(body) == MAX_FRAME
    frame = json.loads(body)
    sender = threading.Thread(target=client.send, args=(frame,), daemon=True)
    sender.start()
    received = _recv_within(window_end, seconds=60)
    sender.join(60)
    assert received == frame


@pytest.mark.parametrize("body", [b"{not json", b"[1, 2]", b"\xff\xfe", b"[" * 200000])
@needs_windows
def test_malformed_frame_closes_the_connection(open_pair: Any, body: bytes) -> None:
    _, client, window_end = open_pair
    # Written from a thread: a body bigger than the pipe buffer blocks until it is read.
    sender = threading.Thread(
        target=client.write_bytes, args=(struct.pack(">I", len(body)) + body,), daemon=True
    )
    sender.start()
    with pytest.raises(FrameError):
        _recv_within(window_end)
    with pytest.raises(PipeClosed):  # the connection is closed for good
        _recv_within(window_end)
    sender.join(5)


@needs_windows
def test_second_server_on_the_same_name_fails(name: str) -> None:
    first = LivePipeServer(name)
    first.create()
    try:
        # FILE_FLAG_FIRST_PIPE_INSTANCE: nothing is listening under a second owner.
        with pytest.raises(PipeUnavailable):
            LivePipeServer(name).create()
    finally:
        first.close()


@needs_windows
def test_second_client_is_refused_while_one_is_connected(open_pair: Any, name: str) -> None:
    with pytest.raises(PipeUnavailable):
        connect_pipe(name, timeout_ms=200)


@needs_windows
def test_dacl_grants_only_the_current_user(name: str) -> None:
    server = LivePipeServer(name)
    server.create()
    try:
        sddl = _read_sddl(server._handle)
        aces = _dacl_aces(server._handle)
    finally:
        server.close()
    # Compare SID strings, not SDDL text: SDDL shows a machine's RID 500 account as "LA" (the
    # runner's user is that account), which is the same SID under another name.
    assert sddl.startswith("D:P"), sddl  # protected: nothing inherited
    assert aces == [(0, current_user_sid())], aces  # one allow ACE, for the user's SID


def _dacl_aces(handle: int | None) -> list[tuple[int, str]]:
    """(ACE type, SID string) for each ACE of the pipe's DACL, read with GetSecurityInfo."""
    assert handle is not None
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    vp = ctypes.c_void_p

    class AclSizeInformation(ctypes.Structure):
        _fields_ = (
            ("AceCount", ctypes.c_uint16),
            ("AclBytesInUse", ctypes.c_uint32),
            ("AclBytesFree", ctypes.c_uint32),
        )

    advapi.GetSecurityInfo.argtypes = [
        vp,
        ctypes.c_int,
        wintypes.DWORD,
        vp,
        vp,
        ctypes.POINTER(vp),
        vp,
        ctypes.POINTER(vp),
    ]
    advapi.GetSecurityInfo.restype = wintypes.DWORD
    advapi.GetAclInformation.argtypes = [vp, ctypes.c_void_p, wintypes.DWORD, ctypes.c_int]
    advapi.GetAclInformation.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [vp, wintypes.DWORD, ctypes.POINTER(vp)]
    advapi.GetAce.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [vp, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [vp]
    kernel.LocalFree.restype = vp

    sd, dacl = vp(), vp()
    se_kernel_object, dacl_security_information = 6, 0x4
    status = advapi.GetSecurityInfo(
        handle,
        se_kernel_object,
        dacl_security_information,
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(sd),
    )
    assert status == 0, status
    try:
        info = AclSizeInformation()
        assert advapi.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info), 2)
        result: list[tuple[int, str]] = []
        for index in range(info.AceCount):
            ace = vp()
            assert advapi.GetAce(dacl, index, ctypes.byref(ace))
            ace_type = ctypes.string_at(ace.value, 1)[0]  # ACE_HEADER.AceType
            sid_start = ace.value + 8  # ACCESS_ALLOWED_ACE: header (4) and mask (4), then the SID
            text = ctypes.c_wchar_p()
            assert advapi.ConvertSidToStringSidW(sid_start, ctypes.byref(text))
            result.append((ace_type, text.value or ""))
            kernel.LocalFree(ctypes.cast(text, vp))
        return result
    finally:
        kernel.LocalFree(sd)


def _read_sddl(handle: int | None) -> str:
    """The pipe's DACL as SDDL (GetSecurityInfo, then ConvertSecurityDescriptorToString...)."""
    assert handle is not None
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    sd = ctypes.c_void_p()
    get = advapi.GetSecurityInfo
    get.argtypes = (
        [ctypes.c_void_p, ctypes.c_int, wintypes.DWORD]
        + [ctypes.c_void_p] * 4
        + [ctypes.POINTER(ctypes.c_void_p)]
    )
    get.restype = wintypes.DWORD
    se_kernel_object, dacl_security_information = 6, 0x4
    status = get(
        handle,
        se_kernel_object,
        dacl_security_information,
        None,
        None,
        None,
        None,
        ctypes.byref(sd),
    )
    assert status == 0
    text = ctypes.c_wchar_p()
    to_text = advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW
    to_text.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.c_void_p,
    ]
    to_text.restype = wintypes.BOOL
    assert to_text(sd, 1, dacl_security_information, ctypes.byref(text), None)
    result = text.value or ""
    kernel.LocalFree(sd)
    kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    return result


@needs_windows
def test_peer_check_refuses_a_foreign_process(name: str, caplog: pytest.LogCaptureFixture) -> None:
    server = LivePipeServer(name, peer_check=lambda pid: False)
    server.create()
    thread, _ = _accept_in_thread(server)
    client = connect_pipe(name)  # the agent's own check passes: same user
    try:
        with pytest.raises(PipeClosed):  # the window disconnected the foreign peer
            client.recv()
    finally:
        client.close()
        server.close()
        thread.join(5)
    assert not thread.is_alive()
    refused = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in refused] == ["live pipe: peer refused"]


@needs_windows
def test_agent_side_check_refuses_a_fake_server(name: str) -> None:
    server = LivePipeServer(name)
    server.create()
    thread, _ = _accept_in_thread(server)
    try:
        with pytest.raises(PipeRefused):
            connect_pipe(name, peer_check=lambda pid: False)
    finally:
        thread.join(5)
        server.close()


@needs_windows
def test_close_cancels_a_pending_accept(name: str) -> None:
    server = LivePipeServer(name)
    server.create()
    thread, box = _accept_in_thread(server)
    server.close()
    thread.join(5)
    assert not thread.is_alive()
    assert isinstance(box.get("error"), PipeClosed)


@needs_windows
def test_an_agent_that_left_before_accept_does_not_end_the_pipe(name: str) -> None:
    """An agent that writes and leaves before the window's accept (ConnectNamedPipe fails with
    ERROR_NO_DATA) must not end accepting: the next agent still gets through."""
    server = LivePipeServer(name)
    server.create()
    gone = connect_pipe(name)
    body = b"[1]"
    gone.write_bytes(struct.pack(">I", len(body)) + body)
    gone.close()
    thread, box = _accept_in_thread(server)
    client = connect_pipe(name)  # waits for the window to listen again
    thread.join(5)
    try:
        assert isinstance(box.get("conn"), PipeConnection), box
    finally:
        client.close()
        if "conn" in box:
            box["conn"].close()
        server.close()
