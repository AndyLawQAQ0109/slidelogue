from __future__ import annotations

import os
import platform
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import TextIO

from . import APP_NAME, __version__
from .programs import packaged
from .settings import own_files_directory

# Download progress arrives several times a second; a 40-minute video would
# bury the lines that matter under thousands of percentages.
_NOISE_PREFIXES = ("YT_PROGRESS:",)


# Only redact diagnostics on disk. The queue still needs the original links and paths.
_RUN_NAME = re.compile(r"\d{4}-\d\d-\d\d_\d{6}\.log")
_URL = re.compile(r"(?i)\b(?:https?|file)://\S+")
_HEADER = re.compile(r"(?i)\b(?:cookie|set-cookie|authorization|proxy-authorization)\s*[:=].*")
# Paths in messages may contain spaces. Keep the diagnostic prefix and discard
# the rest of that line instead of guessing where an unquoted file name ends.
_PATH = re.compile(r"""(?i)(?:[a-z]:[\\/]|\\\\|(?<!\S)/(?=\S)|(?<=['"(=])/).*""")


def redacted(message: str) -> str:
    return _PATH.sub("[path]", _URL.sub("[link]", _HEADER.sub("[credentials]", message)))


def is_run_log(path: Path) -> bool:
    return _RUN_NAME.fullmatch(path.name) is not None


def _open_log(path: Path, mode: str) -> TextIO:
    def private(name: str, flags: int) -> int:
        return os.open(name, flags, 0o600)

    return open(path, mode, encoding="utf-8", buffering=1, opener=private)


def logs_directory() -> Path:
    """Beside the pasted cookies."""
    return own_files_directory() / "logs"


def about() -> str:
    """Which version this is and on what system, for whoever reads a bug report."""
    source = "" if packaged() else " from source"
    return f"{APP_NAME} {__version__}{source}, {_system()}"


def _system() -> str:
    if sys.platform == "win32":
        # Not platform.release(), which asks a Windows service that may not answer.
        major, minor, build = sys.getwindowsversion()[:3]
        # Windows 11 still calls itself 10.0; only the build tells them apart.
        name = "11" if build >= 22000 else major
        return f"Windows {name} ({major}.{minor}.{build})"
    try:
        return platform.freedesktop_os_release()["PRETTY_NAME"]
    except (OSError, KeyError, ValueError):  # no such file, no name, not UTF-8
        return sys.platform


ERRORS_FILE = "errors.log"
_ERRORS_LIMIT = 1_000_000  # bytes; past it the file starts again


def record_error(details: str, directory: Path | None = None,
                 now: datetime | None = None) -> Path | None:
    """Keep the details of an error nobody expected, for a bug report.

    The installed app has no console, so without this a traceback goes nowhere.
    Returns the file, or None when it cannot be written: reporting an error must
    never raise one of its own.
    """
    directory = directory or logs_directory()
    path = directory / ERRORS_FILE
    try:
        directory.mkdir(parents=True, exist_ok=True)
        mode = "w" if path.exists() and path.stat().st_size > _ERRORS_LIMIT else "a"
        with _open_log(path, mode) as file:
            file.write(f"--- {(now or datetime.now()):%Y-%m-%d %H:%M:%S}  {about()}\n"
                       f"{redacted(details.rstrip())}\n\n")
    except OSError:
        return None
    return path


class RunLog:
    """A copy of one run's Activity log on disk, kept after the window closes.
    Above it stands which version of the app made it, and on what system.

    Best-effort throughout: a log that cannot be written must never stop or
    fail a download, so every OSError just switches the file off.
    """

    KEEP = 50  # runs; older logs are deleted when a new one starts

    def __init__(self, directory: Path | None = None, now: datetime | None = None) -> None:
        self.path: Path | None = None
        self._file: TextIO | None = None
        directory = directory or logs_directory()
        stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
        try:
            directory.mkdir(parents=True, exist_ok=True)
            self._prune(directory)
            path = directory / f"{stamp}.log"
            self._file = _open_log(path, "a")
            self.path = path
        except OSError:
            self._file = None
        self.write(about())

    def write(self, message: str) -> None:
        if self._file is None or message.startswith(_NOISE_PREFIXES):
            return
        try:
            self._file.write(f"{datetime.now():%H:%M:%S}  {redacted(message)}\n")
        except OSError:
            self.close()

    def close(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None

    def _prune(self, directory: Path) -> None:
        runs = sorted(path for path in directory.glob("*.log") if is_run_log(path))
        for path in runs[:max(0, len(runs) - self.KEEP + 1)]:
            try:
                path.unlink()
            except OSError:
                pass
