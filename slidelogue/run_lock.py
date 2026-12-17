"""One run per save folder: a lock file shared by the window and the tools.

Two runs in one folder would download the same videos side by side, with
yt-dlp's --force-overwrites and Whisper writing the same files at once. The
lock names its process and holds for as long as that process runs, however
long the videos take; one left by a process that is gone is taken over at once.
"""

from __future__ import annotations

import os
import socket
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# Held in the folder a run works in, so that two runs never write the same
# transcripts at once.
LOCK_NAME = ".slidelogue.lock"
LOCK_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
# A lock whose process cannot be checked (one written on another computer, or
# one without a process id) is judged by its time: this old, it is left over from a
# crash. A working run renews the time as it goes.
LOCK_STALE_SECONDS = 3 * 3600


def _process_state(pid: int) -> tuple[bool, float | None]:
    """Whether a process is running and, where that can be told, when it started."""
    if not 0 < pid <= 0xFFFFFFFF:
        return False, None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False, None
        except PermissionError:
            pass  # it exists, it just belongs to someone else
        return True, None

    # Not os.kill(pid, 0): on Windows signal 0 is CTRL_C_EVENT, which it sends.
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        # Access denied means it exists but belongs to someone else.
        return ctypes.get_last_error() == 5, None  # ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True, None
        if code.value != 259:  # STILL_ACTIVE; anything else is an exit code
            return False, None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return True, None
        ticks = created.dwHighDateTime << 32 | created.dwLowDateTime
        return True, ticks / 10_000_000 - 11_644_473_600  # 100 ns steps since 1601
    finally:
        kernel32.CloseHandle(handle)


def process_running(pid: int) -> bool:
    return _process_state(pid)[0]


def _lock_in_use(text: str, age: float) -> bool:
    """Whether a lock found in the folder still belongs to a run that is working."""
    owner = dict(line.partition(" ")[::2] for line in text.splitlines())
    pid = owner.get("pid", "").strip()
    if pid.isdigit() and owner.get("host", "").strip().lower() == socket.gethostname().lower():
        running, started = _process_state(int(pid))
        if not running:
            return False
        try:
            written = datetime.strptime(owner.get("started", "").strip(), LOCK_TIME_FORMAT)
        except ValueError:
            return True
        # A process younger than the lock has only been handed the owner's old id.
        return started is None or started <= written.timestamp() + 2
    # Written on another computer, or without a process id: only its time is left.
    return age < LOCK_STALE_SECONDS


def _read_lock(lock: Path) -> tuple[bytes, float] | None:
    try:
        return lock.read_bytes(), time.time() - lock.stat().st_mtime
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class QueueLock:
    """The lock this run holds; `owner` is what it wrote there, to know it again."""

    path: Path
    owner: bytes

    def is_ours(self) -> bool:
        try:
            return self.path.read_bytes() == self.owner
        except OSError:
            return False

    def refresh(self) -> None:
        """Renew its time, for runners that can judge it by nothing else."""
        if self.is_ours():
            try:
                os.utime(self.path)
            except OSError:
                pass

    def release(self) -> None:
        # One taken over by another run (say, after this one hung) is theirs.
        if self.is_ours():
            self.path.unlink(missing_ok=True)


def take_lock(folder: Path) -> QueueLock | None:
    """One runner per folder: two would download the same videos side by side.

    The lock names its process, and holds for as long as that process runs,
    however long the videos take. One left by a process that is gone is taken
    over at once.
    """
    lock = folder / LOCK_NAME
    owner = (f"started {datetime.now():{LOCK_TIME_FORMAT}}\n"
             f"pid {os.getpid()}\nhost {socket.gethostname()}\n").encode("utf-8")
    for _ in range(3):
        try:
            # Created only if absent, so of two runners starting together one wins.
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            found = _read_lock(lock)
            if found is None:
                continue
            text, age = found
            if _lock_in_use(text.decode("utf-8", errors="replace"), age):
                return None
            # Removed only if unchanged, so a runner that has just taken it over keeps it.
            again = _read_lock(lock)
            if again is not None and again[0] == text:
                try:
                    lock.unlink(missing_ok=True)
                except OSError:
                    return None
            continue
        with os.fdopen(descriptor, "wb") as file:
            file.write(owner)
        return QueueLock(lock, owner)
    return None


def busy_message(folder: Path) -> str:
    return (
        f"Another run is already working in {folder} ({LOCK_NAME}): the window or "
        "tools/run_queue.py. Let it finish first, or delete the lock file if that "
        "run is gone."
    )
