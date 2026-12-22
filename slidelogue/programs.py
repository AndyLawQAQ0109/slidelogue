"""The other programs the app runs: ffmpeg, yt-dlp and Deno.

The installed app brings its own ffmpeg. yt-dlp and Deno, needed only for links,
are downloaded when first wanted (see downloads.py): YouTube changes often enough
that a yt-dlp inside the installer would soon be too old, so that copy also
updates itself. Run from the source, whatever is in its .venv or on PATH comes first.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import sys
import sysconfig
import time
import traceback
from pathlib import Path
from typing import Callable, NoReturn

from .downloads import YT_DLP, YT_DLP_UPDATED, programs_directory

CHECK_FLAG = "--check"
RUNNING_MARK = "Slidelogue-running"
_UPDATE_SECONDS = 24 * 60 * 60
_CANCELLED = 1223  # what Windows calls ERROR_CANCELLED

# What use_own_programs put on PATH, for it to take back when the place changes.
_on_path: set[str] = set()
# The handle of the mark while hold_running_mark has it.
_running_mark: int | None = None


def packaged() -> bool:
    """Whether this is the installed app rather than the source."""
    return bool(getattr(sys, "frozen", False))


def use_own_programs() -> None:
    """Let `ffmpeg`, `yt-dlp` and `deno` be found by name, here and in every
    program started from here. To be called again when downloads are moved."""
    downloaded = str(programs_directory())
    if packaged():
        first = [str(Path(sys._MEIPASS) / "ffmpeg"), downloaded]  # type: ignore[attr-defined]
        last = []
    else:
        # A .venv's yt-dlp is found without activating it, and is the one that
        # pip_command updates.
        first = [sysconfig.get_path("scripts")] if sys.prefix != sys.base_prefix else []
        last = [downloaded]
    ours = {*first, *last}
    theirs = [part for part in os.environ.get("PATH", "").split(os.pathsep)
              if part and part not in ours | _on_path]
    _on_path.clear()
    _on_path.update(ours)
    os.environ["PATH"] = os.pathsep.join([*first, *theirs, *last])


def give_back_library_path() -> None:
    """Let the programs the installed app starts on Linux (a browser, the file manager,
    yt-dlp) find their own libraries rather than the app's: it was started with
    LD_LIBRARY_PATH set to its folder, and what it was before kept aside. Once, at the
    start: the app's own processes set it again for themselves."""
    if not packaged() or sys.platform != "linux":
        return
    before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if before is None:
        os.environ.pop("LD_LIBRARY_PATH", None)
    else:
        os.environ["LD_LIBRARY_PATH"] = before


# Where Linux systems keep their trusted certificates in one file: Debian and Ubuntu,
# Arch and Gentoo; Fedora and RHEL; openSUSE; Alpine and others.
_CERTIFICATES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                 "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem")


def use_system_certificates() -> None:
    """Let the installed app's https trust what this system trusts. Its OpenSSL is
    Ubuntu's, which looks for them where only Debian and Ubuntu keep them."""
    if (not packaged() or sys.platform != "linux"
            or os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR")):
        return
    found = next((path for path in _CERTIFICATES if os.path.isfile(path)), None)
    if found:
        os.environ["SSL_CERT_FILE"] = found


def hold_running_mark() -> None:
    """Let the installer see that the app is open, until this process ends: it asks
    to close it first, rather than replace or delete files in use."""
    global _running_mark
    if packaged() and sys.platform == "win32" and _running_mark is None:
        create = ctypes.windll.kernel32.CreateMutexW
        create.restype = ctypes.c_void_p
        # Only open_installer closes it: else Windows does when the process ends.
        # setup.iss has the name.
        _running_mark = create(None, False, RUNNING_MARK)


def open_installer(installer: Path) -> bool:
    """Start the installer of a newer version, for the app to close right after.

    False if the user said no when Windows asked about it. Raises OSError when it
    cannot be started. Either way the app then stays open as it was.
    """
    global _running_mark
    if _running_mark is not None:
        # Or the installer, which can be faster than the app is gone, asks to close it.
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(_running_mark))
        _running_mark = None
    # The installer offers to start the new version, which would otherwise take itself
    # for a part of this one: PyInstaller's programs tell their own through this.
    os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        os.startfile(installer)  # type: ignore[attr-defined]
    except OSError as error:
        hold_running_mark()
        if getattr(error, "winerror", None) == _CANCELLED:
            return False
        raise
    finally:
        os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
    return True


def finish_with(task: Callable[[], int]) -> NoReturn:
    """Do what another program asked for, and end with its exit code.

    Never with an error left to Python: the installed app would put up a box about
    it and wait, with nobody there to click, as happens when the window has
    crashed and the transcriber has nowhere left to report to.
    """
    code = 1
    try:
        code = task()
    except SystemExit as ended:  # wrong arguments
        code = ended.code if isinstance(ended.code, int) else 1
    except BaseException:  # noqa: BLE001 - see above
        try:
            traceback.print_exc()
        except Exception:  # noqa: BLE001
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # noqa: BLE001 - None, or closed at the other end
            pass
    os._exit(code)


def own_yt_dlp() -> Path | None:
    """The yt-dlp downloaded by the app, if that is the one in use. One installed
    by the user is theirs to update."""
    if packaged():
        # Use the same executable for detection, updates and downloads. An older
        # copy on PATH may lack the options that isolate settings and plugins.
        program = programs_directory() / YT_DLP.name
        try:
            return program.absolute() if program.is_file() else None
        except OSError:
            return None  # for example, downloads on a disconnected drive
    found = shutil.which("yt-dlp")
    if found and Path(found).parent == programs_directory():
        return Path(found)
    return None


def _last_update() -> Path:
    return programs_directory() / YT_DLP_UPDATED


def yt_dlp_update_due() -> bool:
    if own_yt_dlp() is None:
        return False
    try:
        return abs(time.time() - _last_update().stat().st_mtime) > _UPDATE_SECONDS
    except OSError:
        return True


def yt_dlp_updated() -> None:
    try:
        _last_update().touch()
    except OSError:
        pass  # it is only looked for again sooner


# Resolved at runtime on the user's system. Keep this out of PyInstaller's
# automatic collection of libraries passed as literals to ctypes.CDLL.
_OPENMP = "libgomp.so.1"


def openmp_problem() -> str | None:
    """Check the Linux package's system dependency before downloading a model."""
    if packaged() and sys.platform == "linux":
        try:
            ctypes.CDLL(_OPENMP)
        except OSError:
            return ("Slidelogue could not load libgomp.so.1. Install the OpenMP runtime "
                    "with your system package manager (libgomp1 on Ubuntu or Debian, "
                    "libgomp on Fedora), then restart Slidelogue.")
    return None


def check() -> int:
    """Load everything the app needs, for the build to find out what is missing."""
    import subprocess

    if problem := openmp_problem():
        print(problem, file=sys.stderr, flush=True)
        return 1

    import ctranslate2
    import sv_ttk  # noqa: F401

    from . import deck_slides, keyframes, ui  # noqa: F401
    from .transcriber import import_engine

    import_engine()
    said = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    print(f"ok: {shutil.which('ffmpeg')} ({said.splitlines()[0]}), "
          f"ctranslate2 {ctranslate2.__version__}", flush=True)
    return 0
