"""Process resource readings and guards.

The demo is deployed on a host with 512 MB of RAM (Render free plan). When a
container exceeds its memory limit the host kills the whole server, every
in-flight request fails with 502 and all job state is lost. To avoid that,
memory-heavy steps (OCR of a scanned page) check the process's resident memory
first and stop the *job* with a clear message when it is close to the limit.

Settings (environment):
  EXAMFORGE_MEMORY_LIMIT_MB   hard limit of the host; default: the cgroup limit
                              when one is set (containers), otherwise none
  EXAMFORGE_MEMORY_HEADROOM   fraction of the limit at which new heavy work is
                              refused (default 0.80)
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from typing import Optional

log = logging.getLogger("examforge")
_local = threading.local()


class ResourceLimitError(ValueError):
    """A document needs more resources than this server allows; shown to the teacher."""

    def __init__(self, message: str, code: str = "resource_limit"):
        super().__init__(message)
        self.code = code


def set_deadline(seconds: Optional[float]) -> None:
    """Time budget for the job running on this worker thread (None clears it)."""
    _local.deadline = (time.monotonic() + seconds) if seconds else None
    _local.budget = seconds


def check_deadline(step: str = "") -> None:
    dl = getattr(_local, "deadline", None)
    if dl is not None and time.monotonic() > dl:
        raise ResourceLimitError(
            f"Processing took longer than the {int(_local.budget)} s limit of this server (stopped at: {step or 'processing'}). "
            "Upload a smaller document or fewer scanned pages at a time.", "timeout")


def peak_rss_mb() -> Optional[float]:
    """Peak resident memory of this process since it started."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/status", encoding="ascii") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        return int(line.split()[1]) / 1024
        if sys.platform == "win32":
            return _win_pmc("PeakWorkingSetSize")
    except Exception:
        return None
    return None


def rss_mb() -> Optional[float]:
    """Resident memory of this process in MB, or None when it cannot be read."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/status", encoding="ascii") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) / 1024
        if sys.platform == "win32":
            return _win_pmc("WorkingSetSize")
    except Exception:
        return None
    return None


def _win_pmc(field: str) -> Optional[float]:
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return getattr(pmc, field) / 1048576
    return None


def _cgroup_limit_mb() -> Optional[float]:
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(p, encoding="ascii") as f:
                v = f.read().strip()
            if v and v != "max" and int(v) < 1 << 50:
                return int(v) / 1048576
        except Exception:
            continue
    return None


def memory_limit_mb() -> Optional[float]:
    v = os.environ.get("EXAMFORGE_MEMORY_LIMIT_MB")
    if v:
        try:
            return float(v)
        except ValueError:
            pass
    return _cgroup_limit_mb()


HEADROOM = float(os.environ.get("EXAMFORGE_MEMORY_HEADROOM") or "0.80")


def check_memory(step: str) -> None:
    """Refuse to start a memory-heavy step when the process is already near the host limit."""
    limit = memory_limit_mb()
    cur = rss_mb()
    if limit is None or cur is None:
        return
    if cur > limit * HEADROOM:
        log.warning("memory guard: %s refused at %.0f MB (limit %.0f MB)", step, cur, limit)
        raise ResourceLimitError(
            f"Memory limit reached: the server is using {cur:.0f} MB of its {limit:.0f} MB before {step}. "
            "Upload fewer scanned pages at a time, or retry when other uploads have finished.", "memory_limit")


def snapshot() -> dict:
    limit = memory_limit_mb()
    cur = rss_mb()
    peak = peak_rss_mb()
    return {"rss_mb": round(cur, 1) if cur is not None else None, "peak_mb": round(peak, 1) if peak is not None else None,
            "limit_mb": round(limit) if limit else None}
