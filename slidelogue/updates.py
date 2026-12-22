"""Whether a newer version of the app has been released, and fetching it.

Asks GitHub for the number of the latest release, and sends nothing about the user
or their computer, not even which version they have. docs/PRIVACY.md says so too:
change them together.

It is fetched only when the user asks for it, and installed only when they ask again:
by its installer on Windows (open_installer in programs.py), by the app itself on Linux
(linux_update.py). It is not signed yet, and its checksum comes from the same release, so
the checksum finds a damaged download but not a release that somebody else has put there.
Nothing here may install by itself.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import sys
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import Callable

from . import APP_NAME, __version__
from .downloads import DownloadCancelled, DownloadError, ProgressCallback, RemoteFile, fetch

_REPOSITORY = "AndyLawQAQ0109/slidelogue"
_LATEST = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
# Opened rather than the address in GitHub's answer: what is opened stays ours to say.
DOWNLOAD_PAGE = f"https://github.com/{_REPOSITORY}/releases/latest"
_RELEASE = f"https://github.com/{_REPOSITORY}/releases/download"
# How the names of the release's files end: "Build installer" makes them.
_FILE = "setup.exe" if sys.platform == "win32" else "linux-x86_64.tar.gz"

_TIMEOUT_SECONDS = 10
_MOST_BYTES = 1024 * 1024  # the answer holds the release notes as well
_MOST_FILE_BYTES = 1024 * 1024 * 1024
_VERSION = re.compile(r"v?(\d{1,6}(?:\.\d{1,6}){1,3})")
_DOWNLOADS_FOLDER = "{374DE290-123F-4565-9164-39C4925E467B}"  # what Windows calls it


def newer_version() -> str | None:
    """The number of the latest release if it is newer than this one, else None.

    Also None when that cannot be found out: offline, say, or GitHub is blocked or
    has had too many questions from this address. It is asked again at the next start.
    """
    request = urllib.request.Request(_LATEST, headers={
        # GitHub wants a name. Without the version, which would tell it who has which.
        "User-Agent": APP_NAME, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as reply:
            release = json.loads(reply.read(_MOST_BYTES))
    except (OSError, http.client.HTTPException, ValueError):
        return None
    tag = release.get("tag_name") if isinstance(release, dict) else None
    found = _VERSION.fullmatch(tag) if isinstance(tag, str) else None
    if found is None or _numbers(found[1]) <= _numbers(__version__):
        return None
    return found[1]


def _numbers(version: str) -> tuple[int, ...]:
    """For comparing: 0.10 is newer than 0.9, and 1.0 the same as 1.0.0."""
    numbers = [int(part) for part in version.split(".")]
    return tuple(numbers + [0] * (4 - len(numbers)))


def downloads_folder() -> Path:
    """The user's Downloads folder, also where they have moved it to another disk."""
    if sys.platform == "win32":
        import winreg

        with suppress(OSError), winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            folder = Path(os.path.expandvars(str(winreg.QueryValueEx(key, _DOWNLOADS_FOLDER)[0])))
            if folder.is_absolute() and folder.is_dir():
                return folder
    folder = Path.home() / "Downloads"
    return folder if folder.is_dir() else Path.home()


def download_version(
    version: str, folder: Path, on_progress: ProgressCallback, cancelled: Callable[[], bool]
) -> Path:
    """Fetch the installer of `version`, or the package on Linux, into `folder` and check
    it against the release's SHA256SUMS. Raises DownloadError, or DownloadCancelled, as fetch does."""
    name = f"{APP_NAME}-{version}-{_FILE}"
    address = f"{_RELEASE}/v{version}"
    try:
        with _open(f"{address}/SHA256SUMS") as reply:
            sums = reply.read(_MOST_BYTES).decode("utf-8", "replace")
        if cancelled():
            raise DownloadCancelled("The download was stopped.")
        with _open(f"{address}/{name}") as reply:  # for its size only
            size = int(reply.headers.get("Content-Length") or 0)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise DownloadError(
            f"Could not get version {version} from GitHub: "
            f"{getattr(error, 'reason', None) or error}. Try again later.") from error
    sha256 = _checksum(sums, name)
    if sha256 is None or not 0 < size <= _MOST_FILE_BYTES:
        raise DownloadError(
            f"The release of version {version} has no download that can be checked. "
            "Nothing was downloaded.")
    target = folder / name
    fetch(RemoteFile(name, f"{address}/{name}", size, sha256), target, on_progress, cancelled)
    _mark_as_downloaded(target)
    return target


def _open(url: str):  # noqa: ANN202 - what urlopen returns has no public name
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": APP_NAME}), timeout=_TIMEOUT_SECONDS)


def _checksum(sums: str, name: str) -> str | None:
    """What a list by sha256sum says for exactly this file."""
    for line in sums.splitlines():
        found = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line.strip())
        if found and found[2] == name:
            return found[1].lower()
    return None


def _mark_as_downloaded(file: Path) -> None:
    """Say that it is from the internet, as a browser does, so that Windows looks at it
    before it runs. Without this the app would take the user past SmartScreen."""
    if sys.platform == "win32":
        try:
            with open(f"{file}:Zone.Identifier", "w", encoding="ascii") as mark:
                mark.write("[ZoneTransfer]\nZoneId=3\n")
        except OSError:
            pass  # a disk such as FAT keeps no marks, not a browser's either
