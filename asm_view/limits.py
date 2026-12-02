"""A memory cap for the compiler process (a hostile or runaway source must not take the
machine's memory): a Windows Job Object, ``prlimit(RLIMIT_AS)`` on Linux. Not on macOS (its
``RLIMIT_AS`` is not enforced): there the compiler's own 60 s timeout is the only bound."""

from __future__ import annotations

import subprocess
import sys

MEMORY_LIMIT = 4 * 1024**3  # bytes of address space / committed memory per compiler process


def limit_memory(proc: subprocess.Popen[bytes], limit: int = MEMORY_LIMIT) -> bool:
    """Cap ``proc`` (just started) at ``limit`` bytes; False when the platform cannot."""
    try:
        if sys.platform == "win32":
            return _windows(proc, limit)
        if sys.platform.startswith("linux"):
            return _linux(proc, limit)
    except Exception:
        return False
    return False


def _linux(proc: subprocess.Popen[bytes], limit: int) -> bool:
    import resource

    resource.prlimit(proc.pid, resource.RLIMIT_AS, (limit, limit))
    return True


def _windows(proc: subprocess.Popen[bytes], limit: int) -> bool:
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("Basic", Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return False
    try:
        info = Extended()
        info.Basic.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.ProcessMemoryLimit = limit
        # 9: JobObjectExtendedLimitInformation
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return False
        # the handle of the process Popen holds (an int)
        return bool(k32.AssignProcessToJobObject(job, int(proc._handle)))  # type: ignore[attr-defined]
    finally:
        # without KILL_ON_JOB_CLOSE the job (and its limit) lives as long as its processes
        k32.CloseHandle(job)
