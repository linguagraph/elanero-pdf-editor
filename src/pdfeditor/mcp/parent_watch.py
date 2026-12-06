"""Ends the server when the process that started it ends (design m3.md 2.5, D39). Windows only.

In the one-file build the host starts the bootloader, which starts this process as a child with the
pipes inherited and no job object. A host that kills the bootloader leaves this child running until
the host closes stdin, so the child watches its parent and shuts down when the parent is gone. It
is armed only in that exact case (or when forced by ``--mcp-watch-parent``): in the folder build the
host is the parent and closes the pipes itself, and a wrapper process may legitimately exit first.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from functools import cache
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INFINITE = 0xFFFFFFFF
_IMAGE_NAME_CAPACITY = 32768  # the longest path Windows reports (\\?\ paths)


class _FILETIME(ctypes.Structure):
    _fields_ = (("low", wintypes.DWORD), ("high", wintypes.DWORD))


def is_one_file_child() -> bool:
    """Whether this process is the child of a one-file bootloader: PyInstaller unpacked to a
    folder outside the executable's own folder (the folder build's ``_internal`` lies inside)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return False
    exe_folder = Path(sys.executable).resolve().parent
    return not Path(meipass).resolve().is_relative_to(exe_folder)


@cache
def _kernel32() -> Any:
    """The Windows API, typed for handles (an untyped handle is truncated to 32 bits on x64)."""
    if sys.platform != "win32":  # the Windows API exists only there (and mypy checks it so)
        raise OSError("the Windows API is not available")
    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE
    dll.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    dll.OpenProcess.restype = handle
    dll.GetCurrentProcess.restype = handle
    dll.WaitForSingleObject.argtypes = [handle, wintypes.DWORD]
    dll.WaitForSingleObject.restype = wintypes.DWORD
    dll.CloseHandle.argtypes = [handle]
    dll.QueryFullProcessImageNameW.argtypes = [
        handle,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    dll.GetProcessTimes.argtypes = [handle] + [ctypes.POINTER(_FILETIME)] * 4
    return dll


def _image_name(kernel32: Any, handle: int) -> str:
    size = wintypes.DWORD(_IMAGE_NAME_CAPACITY)
    buffer = ctypes.create_unicode_buffer(_IMAGE_NAME_CAPACITY)
    if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
        if sys.platform == "win32":  # WinError exists only there (mypy skips this branch on Linux)
            raise ctypes.WinError(ctypes.get_last_error())
        raise OSError("the Windows API is not available")
    return str(buffer.value)


def _start_time(kernel32: Any, handle: int) -> int:
    """The process's creation time as one 64-bit FILETIME count (a larger value is later)."""
    created, exited, kernel, user = (_FILETIME(), _FILETIME(), _FILETIME(), _FILETIME())
    refs = [ctypes.byref(item) for item in (created, exited, kernel, user)]
    if not kernel32.GetProcessTimes(handle, *refs):
        if sys.platform == "win32":  # WinError exists only there (mypy skips this branch on Linux)
            raise ctypes.WinError(ctypes.get_last_error())
        raise OSError("the Windows API is not available")
    return int((created.high << 32) | created.low)


def arm(on_gone: Callable[[], None], *, forced: bool = False) -> bool:
    """Call ``on_gone`` (on a daemon thread) when the parent process ends. Returns whether the
    watcher is armed. ``on_gone`` runs at once, on this thread, when the parent is already gone or
    the PID now belongs to a newer process (a reused PID). ``forced`` skips the one-file and
    same-image checks (``--mcp-watch-parent``, used by the tests)."""
    if sys.platform != "win32":
        return False
    if not forced and not is_one_file_child():
        return False
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(
        _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, os.getppid()
    )
    if not handle:  # the parent has already gone (or cannot be opened: treated the same)
        log.info("The parent process is already gone.")
        on_gone()
        return True
    try:
        same = os.path.normcase(_image_name(kernel32, handle)) == os.path.normcase(sys.executable)
        if not forced and not same:
            kernel32.CloseHandle(handle)  # another program's child, not the bootloader's
            return False
        if _start_time(kernel32, handle) >= _start_time(kernel32, kernel32.GetCurrentProcess()):
            kernel32.CloseHandle(handle)  # the PID was reused after the parent died
            log.info("The parent process is already gone.")
            on_gone()
            return True
    except OSError:
        kernel32.CloseHandle(handle)
        log.info("The parent process could not be checked; not watching it.")
        return False
    threading.Thread(
        target=_wait, args=(kernel32, handle, on_gone), name="mcp-parent-watch", daemon=True
    ).start()
    return True


def _wait(kernel32: Any, handle: int, on_gone: Callable[[], None]) -> None:
    try:
        kernel32.WaitForSingleObject(handle, _INFINITE)
    finally:
        kernel32.CloseHandle(handle)
    on_gone()
