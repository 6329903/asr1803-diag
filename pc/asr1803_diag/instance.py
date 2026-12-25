"""Single-instance helper for the frozen Windows executable.

Launching the packaged tool again closes other running copies of the same
executable (an older version or another window) so they release the COM port
and the executable file lock before the new instance starts serving. Only
processes whose image name equals the current executable's name are
considered; other programs (serial tools, vendor utilities, unrelated Python
processes) are never touched. Set ``ASR1803_KEEP_OLD_INSTANCES=1`` to disable.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

ENV_KEEP_OLD = "ASR1803_KEEP_OLD_INSTANCES"

_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_TERMINATE = 0x0001
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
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


def other_instances(
    entries: list[tuple[int, int]], own_pids: set[int] | list[int]
) -> tuple[list[int], list[int]]:
    """Split other same-name processes into (children, parents) to close.

    ``entries`` is ``[(pid, parent_pid), ...]`` and ``own_pids`` is this
    launch's process plus its PyInstaller bootloader parent. Children (the
    Python processes that hold the COM port) are returned first so their
    bootloader parents can exit and clean up on their own.
    """
    own = set(own_pids)
    others = [(pid, ppid) for pid, ppid in entries if pid not in own]
    ids = {pid for pid, _ in others}
    children = [pid for pid, ppid in others if ppid in ids]
    child_set = set(children)
    parents = [pid for pid, _ in others if pid not in child_set]
    return children, parents


def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESSENTRY32W),
    ]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_PROCESSENTRY32W),
    ]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _list_processes_named(image_name: str) -> list[tuple[int, int]]:
    kernel32 = _kernel32()
    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE_VALUE:
        return []
    target = image_name.casefold()
    found: list[tuple[int, int]] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return []
        while True:
            if str(entry.szExeFile).casefold() == target:
                found.append(
                    (int(entry.th32ProcessID), int(entry.th32ParentProcessID))
                )
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def _terminate(pid: int) -> bool:
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
    finally:
        kernel32.CloseHandle(handle)


def _wait_exit(pid: int, timeout_ms: int) -> bool:
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, int(pid))
    if not handle:
        return True  # already gone (or not accessible)
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout_ms)) == _WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def close_previous_instances(
    *,
    platform: str | None = None,
    frozen: bool | None = None,
    exe_name: str | None = None,
    own_pids: set[int] | list[int] | None = None,
    lister=None,
    terminator=None,
    waiter=None,
) -> list[int]:
    """Close other running copies of this executable; returns closed PIDs.

    Only active for the frozen executable on Windows; a no-op elsewhere, in
    source checkouts and when ``ASR1803_KEEP_OLD_INSTANCES=1`` is set. Only
    processes whose image name equals the current executable's name are
    touched; any error is swallowed so startup never fails because of this.
    """
    if (platform if platform is not None else sys.platform) != "win32":
        return []
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return []
    if os.environ.get(ENV_KEEP_OLD) == "1":
        return []
    image = exe_name or os.path.basename(sys.executable)
    if not image:
        return []
    if own_pids is None:
        own: set[int] = {os.getpid()}
        try:
            own.add(os.getppid())
        except OSError:
            pass
    else:
        own = set(own_pids)
    lister = lister or _list_processes_named
    terminate = terminator or _terminate
    wait = waiter or _wait_exit
    try:
        entries = list(lister(image))
    except Exception:
        return []
    children, parents = other_instances(entries, own)
    closed: list[int] = []
    try:
        for pid in children:
            if terminate(pid):
                closed.append(pid)
        for pid in parents:
            # The PyInstaller bootloader exits by itself once its child is
            # gone (and cleans the extraction dir); kill it only if it lingers.
            if not wait(pid, 1500) and terminate(pid):
                closed.append(pid)
        for pid in children:
            wait(pid, 2000)
    except Exception:
        pass
    return closed
