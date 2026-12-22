"""Putting a newer version in place of this one on Linux, where no installer does it.

The app there is a folder the user unpacked, with their downloads beside its own files
(see default_data_directory in settings.py). So only what the package brings is
replaced, and only once the new version has shown that it runs on this system.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import zlib
from contextlib import suppress
from pathlib import Path
from typing import NoReturn

from . import APP_NAME
from .programs import CHECK_FLAG

# In the app's folder, so that everything in it can be moved rather than copied.
_WORK = ".update"
_CHECK_SECONDS = 180
# The user's downloads. A package never has them; one that did would replace them.
_NOT_OURS = {"models", "gpu", "programs"}
# PyInstaller's programs would otherwise take one started by another for a part of it.
_AFRESH = {"PYINSTALLER_RESET_ENVIRONMENT": "1"}


class UpdateError(Exception):
    """Why the new version is not in place, to show to the user."""


def app_folder() -> Path:
    return Path(sys.executable).parent


def open_elsewhere(app: Path) -> bool:
    """Whether another window of this very app is open: it would find the files of the
    new version where it expects its own."""
    program = os.path.realpath(app / APP_NAME)
    ours = {os.getpid(), os.getppid()}
    for process in Path("/proc").glob("[0-9]*"):
        with suppress(OSError):  # it has ended, or is another user's
            if int(process.name) not in ours and os.readlink(process / "exe") == program:
                return True
    return False


def prepare(package: Path, app: Path) -> None:
    """Unpack the new version beside this one and see that it runs here. Changes
    nothing of this one. Raises UpdateError."""
    work = app / _WORK
    try:
        if work.exists():  # left by an update that was cut off
            shutil.rmtree(work)
        (work / "new").mkdir(parents=True)
        with tarfile.open(package) as archive:
            archive.extractall(work / "new", filter="data")
        _check(work / "new" / APP_NAME)
    except UpdateError:
        shutil.rmtree(work, ignore_errors=True)
        raise
    except (OSError, EOFError, zlib.error, tarfile.TarError) as error:
        shutil.rmtree(work, ignore_errors=True)
        raise UpdateError(f"Could not unpack {package.name} in {app}: "
                          f"{getattr(error, 'strerror', None) or error}.") from error


def _check(new: Path) -> None:
    names = {item.name for item in new.iterdir()} if new.is_dir() else set()
    if not {APP_NAME, "_internal"} <= names or names & _NOT_OURS:
        raise UpdateError("The package does not hold what it should.")
    try:
        result = subprocess.run(
            [new / APP_NAME, CHECK_FLAG], env=os.environ | _AFRESH, timeout=_CHECK_SECONDS,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired as error:
        raise UpdateError("The new version does not start on this system.") from error
    if result.returncode:
        said = result.stdout.strip().splitlines()
        raise UpdateError("The new version does not run on this system: "
                          f"{said[-1] if said else f'exit code {result.returncode}'}")


def put_in_place(app: Path) -> None:
    """Put the prepared version in place of this one. Raises OSError, with everything
    back where it was. Between this and start_again the app must load nothing more of
    itself: its files are the new version's."""
    new, old = app / _WORK / "new" / APP_NAME, app / _WORK / "old"
    moved: list[tuple[Path, Path]] = []
    try:
        old.mkdir()
        for item in sorted(new.iterdir()):
            for source, target in ((app / item.name, old / item.name), (item, app / item.name)):
                if os.path.lexists(source):
                    source.rename(target)
                    moved.append((source, target))
    except OSError:
        for source, target in reversed(moved):
            with suppress(OSError):
                target.rename(source)
        shutil.rmtree(app / _WORK, ignore_errors=True)
        raise


def start_again(app: Path) -> NoReturn:
    """Become the new version, once the window is closed."""
    shutil.rmtree(app / _WORK, ignore_errors=True)
    program = str(app / APP_NAME)
    os.execve(program, [program], os.environ | _AFRESH)
