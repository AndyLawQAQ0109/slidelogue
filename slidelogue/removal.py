"""Deleting what the installed app did not come with: downloads, logs and settings.

The uninstaller runs this, when the user says so, before it removes the app: only
the app knows where the downloads are, and what they are called.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path

from .downloads import downloads_in, remove_empty_folders
from .run_log import logs_directory
from .settings import (
    MARKER,
    download_places,
    forget_place,
    pasted_cookies_path,
    settings_path,
    usual_places,
)

DELETE_FLAG = "--delete-data"
LOCATION_FILE = "downloads.json"
SETTINGS_FILES = ("settings.json", "app.json", "presenter_folders.json",
                  "slides_folders.json", LOCATION_FILE)
_LOG_NAME = re.compile(r"\d{4}-\d\d-\d\d_\d{6}.*\.log")


def delete_data() -> list[Path]:
    """Delete downloads, pasted cookies, logs and settings.

    Each file by its own name, and folders only once empty: the user may have put
    the downloads in a folder that holds other things, and a "logs" or "models"
    there can be anyone's. Returns the folders where some could not be deleted, or
    that are on a disk that is not connected.
    """
    logs = logs_directory()
    settings = settings_path().parent
    left = []
    try:
        places = download_places()
    except OSError:  # locked just now: the other places are for another try
        places = dict.fromkeys(usual_places())
        left.append(settings)
    for place, disk in places.items():
        failed = [place]
        if _is_same_disk(place, disk):
            try:
                # The mark last: another try may need it to know the folder by.
                failed = _delete(place, downloads_in(place)) or _delete(place, [place / MARKER])
            except OSError:
                pass  # a network folder that went away, say
        if not failed and _disk(place) is None:
            failed = [place]  # it went away, so its files only seemed to be gone
        if not failed:
            # Or it would be missed at another try, if its disk is gone by then.
            forget_place(place)
        left += failed
    # While downloads are left, what says where they are stays too: for another
    # try, or for the app when it is installed again.
    keep = LOCATION_FILE if left else None
    left += _delete(pasted_cookies_path().parent, [pasted_cookies_path()])
    if logs.is_dir():
        left += _delete(
            logs, [file for file in logs.iterdir() if _LOG_NAME.fullmatch(file.name)])
    left += _delete(settings, [settings / name for name in SETTINGS_FILES if name != keep])
    # Once more, for the folder that held the logs.
    for place in places:
        remove_empty_folders(place, [])
    return list(dict.fromkeys(left))


def _is_same_disk(place: Path, disk: int | None) -> bool:
    """Whether `place` is still on the disk with this number, as far as is known."""
    # The mark alone will do: some disks may not keep their number. The number
    # alone will too: the user may have deleted the folder.
    return disk in (None, _disk(place)) or os.path.isfile(place / MARKER)


def _disk(place: Path) -> int | None:
    """The number of the disk that `place` is on, or would be if it were there."""
    for folder in (place, *place.parents):
        try:
            return os.stat(folder).st_dev
        except FileNotFoundError:
            continue
        except OSError:
            break
    return None


def _delete(place: Path, files: list[Path]) -> list[Path]:
    """`place`, if some of these files in it could not be deleted."""
    failed = []
    for file in files:
        try:
            file.unlink(missing_ok=True)
        except OSError:
            failed.append(place)
    remove_empty_folders(place, files)
    return failed[:1]


def main(arguments: Sequence[str]) -> int:
    """Writes the folders where something is left into the file named, if any, for
    the uninstaller to show: the installed app has no other way to say it."""
    left = delete_data()
    if left and arguments:
        # With a mark in front, by which Inno Setup knows that it is UTF-8.
        Path(arguments[0]).write_text("\n".join(map(str, left)), encoding="utf-8-sig")
    return 1 if left else 0
