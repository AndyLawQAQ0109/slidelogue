from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, TypeVar

_Result = TypeVar("_Result")

# The app's folder in each place Windows has for such things.
FOLDER_NAME = "Slidelogue"
# An empty file that says a folder holds the app's downloads. The names in it, such as
# "gpu" or "models", say nothing: anyone may have folders called that.
MARKER = ".slidelogue"


def settings_path() -> Path:
    """Per-user, outside the repo: the cookies path in here points at a login."""
    base = os.getenv("APPDATA") or str(Path.home() / ".config")
    return Path(base) / FOLDER_NAME / "settings.json"


def own_files_directory() -> Path:
    """Where the app keeps its logs and pasted cookies.

    Run from the source, that is the project folder, so that a checkout keeps its
    logs and cookies with it. Installed, it must not be the program's folder: every
    update and uninstall replaces or deletes that. Nor where downloads are kept: cookies are a
    login, and that place can be a disk that is shared or not always there.
    """
    if getattr(sys, "frozen", False):
        return _local_directory()
    return Path(__file__).resolve().parents[1]


def pasted_cookies_path() -> Path:
    """Where cookies pasted into the app are kept.

    A fixed location rather than one the user picks, so pasting fresh cookies
    after the old ones expire is the whole job: nothing to re-select. In the
    project folder, `*cookies.txt` in .gitignore keeps it out of commits.
    """
    return own_files_directory() / "youtube_cookies.txt"


def write_private(file: Path, text: str) -> None:
    """Write a file that only this user can read: cookies are a login.

    On Linux other users may otherwise read it. mkstemp makes a file that is private
    from the start; changing the mode later would leave a moment in between. On
    Windows the folders of a user are private already.
    """
    file.parent.mkdir(parents=True, exist_ok=True)
    # Named like the file itself, so that .gitignore covers it too.
    handle, name = tempfile.mkstemp(prefix=".", suffix=file.name, dir=file.parent)
    partial = Path(name)
    try:
        with open(handle, "w", encoding="utf-8") as opened:
            opened.write(text)
        _patiently(lambda: partial.replace(file))
    finally:
        partial.unlink(missing_ok=True)


def secure_pasted_cookies() -> None:
    """See to it that nobody else can read the pasted cookies, in case the file was
    made with looser permissions, by hand or by another tool."""
    file = pasted_cookies_path()
    try:
        if os.name != "nt" and file.stat().st_mode & 0o077:
            file.chmod(0o600)
    except OSError:
        pass  # not there, or not ours to change


def load_settings(path: Path | None = None) -> dict[str, str]:
    """What the last session chose, or nothing if that cannot be read.

    A missing or damaged file must never stop the app from starting; it only
    costs the user re-picking a dropdown.
    """
    try:
        return _read_settings(path or settings_path())
    except OSError:
        return {}


def _read_settings(file: Path) -> dict[str, str]:
    """As load_settings, but raises OSError if the file is there and cannot be
    read: whoever is about to write it back must not take it for empty."""
    try:
        data = json.loads(_patiently(lambda: file.read_text(encoding="utf-8")))
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): value for key, value in data.items() if isinstance(value, str)}


def _patiently(action: Callable[[], _Result]) -> _Result:
    """Do it, waiting a moment if another window or a virus scanner has the file."""
    for pause in (0.02, 0.05, 0.1, 0.2):
        try:
            return action()
        except PermissionError:
            time.sleep(pause)
    return action()


def chosen_device(settings: dict[str, str]) -> str:
    """What to transcribe on, as PipelineOptions has it."""
    return "cpu" if settings.get("device") == "cpu" else "auto"


class PresenterFolders:
    """In which folders the user said whether a presenter stands in front of
    the slides, and what they said.

    In a file of its own: settings.json is written whole, by every window, with
    only what the window knows.
    """

    def __init__(self, settings: dict[str, str] | None = None, path: Path | None = None) -> None:
        self._path = path or settings_path().with_name("presenter_folders.json")
        self._settings_folder = (load_settings() if settings is None else settings).get(
            "save_slides_folder", "")

    def start(self) -> None:
        """Keep what is true on the first start with this file. Later the
        slides folder in the settings may be a different one."""
        if not self._path.exists():
            self._write(self._read())

    def _read(self, or_fail: bool = False) -> dict[str, bool | None]:
        """Read every time: another window may have written it."""
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._from_settings()
        except OSError:
            if or_fail:
                raise
            return {}
        except ValueError:
            return {}
        if not isinstance(saved, dict):
            return {}
        return {folder: choice for folder, choice in saved.items()
                if choice is None or isinstance(choice, bool)}

    def _from_settings(self) -> dict[str, bool | None]:
        # The slides folder in the settings has the presenter taken out.
        # None: nobody has said so.
        return {self._settings_folder: None} if self._settings_folder else {}

    def chosen(self, folder: str | Path) -> bool | None:
        """What was chosen in this folder; None when nothing was."""
        return next((choice for known, choice in self._read().items()
                     if same_folder(known, str(folder))), None)

    def default(self, folder: str | Path) -> bool:
        """Whether to take a presenter out there unless told otherwise."""
        return next((choice is not False for known, choice in self._read().items()
                     if same_folder(known, str(folder))), False)

    def choose(self, folder: str | Path, presenter: bool) -> None:
        if not str(folder).strip():
            return
        try:
            saved = self._read(or_fail=True)
        except OSError:
            return  # locked just now: better this choice lost than all the others
        choices = {known: choice for known, choice in saved.items()
                   if not same_folder(known, str(folder))}
        self._write(choices | {str(folder).strip(): presenter})

    def _write(self, choices: dict[str, bool | None]) -> None:
        partial = self._path.with_name(self._path.name + ".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps(choices, ensure_ascii=False, indent=2), encoding="utf-8")
            partial.replace(self._path)
        except OSError:
            pass  # as for save_settings


class SlidesFolders(PresenterFolders):
    """In which folders the user switched slide images on or off.

    Elsewhere they are on: they are what the app is for. Where the settings have
    save_slides_folder and this file is not there yet, they are on only in the
    folder it names, if any, so that the others do not start filling with images
    nobody asked for.
    """

    _ELSEWHERE = ""  # no folder, so never mistaken for one

    def __init__(self, settings: dict[str, str] | None = None, path: Path | None = None) -> None:
        settings = load_settings() if settings is None else settings
        super().__init__(settings, path or settings_path().with_name("slides_folders.json"))
        self._in_settings = "save_slides_folder" in settings

    def _from_settings(self) -> dict[str, bool | None]:
        if not self._in_settings:
            return {}
        return {self._ELSEWHERE: False} | (
            {self._settings_folder: True} if self._settings_folder else {})

    def default(self, folder: str | Path) -> bool:
        chosen = self.chosen(folder)
        return self._read().get(self._ELSEWHERE) is not False if chosen is None else chosen


def _own_settings_path() -> Path:
    """Beside settings.json, which is written whole with only what the window knows."""
    return settings_path().with_name("app.json")


def last_save_directory() -> tuple[Path, bool] | None:
    """Where transcripts were saved last, if that can be reached, and whether the
    user picked it rather than the app."""
    own = load_settings(_own_settings_path())
    if saved := own.get("save_directory"):
        picked = own.get("save_directory_picked") == "1"
    else:
        # Else the folder last used with slide images on.
        saved, picked = load_settings().get("save_slides_folder", ""), True
    return (Path(saved), picked) if saved and Path(saved).is_dir() else None


def remember_save_directory(directory: Path, picked: bool) -> None:
    save_settings(
        load_settings(_own_settings_path())
        | {"save_directory": str(directory), "save_directory_picked": "1" if picked else "0"},
        _own_settings_path())


def _location_path() -> Path:
    """In a file of its own, written only when the place changes: losing it would
    mean downloading gigabytes again, and app.json is written at every start."""
    return settings_path().with_name("downloads.json")


def _local_directory() -> Path:
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / FOLDER_NAME


def default_data_directory() -> Path:
    """Where downloads go unless the user says otherwise: beside the installed app, on
    the disk they chose for it, as `models`, `gpu` and `programs`. An update replaces
    only the app's own files there, and an uninstall deletes only those."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return _local_directory()


def data_directory() -> Path:
    """Where downloads are kept: gigabytes, so the user can put them on another disk,
    in the Downloads window or, above that, with SLIDELOGUE_DATA."""
    location = load_settings(_location_path())
    chosen = os.getenv("SLIDELOGUE_DATA") or location.get("data_directory")
    return Path(chosen) if chosen else _place_in_use(location)


def _place_in_use(location: dict[str, str]) -> Path:
    """The default place, or another that still holds downloads while that has none:
    one used before the app was installed in another folder, or _local_directory,
    where a run from the source keeps them."""
    default = default_data_directory()
    for place in (default, *_recorded_places(location), _local_directory()):
        if os.path.isfile(place / MARKER):
            return place
    return default


def data_directory_is_fixed() -> bool:
    """Whether it was set from outside the app, which then has no say in it."""
    return bool(os.getenv("SLIDELOGUE_DATA"))


def remember_data_directory(directory: Path) -> None:
    location = _read_settings(_location_path())
    places = _recorded_places(location)
    if before := location.get("data_directory"):
        # Not in the list yet: the file may have been locked when it was chosen.
        places.setdefault(Path(os.path.abspath(before)), None)
    _save_location(location, location | {"data_directory": str(directory)}, places)
    if not data_directory_is_fixed() and data_directory() != directory:
        raise OSError(f"{_location_path()} could not be written")


def download_places() -> dict[Path, int | None]:
    """Every folder that can hold downloads: the present one, the usual ones, and
    those used before, where downloads stay when another place is chosen without
    moving them, or when a move is stopped. Each with the number of its disk (see
    record_place), if known. Raises OSError if what says so cannot be read."""
    location = _read_settings(_location_path())
    places = (os.getenv("SLIDELOGUE_DATA"), location.get("data_directory"),
              *usual_places())
    return (dict.fromkeys(Path(os.path.abspath(place)) for place in places if place)
            | _recorded_places(location))


def usual_places() -> list[Path]:
    """Where downloads can be without anything saying so."""
    return [default_data_directory(), _local_directory()]


def _recorded_places(location: dict[str, str]) -> dict[Path, int | None]:
    # One per line, with a tab before the number, for _read_settings knows only text.
    lines = (line.partition("\t") for line in location.get("places", "").splitlines())
    return {Path(place): int(disk) if disk.isdecimal() else None
            for place, _, disk in lines if place}


def record_place(directory: Path) -> None:
    """Remember that downloads are put there, for the uninstaller to find them.

    With the number Windows gives the disk when it is formatted: another disk can
    have the same drive letter later.
    """
    place = Path(os.path.abspath(directory))
    if place == _local_directory():
        return  # looked into anyway, unlike the app's folder once it is in another
    try:
        disk = os.stat(place).st_dev  # first: another window may change the file meanwhile
        location = _read_settings(_location_path())
    except OSError:
        return  # locked just now: better this one lost than all the others
    _save_location(location, location, _recorded_places(location) | {place: disk})


def forget_place(directory: Path) -> None:
    """Nothing is left there."""
    gone = Path(os.path.abspath(directory))
    try:
        location = _read_settings(_location_path())
    except OSError:
        return
    changed = dict(location)
    if (chosen := location.get("data_directory")) and Path(os.path.abspath(chosen)) == gone:
        del changed["data_directory"]
    places = _recorded_places(location)
    places.pop(gone, None)
    _save_location(location, changed, places)


def _save_location(
    before: dict[str, str], changed: dict[str, str], places: dict[Path, int | None]
) -> None:
    changed = changed | {"places": "\n".join(
        f"{place}\t{'' if disk is None else disk}" for place, disk in places.items()
        if place != _local_directory())}  # which is looked into anyway
    if changed != {"places": "", **before}:
        save_settings(changed, _location_path())


def same_folder(first: str, second: str) -> bool:
    """Whether two paths are one folder, also when one is relative, or a mapped
    drive and the other the share behind it.

    Never looks at the disk: the window asks at every letter typed, and a
    network drive that is off line takes half a minute to answer.
    """
    if not first.strip() or not second.strip():
        return False
    paths = []
    for path in (first, second):
        path = Path(os.path.abspath(Path(path.strip()).expanduser()))
        share = _share_behind(path.drive)
        paths.append(Path(share, *path.parts[1:]) if share else path)
    return paths[0] == paths[1]


def _share_behind(drive: str) -> str | None:
    """The network share a drive letter stands for, which Windows remembers
    whether or not it can be reached."""
    if sys.platform != "win32" or len(drive) != 2:
        return None
    name = ctypes.create_unicode_buffer(1024)
    size = ctypes.c_ulong(len(name))
    failed = ctypes.WinDLL("mpr").WNetGetConnectionW(drive, name, ctypes.byref(size))
    return None if failed else name.value + "\\"


def save_settings(values: dict[str, str], path: Path | None = None) -> None:
    """Replaces the file in one go, so nobody ever reads, or is left with, half of it."""
    target = path or settings_path()
    partial = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with partial.open("w", encoding="utf-8") as file:
                file.write(json.dumps(values, ensure_ascii=False, indent=2))
                file.flush()
                os.fsync(file.fileno())
            _patiently(lambda: partial.replace(target))
        finally:
            partial.unlink(missing_ok=True)
    except OSError:
        pass  # Remembering choices is a convenience, not worth an error dialog.
