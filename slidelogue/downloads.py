"""What the app downloads for itself: speech models, graphics card support, and
the programs that fetch links.

New downloads and complete files reused from the download cache are checked
against pinned SHA-256 hashes. Interrupted downloads resume where they stopped.
Installed files are separate from that cache. In particular, yt-dlp updates itself.

Nothing here needs faster-whisper, so the window can look and download without
loading it.
"""

from __future__ import annotations

import ctypes
import hashlib
import http.client
import os
import shutil
import stat
import sys
import time
import urllib.request
import zipfile
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, ContextManager, Iterator

from .settings import (
    FOLDER_NAME,
    MARKER,
    data_directory,
    data_directory_is_fixed,
    default_data_directory,
    forget_place,
    record_place,
    remember_data_directory,
    same_folder,
)

# Called with bytes done and bytes in total.
ProgressCallback = Callable[[int, int], None]

_CHUNK = 1024 * 1024
_TIMEOUT_SECONDS = 30
# Given up after this many tries in a row that brought nothing at all.
_TRIES = 4
_PAUSE_SECONDS = 3


class DownloadError(RuntimeError):
    """A download that failed, worded for the user."""


class DownloadCancelled(DownloadError):
    """The user stopped a download; what was fetched is kept for next time."""


@dataclass(frozen=True)
class RemoteFile:
    name: str
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Model:
    """A speech model that can be downloaded."""

    name: str
    note: str
    files: tuple[RemoteFile, ...]

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files)


def _model(name: str, note: str, repository: str, revision: str,
           *files: tuple[str, int, str]) -> Model:
    base = f"https://huggingface.co/{repository}/resolve/{revision}"
    return Model(name, note, tuple(
        RemoteFile(file, f"{base}/{file}", size, sha256) for file, size, sha256 in files))


_TOKENIZER = ("tokenizer.json", 2203239,
              "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab")
_VOCABULARY = ("vocabulary.txt", 459861,
               "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913")
_PREPROCESSOR = ("preprocessor_config.json", 340,
                 "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711")
_VOCABULARY_V3 = ("vocabulary.json", 1068114,
                  "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1")

# OpenAI's Whisper models in the form faster-whisper reads (MIT), best first.
MODELS: tuple[Model, ...] = (
    _model(
        "turbo", "Recommended: accurate and fast",
        "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
        ("config.json", 2263,
         "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
        ("tokenizer.json", 2710337,
         "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
        _PREPROCESSOR, _VOCABULARY_V3,
        ("model.bin", 1617884929,
         "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
    ),
    _model(
        "large-v3", "Slower than turbo, about as accurate",
        "Systran/faster-whisper-large-v3",
        "edaa852ec7e145841d8ffdb056a99866b5f0a478",
        ("config.json", 2394,
         "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9"),
        ("tokenizer.json", 2480617,
         "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca"),
        _PREPROCESSOR, _VOCABULARY_V3,
        ("model.bin", 3087284237,
         "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"),
    ),
    _model(
        "medium", "For when turbo repeats itself or invents lines",
        "Systran/faster-whisper-medium",
        "08e178d48790749d25932bbc082711ddcfdfbc4f",
        ("config.json", 2257,
         "3622a2ddc41ec0e0fd4e68c13c6830f03b90c38d89aaad184de02c8c642cf807"),
        _TOKENIZER, _VOCABULARY,
        ("model.bin", 1527906378,
         "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae"),
    ),
    _model(
        "small", "Small download; many more mistakes outside English",
        "Systran/faster-whisper-small",
        "536b0662742c02347bc0e980a01041f333bce120",
        ("config.json", 2370,
         "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
        _TOKENIZER, _VOCABULARY,
        ("model.bin", 483546902,
         "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
    ),
    _model(
        "base", "For slow computers, English only",
        "Systran/faster-whisper-base",
        "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
        ("config.json", 2309,
         "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a"),
        _TOKENIZER, _VOCABULARY,
        ("model.bin", 145217532,
         "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
    ),
)

# Only offered on Windows for now: elsewhere the transcriber would need NVIDIA's
# libraries under their Linux names, which it does not look for.
GPU_SUPPORT_OFFERED = sys.platform == "win32"
# NVIDIA's own package, from the Python Package Index: NVIDIA's licence covers
# the user's copy, and nothing of it is passed on by this app. cuBLAS is the only
# part faster-whisper needs; cuDNN, which its own guide also asks for, is not.
GPU_PACKAGE = RemoteFile(
    "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl",
    "https://files.pythonhosted.org/packages/20/e2/"
    "fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
    "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl",
    553162896,
    "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661",
)
# For links. Official builds: yt-dlp (Unlicense) updates itself from here on, see
# programs.py. Deno (MIT) runs the JavaScript YouTube hides its streams behind.
if sys.platform == "win32":
    YT_DLP = RemoteFile(
        "yt-dlp.exe",
        "https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.06/yt-dlp.exe",
        23634477,
        "ac8abef21e2c2a6a341cff7969b05497aad40390b22beb5ab1bd1cdcf8792df5",
    )
    DENO_PACKAGE = RemoteFile(
        "deno-x86_64-pc-windows-msvc.zip",
        "https://github.com/denoland/deno/releases/download/v2.9.9/deno-x86_64-pc-windows-msvc.zip",
        44360302,
        "efdeb5d780faba02b4af2dddaaae6b360c188f97f0e43774df56e0240b7aeade",
    )
    DENO = "deno.exe"
else:  # Linux on x86-64, the one other system there is a build for
    YT_DLP = RemoteFile(
        "yt-dlp",
        "https://github.com/yt-dlp/yt-dlp/releases/download/2026.12.06/yt-dlp_linux",
        41146552,
        "babeaad74de6d6457ea026b3934fff8de57e0d65a353d93895957af07c427046",
    )
    DENO_PACKAGE = RemoteFile(
        "deno-x86_64-unknown-linux-gnu.zip",
        "https://github.com/denoland/deno/releases/download/v2.9.9/"
        "deno-x86_64-unknown-linux-gnu.zip",
        43134427,
        "96d071a7efe3104f3aab665ea4cfd7be8268a9b0e1ecdb4648b0108da91dd909",
    )
    DENO = "deno"
LINK_PROGRAMS_SIZE = YT_DLP.size + DENO_PACKAGE.size
_DENO_UNPACKED_BYTES = 150_000_000
# Says by its date when yt-dlp last looked for a newer version of itself.
YT_DLP_UPDATED = "yt-dlp-updated"

GPU_LIBRARIES = ("cublas64_12.dll", "cublasLt64_12.dll")
_GPU_LICENCE = "License.txt"
_GPU_UNPACKED_BYTES = 800_000_000
_CUDA_12 = 12000

_FILE_IN_USE = 32  # what Windows calls ERROR_SHARING_VIOLATION


def models_directory() -> Path:
    return data_directory() / "models"


def gpu_directory() -> Path:
    return data_directory() / "gpu"


def programs_directory() -> Path:
    return data_directory() / "programs"


@dataclass(frozen=True)
class InstalledModel:
    name: str
    path: Path
    size_bytes: int

    @property
    def label(self) -> str:
        return f"{self.name} ({self.size_bytes / 1_073_741_824:.1f} GB)"


def installed_models(directory: Path | None = None) -> list[InstalledModel]:
    """Models already on disk, best first. Anything absent has to be downloaded,
    and so has one that is there in part, such as after a move that was stopped."""
    directory = directory or models_directory()
    return [InstalledModel(model.name, directory / model.name, model.size)
            for model in MODELS
            if all(_same_size(directory / model.name / file.name, file.size)
                   for file in model.files)]


def gpu_support_installed() -> bool:
    return all((gpu_directory() / name).is_file() for name in GPU_LIBRARIES)


def gpu_support_found() -> bool:
    """Whether there is any, be it from NVIDIA's own installer."""
    return gpu_support_installed() or all(shutil.which(name) for name in GPU_LIBRARIES)


def nvidia_gpu() -> str | None:
    """The name of an NVIDIA graphics card that can be used, or None.

    Asked of the driver itself, which is there whenever the card works. One too
    old for CUDA 12 (before 2023) counts as no card.
    """
    if os.name != "nt":
        return None
    try:
        cuda = ctypes.WinDLL("nvcuda.dll")
        version, count, device = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        name = ctypes.create_string_buffer(256)
        if (
            cuda.cuInit(0)
            or cuda.cuDriverGetVersion(ctypes.byref(version))
            or version.value < _CUDA_12
            or cuda.cuDeviceGetCount(ctypes.byref(count))
            or count.value < 1
            or cuda.cuDeviceGet(ctypes.byref(device), 0)
            or cuda.cuDeviceGetName(name, len(name), device)
        ):
            return None
    except (OSError, AttributeError):
        return None
    return name.value.decode("utf-8", "replace") or None


def install_model(
    model: Model, on_progress: ProgressCallback, cancelled: Callable[[], bool]
) -> Path:
    """Download a model. It appears in place only once every file is checked."""
    target = models_directory() / model.name
    partial = target.with_name(f"{model.name}.partial")
    _prepare(partial, model.size)
    before = 0
    for file in model.files:
        fetch(file, partial / file.name,
              lambda done, _total, before=before: on_progress(before + done, model.size),
              cancelled)
        before += file.size
    _put_in_place(partial, target)
    return target


def install_gpu_support(
    on_progress: ProgressCallback, cancelled: Callable[[], bool]
) -> Path:
    """Download NVIDIA's package and unpack the two libraries needed from it."""
    target = gpu_directory()
    partial = target.with_name("gpu.partial")
    _prepare(partial, GPU_PACKAGE.size + _GPU_UNPACKED_BYTES)
    package = partial / GPU_PACKAGE.name
    fetch(GPU_PACKAGE, package, on_progress, cancelled)
    unpacked = partial / "unpacked"
    shutil.rmtree(unpacked, ignore_errors=True)
    try:
        unpacked.mkdir()
        with zipfile.ZipFile(package) as archive:
            for entry in archive.namelist():
                name = entry.rsplit("/", 1)[-1]
                # The licence stays with the libraries it is about.
                if name in GPU_LIBRARIES or "/licenses/" in entry and name:
                    with archive.open(entry) as source, (unpacked / name).open("wb") as copy:
                        shutil.copyfileobj(source, copy, _CHUNK)
        _put_in_place(unpacked, target)
    except (OSError, zipfile.BadZipFile) as error:
        raise DownloadError(f"Graphics card support could not be unpacked: {error}") from error
    shutil.rmtree(partial, ignore_errors=True)
    return target


def install_link_programs(
    on_progress: ProgressCallback, cancelled: Callable[[], bool]
) -> Path:
    """Download yt-dlp and Deno, whichever is not there yet."""
    target = programs_directory()
    partial = target.with_name("programs.partial")
    _prepare(partial, LINK_PROGRAMS_SIZE + _DENO_UNPACKED_BYTES)
    try:
        target.mkdir(parents=True, exist_ok=True)
        # One already there has been updating itself, so it is newer than this.
        if not (target / YT_DLP.name).is_file():
            fetch(YT_DLP, partial / YT_DLP.name,
                  lambda done, _total: on_progress(done, LINK_PROGRAMS_SIZE), cancelled)
            _make_runnable(partial / YT_DLP.name)
            (partial / YT_DLP.name).replace(target / YT_DLP.name)
        if not (target / DENO).is_file():
            package = partial / DENO_PACKAGE.name
            fetch(DENO_PACKAGE, package,
                  lambda done, _total: on_progress(YT_DLP.size + done, LINK_PROGRAMS_SIZE),
                  cancelled)
            with zipfile.ZipFile(package) as archive:
                archive.extract(DENO, partial)
            _make_runnable(partial / DENO)
            (partial / DENO).replace(target / DENO)
    except (OSError, KeyError, zipfile.BadZipFile) as error:
        raise DownloadError(f"yt-dlp and Deno could not be set up: {error}") from error
    shutil.rmtree(partial, ignore_errors=True)
    return target


def _make_runnable(program: Path) -> None:
    """Downloads and zip files lose the mark that lets a program run, except on
    Windows, which has none."""
    if os.name != "nt":
        program.chmod(program.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _prepare(partial: Path, size: int) -> None:
    """Make the folder for a download, and check that the disk has room for it."""
    try:
        _claim(data_directory())
        partial.mkdir(parents=True, exist_ok=True)
        have = sum(file.stat().st_size for file in partial.iterdir() if file.is_file())
    except OSError as error:
        # The app can be in a folder that only an administrator may write to.
        raise DownloadError(f"Could not write to {partial.parent}: {error}. Choose another "
                            "folder with Change….") from error
    _check_room(partial.parent, size - have)


def _check_room(directory: Path, size: int) -> None:
    try:
        free = shutil.disk_usage(directory).free
    except OSError as error:
        raise DownloadError(f"Could not write to {directory}: {error}") from error
    if free < size:
        raise DownloadError(
            f"Not enough room on the disk: {size / 1e9:.1f} GB needed in "
            f"{directory}, {free / 1e9:.1f} GB free."
        )


# ---------------------------------------------------------------- location


def _claim(directory: Path) -> None:
    """Make `directory` if need be, and mark it as the app's."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / MARKER).touch()
    record_place(directory)


def location_for(folder: Path) -> Path:
    """Where downloads go when the user picks `folder`: a folder of their own in it,
    so that they never mix with what else is there, or `folder` if it is one already.
    The `models` in one, which is what the window shows, means the same."""
    ours = (data_directory(), default_data_directory())
    for place in (folder, folder.parent) if folder.name.lower() == "models" else (folder,):
        if any(same_folder(str(place), str(our)) for our in ours) or (place / MARKER).is_file():
            return place
    return folder / FOLDER_NAME


def downloads_in(directory: Path) -> list[Path]:
    """The files in `directory` that the app downloads, by name, and no others:
    with SLIDELOGUE_DATA it can be a folder that holds the user's own too."""
    files = []
    for model in MODELS:
        folder = directory / "models" / model.name
        partial = folder.with_name(f"{model.name}.partial")
        files += [folder / file.name for file in model.files]
        files += [partial / f"{file.name}{end}" for file in model.files for end in ("", ".part")]
    partial = directory / "gpu.partial"
    files += [partial / f"{GPU_PACKAGE.name}{end}" for end in ("", ".part")]
    files += [folder / name for folder in (directory / "gpu", partial / "unpacked")
              for name in (*GPU_LIBRARIES, _GPU_LICENCE)]
    files += [directory / "programs" / name for name in (YT_DLP.name, DENO, YT_DLP_UPDATED)]
    partial = directory / "programs.partial"
    files += [partial / f"{file.name}{end}" for file in (YT_DLP, DENO_PACKAGE)
              for end in ("", ".part")]
    files.append(partial / DENO)
    return [file for file in files if file.is_file()]


def hold_downloads(model: str) -> ContextManager[Path]:
    """Keep a model and graphics card support where they are; see _hold."""
    return _hold(f"models/{model}", "gpu")


def hold_link_programs() -> ContextManager[Path]:
    """Keep yt-dlp and Deno where they are; see _hold. yt-dlp starts Deno when it
    needs it, and _in_use cannot tell that a program is merely running."""
    return _hold("programs")


@contextmanager
def _hold(*folders: str) -> Iterator[Path]:
    """The folder downloads are in, with what is in these folders of it kept there
    until the caller is done.

    The files are held open, which on Windows means nobody can delete them, so
    another window that moves the downloads meanwhile leaves these behind.
    """
    place: Path | None = None
    files: list[BinaryIO] = []
    try:
        # Again if they were moved away just while being opened.
        while place != (now := data_directory()):
            for file in files:
                file.close()
            place, files = now, []
            for path in downloads_in(place):
                if path.parent in [place / folder for folder in folders]:
                    try:
                        files.append(path.open("rb"))
                    except OSError:
                        pass  # gone, or for the engine to complain about
        yield place
    finally:
        for file in files:
            file.close()


def _in_use(file: Path) -> bool:
    """Whether a program has it open. Windows then refuses any new name, its own too."""
    try:
        file.rename(file)
    except OSError as error:
        return getattr(error, "winerror", None) == _FILE_IN_USE
    return False


def downloaded_bytes() -> int:
    try:
        return sum(file.stat().st_size for file in downloads_in(data_directory()))
    except OSError:
        return 0


def _files_of(folder: str) -> list[Path]:
    """What was downloaded into `folder`, such as "models/turbo", and what a stopped
    download of it left."""
    place = data_directory()
    folders = {place / folder, place / f"{folder}.partial"}
    return [file for file in downloads_in(place) if folders.intersection(file.parents)]


def downloaded_size(folder: str) -> int:
    try:
        return sum(file.stat().st_size for file in _files_of(folder))
    except OSError:
        return 0


def delete_download(folder: str) -> None:
    """Delete what _files_of finds. Nothing is, if any of it is in use."""
    try:
        files = _files_of(folder)
        if any(_in_use(file) for file in files):
            raise DownloadError(
                "It is in use: another window or tools/run_queue.py is transcribing or "
                "downloading. Delete it when that is done.")
        for file in files:
            file.unlink(missing_ok=True)
        remove_empty_folders(data_directory(), files)
    except OSError as error:
        raise DownloadError(f"Not everything could be deleted: {error}") from error


def change_location(target: Path) -> None:
    """Keep downloads in `target` from now on, leaving earlier ones where they are."""
    _check_location(target)
    try:
        remember_data_directory(target)
    except OSError as error:
        raise DownloadError(f"The new place could not be remembered: {error}") from error


def _check_location(target: Path) -> None:
    present = data_directory()
    if present in target.parents:
        raise DownloadError(
            f"{target} is inside the present place. Choose a folder somewhere else.")
    try:
        if not data_directory_is_fixed():
            # Or the mark that `target` gets would make it the place to look in, even
            # if the move is then stopped.
            remember_data_directory(present)
        _claim(target)
    except OSError as error:
        raise DownloadError(f"Could not write to {target}: {error}") from error


def move_location(
    target: Path, on_progress: ProgressCallback, cancelled: Callable[[], bool]
) -> list[Path]:
    """Keep downloads in `target`, and take the earlier ones there.

    Everything is copied before anything is deleted, so stopping, or a disk that
    fills up or is unplugged, leaves the app working with what it had. Returns the
    files that could not be deleted, such as a model somebody started to use.
    """
    source = data_directory()
    if same_folder(str(source), str(target)):
        return []
    _check_location(target)
    try:
        files = downloads_in(source)
        if any(_in_use(file) for file in files):
            raise DownloadError(
                "The downloads are in use: another window or tools/run_queue.py is "
                "transcribing or downloading. Move them when it is done.")
        sizes = {file: file.stat().st_size for file in files}
        total = sum(sizes.values())
        missing = [file for file in files
                   if not _same_content(file, target / file.relative_to(source),
                                        sizes[file], cancelled)]
        _check_room(target, sum(sizes[file] for file in missing))
        done = total - sum(sizes[file] for file in missing)
        for file in missing:
            copy = target / file.relative_to(source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            moving = copy.with_name(f"{copy.name}.moving")
            try:
                with file.open("rb") as reader, moving.open("wb") as writer:
                    while block := reader.read(_CHUNK):
                        if cancelled():
                            raise DownloadCancelled("The move was stopped.")
                        writer.write(block)
                        done += len(block)
                        on_progress(done, total)
                    # Out of Windows' memory and onto the disk, for the original
                    # is about to go.
                    writer.flush()
                    os.fsync(writer.fileno())
                # yt-dlp and Deno stay runnable, outside Windows. A disk such as
                # FAT, which has no modes, refuses; its files can all be run.
                with suppress(OSError):
                    shutil.copymode(file, moving)
                moving.replace(copy)
            finally:
                moving.unlink(missing_ok=True)
        remember_data_directory(target)
    except OSError as error:
        raise DownloadError(
            f"The downloads could not be moved, and stay in {source}: {error}") from error
    left = []
    for file in files:
        try:
            # The two places, or folders in them, can be one under two names: through
            # a link, say. Then there is no copy, and this is the only file.
            if not os.path.samefile(file, target / file.relative_to(source)):
                file.unlink()
        except OSError:
            left.append(file)
    try:
        if not left and not os.path.samefile(source, target):
            (source / MARKER).unlink()
            forget_place(source)
    except OSError:
        pass
    remove_empty_folders(source, files)
    return left


def remove_empty_folders(directory: Path, deleted: list[Path]) -> None:
    """Take away the folders that deleting these files from `directory` emptied."""
    for folder in (*(file.parent for file in deleted), directory / "gpu.partial",
                   directory / "models", directory):
        try:
            # Looked into first: a link would go even with something in its folder.
            if not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass


def _same_size(file: Path, size: int) -> bool:
    try:
        return file.stat().st_size == size
    except OSError:
        return False


def _digest(path: Path, cancelled: Callable[[], bool]) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(_CHUNK):
            if cancelled():
                raise DownloadCancelled("Verification was stopped.")
            digest.update(block)
    return digest.hexdigest()


def _same_content(source: Path, target: Path, size: int, cancelled: Callable[[], bool]) -> bool:
    # Never discard a good original because a damaged copy had the right length.
    return (_same_size(target, size)
            and (source.samefile(target) or _digest(source, cancelled) == _digest(target, cancelled)))


def _put_in_place(made: Path, target: Path) -> None:
    try:
        if not target.exists():
            made.replace(target)
            return
        # Over an older or damaged copy, file by file: the user may keep something
        # of their own in a folder of this name.
        for file in list(made.iterdir()):
            file.replace(target / file.name)
        made.rmdir()
    except OSError as error:
        raise DownloadError(f"Could not save to {target}: {error}") from error


def fetch(
    file: RemoteFile,
    target: Path,
    on_progress: ProgressCallback,
    cancelled: Callable[[], bool],
) -> None:
    """Download one file to `target`, carrying on from an earlier attempt.

    Reuses only a verified copy. Raises DownloadCancelled when asked
    to stop, keeping what was fetched, and DownloadError when it cannot be done.
    """
    part = target.with_name(f"{target.name}.part")
    try:
        if _same_size(target, file.size) and _digest(target, cancelled) == file.sha256:
            on_progress(file.size, file.size)
            return
        with part.open("ab+") as output:
            digest = _fetch_into(output, file, on_progress, cancelled)
        if digest != file.sha256:
            part.unlink()
            raise DownloadError(f"{file.name} arrived damaged. Try the download again.")
        part.replace(target)
    except OSError as error:
        raise DownloadError(f"Could not save {file.name}: {error}") from error


def _fetch_into(
    output: BinaryIO,
    file: RemoteFile,
    on_progress: ProgressCallback,
    cancelled: Callable[[], bool],
) -> str:
    """Append what is still missing of `file`; returns the SHA-256 of it all."""
    digest = hashlib.sha256()
    done = 0
    output.seek(0)
    while block := output.read(_CHUNK):
        if cancelled():
            raise DownloadCancelled("Verification was stopped.")
        digest.update(block)
        done += len(block)

    tries = _TRIES
    while done < file.size:
        started_at = done
        problem: object = "the connection was closed"
        try:
            request = urllib.request.Request(
                file.url, headers={"User-Agent": "Mozilla/5.0", "Range": f"bytes={done}-"})
            reply = urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS)
        except (OSError, http.client.HTTPException) as error:
            problem = getattr(error, "reason", None) or error
        else:
            with reply:
                if done and reply.status != 206:  # sent from the start again
                    output.truncate(0)
                    digest, done, started_at = hashlib.sha256(), 0, 0
                while done < file.size:
                    if cancelled():
                        raise DownloadCancelled("The download was stopped.")
                    try:
                        block = reply.read(min(_CHUNK, file.size - done))
                    except (OSError, http.client.HTTPException) as error:
                        problem = error
                        break
                    if not block:
                        break
                    output.write(block)
                    digest.update(block)
                    done += len(block)
                    on_progress(done, file.size)
        if done < file.size:
            tries = _TRIES if done > started_at else tries - 1
            if not tries:
                raise DownloadError(
                    f"Could not download {file.name}: {problem}. Check the internet "
                    "connection and try again; it carries on where it stopped."
                )
            for _ in range(_PAUSE_SECONDS * 10):
                if cancelled():
                    raise DownloadCancelled("The download was stopped.")
                time.sleep(0.1)
    return digest.hexdigest()
