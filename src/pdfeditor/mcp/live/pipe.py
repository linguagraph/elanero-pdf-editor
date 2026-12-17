"""Named pipe for live document mode (design m4.md 4.3, D73, D74): Windows only, Qt-free.

Access: the name holds the user's SID and session, the DACL grants only that SID, creation is
first-instance, remote clients are rejected, and each end checks the other's process.
"""

from __future__ import annotations

import ctypes
import functools
import json
import logging
import os
import struct
import sys
import threading
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

PIPE_PREFIX = r"\\.\pipe\elanero-live-"
# One frame carries at most one render_page image (base64), see design 4.3.
MAX_FRAME = 24 * 1024 * 1024
BUFFER_SIZE = 64 * 1024
_TIMEOUT_MS = 2000
_HEADER = struct.Struct(">I")
D, B, V, W, S = ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_size_t
PD, PV, PW = ctypes.POINTER(D), ctypes.POINTER(V), ctypes.POINTER(W)
PeerCheck = Callable[[int], bool]

# Win32 values (winbase.h, winnt.h, winerror.h, sddl.h).
_PIPE_ACCESS_DUPLEX = 0x3
_FIRST_PIPE_INSTANCE = 0x00080000
_OVERLAPPED = 0x40000000
_REJECT_REMOTE_CLIENTS = 0x8
_GENERIC_READ_WRITE = 0xC0000000
_OPEN_EXISTING = 3
_SQOS_IDENTIFICATION = 0x00110000  # SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION
_PROCESS_QUERY_LIMITED = 0x1000
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1
_ERROR_PIPE_CONNECTED = 535
_ERROR_IO_PENDING = 997
_ERROR_FILE_NOT_FOUND = 2
_ERROR_NO_DATA = 232  # ConnectNamedPipe: the agent already connected and left
_INVALID_HANDLE = V(-1).value  # as ctypes returns it (unsigned)
_NOT_SHARED = "live document is not shared or is busy"
_POLL_MS = 200


class NotSupported(Exception): ...


class PipeError(Exception): ...


class PipeUnavailable(PipeError): ...


class PipeBusy(PipeUnavailable):
    """The pipe exists but its one instance is taken: another agent is connected (M4.3c)."""


class PipeRefused(PipeError): ...


class PipeClosed(PipeError): ...


class PipeGone(PipeClosed):
    """The agent connected and left before the window accepted it. Only this instance is spent."""


class FrameError(PipeError): ...


def pipe_name(user_sid: str, session_id: int) -> str:
    """The pipe name for one user in one Windows session (design 4.3)."""
    return f"{PIPE_PREFIX}{user_sid}-{session_id}"


def local_pipe_name() -> str:
    """The pipe of this process's user and session: both ends compute the same name (design 4.3)."""
    _require_windows()
    return pipe_name(*_process_identity(os.getpid()))


def _require_windows() -> None:
    if sys.platform != "win32":
        raise NotSupported("live mode needs Windows")


# The Win32 names are reached through getattr so mypy checks this module on every platform.
_GET_LAST_ERROR: Callable[[], int] = getattr(ctypes, "get_last_error", lambda: 0)
_WINDLL: Any = getattr(ctypes, "WinDLL", None)


def _error(action: str) -> str:
    return f"{action} (Windows error {_GET_LAST_ERROR()})"


class _Overlapped(ctypes.Structure):
    _fields_ = (
        ("Internal", S),
        ("InternalHigh", S),
        ("Offset", D),
        ("OffsetHigh", D),
        ("hEvent", V),
    )


class _SecurityAttributes(ctypes.Structure):
    _fields_ = (("nLength", D), ("lpSecurityDescriptor", V), ("bInheritHandle", B))


def _load(name: str, table: dict[str, tuple[Any, list[Any]]]) -> Any:
    _require_windows()
    lib = _WINDLL(name, use_last_error=True)
    for fn_name, (restype, argtypes) in table.items():
        fn = getattr(lib, fn_name)
        fn.restype, fn.argtypes = restype, argtypes
    return lib


@functools.cache
def _kernel32() -> Any:
    return _load(
        "kernel32",
        {
            "CreateNamedPipeW": (V, [W, D, D, D, D, D, D, V]),
            "ConnectNamedPipe": (B, [V, V]),
            "DisconnectNamedPipe": (B, [V]),
            "GetNamedPipeClientProcessId": (B, [V, PD]),
            "GetNamedPipeServerProcessId": (B, [V, PD]),
            "WaitNamedPipeW": (B, [W, D]),
            "CreateFileW": (V, [W, D, D, V, D, D, V]),
            "CreateEventW": (V, [V, B, B, W]),
            "WaitForSingleObject": (D, [V, D]),
            "PeekNamedPipe": (B, [V, V, D, PD, PD, PD]),
            "ReadFile": (B, [V, V, D, V, V]),
            "WriteFile": (B, [V, V, D, V, V]),
            "GetOverlappedResult": (B, [V, V, PD, B]),
            "CancelIoEx": (B, [V, V]),
            "CloseHandle": (B, [V]),
            "OpenProcess": (V, [D, B, D]),
            "ProcessIdToSessionId": (B, [D, PD]),
            "LocalFree": (V, [V]),
        },
    )


@functools.cache
def _advapi32() -> Any:
    return _load(
        "advapi32",
        {
            "OpenProcessToken": (B, [V, D, PV]),
            "GetTokenInformation": (B, [V, ctypes.c_int, V, D, PD]),
            "ConvertSidToStringSidW": (B, [V, PW]),
            "ConvertStringSecurityDescriptorToSecurityDescriptorW": (B, [W, D, PV, PD]),
        },
    )


def _process_identity(pid: int) -> tuple[str, int]:
    """The user SID string and session id of a process (design 4.3, peer checks)."""
    k, a = _kernel32(), _advapi32()
    proc = k.OpenProcess(_PROCESS_QUERY_LIMITED, False, pid)
    if not proc:
        raise PipeError(_error("peer process unavailable"))
    try:
        token = V()
        if not a.OpenProcessToken(proc, _TOKEN_QUERY, ctypes.byref(token)):
            raise PipeError(_error("peer token unavailable"))
        try:
            buf, needed = ctypes.create_string_buffer(512), D(0)
            if not a.GetTokenInformation(token, _TOKEN_USER, buf, 512, ctypes.byref(needed)):
                raise PipeError(_error("peer token unreadable"))
            # TOKEN_USER starts with SID_AND_ATTRIBUTES, whose first field is the SID pointer.
            text = W()
            if not a.ConvertSidToStringSidW(V.from_buffer(buf).value, ctypes.byref(text)):
                raise PipeError(_error("peer SID unreadable"))
            sid = text.value or ""
            k.LocalFree(ctypes.cast(text, V))
        finally:
            k.CloseHandle(token)
        session = D(0)
        if not k.ProcessIdToSessionId(pid, ctypes.byref(session)):
            raise PipeError(_error("peer session unreadable"))
        return sid, session.value
    finally:
        k.CloseHandle(proc)


def _same_user_and_session(pid: int) -> bool:
    try:
        return _process_identity(pid) == _process_identity(os.getpid())
    except PipeError:
        return False


def _overlapped(
    handle: int, func: Any, *args: Any, allow: int | None = None, stop: Any = None
) -> int:
    """Run one overlapped call and wait. Returns the bytes moved.

    ``stop`` is polled while waiting; when it returns True this request is cancelled, so a close
    never depends on whether the call had started yet. ``allow`` is an error code that means the
    call had already completed.
    """
    k = _kernel32()
    event = k.CreateEventW(None, True, False, None)
    if not event:
        raise PipeError(_error("pipe event unavailable"))
    ov = _Overlapped()
    ov.hEvent = event
    try:
        if not func(*args, ctypes.addressof(ov)):
            err = _GET_LAST_ERROR()
            if allow is not None and err == allow:
                return 0
            if err != _ERROR_IO_PENDING:
                raise (
                    PipeGone("pipe closed") if err == _ERROR_NO_DATA else PipeClosed("pipe closed")
                )
            while stop is not None and k.WaitForSingleObject(event, _POLL_MS) != 0:
                if stop():
                    k.CancelIoEx(handle, ctypes.addressof(ov))
                    break
        moved = D(0)
        if not k.GetOverlappedResult(handle, ctypes.addressof(ov), ctypes.byref(moved), True):
            raise PipeClosed("pipe closed")
        return moved.value
    finally:
        k.CloseHandle(event)


class PipeConnection:
    """One connected pipe. A frame is a 4-byte big-endian length, then UTF-8 JSON (design 4.3)."""

    def __init__(self, handle: int) -> None:
        self._handle: int | None = handle
        self._write_lock = threading.Lock()

    def send(self, frame: dict[str, Any]) -> None:
        body = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_FRAME:
            raise FrameError("frame too large")
        self.write_bytes(_HEADER.pack(len(body)) + body)

    def recv(self, stop: Callable[[], bool] | None = None) -> dict[str, Any]:
        """Read one frame. An oversize or malformed frame closes the connection (design 4.3).

        ``stop`` is polled while the read waits (see :func:`_overlapped`). When it returns True the
        read is cancelled and ``PipeClosed`` is raised; the caller decides whether to close.
        """
        (size,) = _HEADER.unpack(self._read_exact(_HEADER.size, stop))
        if size > MAX_FRAME:
            self.close()
            raise FrameError("frame too large")
        body = self._read_exact(size, stop)
        try:
            frame = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):  # bad UTF-8, bad JSON, or nested past the parser
            frame = None
        if not isinstance(frame, dict):
            self.close()
            raise FrameError("frame is not a JSON object")
        return frame

    def write_bytes(self, data: bytes) -> None:
        """Write raw bytes, unframed. Used by ``send``, and by tests that send bad frames."""
        with self._write_lock:
            handle = self._live_handle()
            buf = ctypes.create_string_buffer(data, len(data))
            base, write, done = ctypes.addressof(buf), _kernel32().WriteFile, 0
            while done < len(data):
                moved = _overlapped(handle, write, handle, base + done, len(data) - done, None)
                if moved == 0:
                    raise PipeClosed("pipe closed")
                done += moved

    def alive(self) -> bool:
        """Whether the far end still has the pipe open and sent nothing. A peek fails once the
        window closes its end. Unread data means the window said something unasked: its ``ended``
        frame (design 4.5, sent before the close), so the share is over either way."""
        if self._handle is None:
            return False
        avail = D(0)
        ok = _kernel32().PeekNamedPipe(self._handle, None, 0, None, ctypes.byref(avail), None)
        return bool(ok) and avail.value == 0

    def _read_exact(self, size: int, stop: Callable[[], bool] | None = None) -> bytes:
        handle, buf = self._live_handle(), ctypes.create_string_buffer(size)
        base, read, done = ctypes.addressof(buf), _kernel32().ReadFile, 0
        while done < size:
            moved = _overlapped(handle, read, handle, base + done, size - done, None, stop=stop)
            if moved == 0:
                self.close()
                raise PipeClosed("pipe closed")
            done += moved
        return buf.raw

    def _live_handle(self) -> int:
        if self._handle is None:
            raise PipeClosed("pipe closed")
        return self._handle

    def close(self) -> None:
        """Close the pipe; a read or write waiting on another thread is cancelled first."""
        if self._handle is not None:
            _kernel32().CancelIoEx(self._handle, None)
            _kernel32().CloseHandle(self._handle)
            self._handle = None


class LivePipeServer:
    """The window's end: creates the pipe and accepts one agent connection (design 4.3)."""

    def __init__(self, name: str, *, peer_check: PeerCheck | None = None) -> None:
        _require_windows()
        self._name = name
        self._check = peer_check or _same_user_and_session
        self._lock = threading.Lock()
        self._handle: int | None = None
        self._accepting = False
        self._closed = False

    def create(self) -> None:
        """Create the one instance with a DACL for the current user only. Fails closed."""
        k, a = _kernel32(), _advapi32()
        sd = V()
        sid = _process_identity(os.getpid())[0]
        if not a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"D:P(A;;GA;;;{sid})", _SDDL_REVISION_1, ctypes.byref(sd), None
        ):
            raise PipeUnavailable(_error("access control unavailable"))
        try:
            attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), sd.value, 0)
            handle = k.CreateNamedPipeW(
                self._name,
                _PIPE_ACCESS_DUPLEX | _FIRST_PIPE_INSTANCE | _OVERLAPPED,
                _REJECT_REMOTE_CLIENTS,  # byte type and read mode
                1,  # one instance: a second client is refused while one is connected
                BUFFER_SIZE,
                BUFFER_SIZE,
                _TIMEOUT_MS,
                ctypes.addressof(attributes),
            )
        finally:
            k.LocalFree(sd)
        if handle in (None, _INVALID_HANDLE):
            raise PipeUnavailable(_error("another Elanero window is already sharing"))
        with self._lock:
            self._handle = handle

    def accept(self) -> PipeConnection:
        """Wait for the agent and pass the peer check. Blocking: run it on a thread.

        A peer that fails the check is disconnected with no frame (unsent data would be lost).
        """
        with self._lock:
            if self._handle is None or self._closed:
                raise PipeClosed("pipe closed")
            self._accepting = True
            handle = self._handle
        connected, connect = False, _kernel32().ConnectNamedPipe
        try:
            while True:
                try:
                    _overlapped(
                        handle,
                        connect,
                        handle,
                        allow=_ERROR_PIPE_CONNECTED,
                        stop=lambda: self._closed,
                    )
                except PipeGone:
                    if self._closed:
                        raise
                    # The agent wrote and left before this accept, so the instance is spent. The
                    # pipe is still ours: disconnect it and wait for the next agent, as the
                    # refused-peer path below does. Without this the serve thread ended silently.
                    _kernel32().DisconnectNamedPipe(handle)
                    continue
                if self._peer_ok(handle):
                    connected = True
                    return PipeConnection(handle)
                _kernel32().DisconnectNamedPipe(handle)
        finally:
            with self._lock:
                self._accepting = False
                if connected:
                    self._handle = None  # now owned by the PipeConnection
                elif self._closed:
                    self._release_locked()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if not self._accepting:
                self._release_locked()

    def _release_locked(self) -> None:
        if self._handle is not None:
            _kernel32().CloseHandle(self._handle)
            self._handle = None

    def _peer_ok(self, handle: int) -> bool:
        pid = D(0)
        ok = bool(_kernel32().GetNamedPipeClientProcessId(handle, ctypes.byref(pid)))
        ok = ok and self._check(pid.value)
        if not ok:
            log.warning("live pipe: peer refused")
        return ok


def connect_pipe(
    name: str, *, peer_check: PeerCheck | None = None, timeout_ms: int = _TIMEOUT_MS
) -> PipeConnection:
    """The agent's end: connect, then check the server's process (``PipeRefused`` if foreign)."""
    _require_windows()
    k = _kernel32()
    if not k.WaitNamedPipeW(name, timeout_ms):
        # No pipe at all means no window is sharing; a pipe that stays taken means one is busy.
        if _GET_LAST_ERROR() == _ERROR_FILE_NOT_FOUND:
            raise PipeUnavailable(_NOT_SHARED)
        raise PipeBusy(_NOT_SHARED)
    handle = k.CreateFileW(
        name, _GENERIC_READ_WRITE, 0, None, _OPEN_EXISTING, _OVERLAPPED | _SQOS_IDENTIFICATION, None
    )
    if handle in (None, _INVALID_HANDLE):
        raise PipeUnavailable(_error(_NOT_SHARED))
    conn = PipeConnection(handle)
    pid = D(0)
    check = peer_check or _same_user_and_session
    if not k.GetNamedPipeServerProcessId(handle, ctypes.byref(pid)) or not check(pid.value):
        conn.close()
        log.warning("live pipe: peer refused")
        raise PipeRefused("live document server refused")
    return conn
