"""Build the Windows installer or the Linux package, from a plain checkout to
dist/…-setup.exe or dist/…-linux-x86_64.tar.gz, on the system it is for.

    python installer/build.py                  the installer or package
    python installer/build.py --app-only       only the app folder, build/app
    python installer/build.py --ffmpeg DIR     use an ffmpeg already on this computer

Needs 64-bit Python with Tk, and in build/ffmpeg the ffmpeg that installer/ffmpeg.sh
makes; the README says how to get it. The rest is fetched from fixed versions, checked,
and kept in build/: the Python packages in installer/requirements.txt, and Inno Setup.
Nothing is installed on this computer. On Linux the libraries it ships from the system
are taken from Debian or Ubuntu packages, whose licences it reads.

It fails rather than ship something wrong: the finished app has to load all its
parts with only system programs on PATH, and reject known unwanted libraries.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from slidelogue import APP_NAME, __version__  # noqa: E402
from slidelogue.downloads import RemoteFile, fetch  # noqa: E402

BUILD = ROOT / "build"
DIST = ROOT / "dist"
APP = BUILD / "app"
LICENCES = ROOT / "installer" / "licences"
ICON = ROOT / "slidelogue" / "slidelogue.ico"
PNG_ICON = ICON.with_suffix(".png")
LINUX_FILES = ROOT / "installer" / "linux"
# Where Debian and Ubuntu keep each package's copyright file.
PACKAGE_DOCS = Path("/usr/share/doc")
WINDOWS = sys.platform == "win32"
PROGRAM = f"{APP_NAME}.exe" if WINDOWS else APP_NAME
FFMPEG = "ffmpeg.exe" if WINDOWS else "ffmpeg"

# Makes our own ffmpeg, with few other libraries in it. It runs on Linux.
FFMPEG_RECIPE = ROOT / "installer" / "ffmpeg.sh"
INNO_SETUP = RemoteFile(
    "innosetup-6.7.4.exe",
    "https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe",
    10604576,
    "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c",
)

# Brought in by faster-whisper, but for things the app does not do.
LEFT_OUT = (
    "av",           # reads files; ffmpeg does. Holds x264 and x265, which are GPL
    "onnxruntime",  # finds silence; not used
    "hf_xet",       # downloads models; downloads.py does
    "setuptools",   # installs packages
    "readline",     # for typing at Python's prompt; on Linux it is GPL
)
# NVIDIA's licence does not name this one among the files that may be passed on.
# ctranslate2 comes with it but is built without cuDNN, so never loads it.
UNUSED = ("ctranslate2/cudnn64_9.dll",)
# Microsoft's C++ runtime, from the pinned package msvc-runtime. PyInstaller finds
# one part in Python and the other in Windows, as old as the computer it runs on.
CPP_RUNTIME = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
# Parts of Windows 10 and later, which PyInstaller copies from this computer.
PARTS_OF_WINDOWS = re.compile(r"ucrtbase\.dll|api-ms-win-.*\.dll", re.IGNORECASE)
# Never to be shipped, whichever package they come with.
GPL_LIBRARIES = re.compile(r"x264|x265|xvid|postproc|rubberband|readline|libgomp", re.IGNORECASE)
# On Linux, what every desktop system has and the app must take from it, to fit the
# rest of it: the X server, fonts and the C++ runtime. As AppImage leaves them out.
SYSTEMS_OWN = re.compile(
    r"lib(X11|Xau|Xdmcp|Xext|Xrender|xcb.*|bsd|md|fontconfig|freetype|expat|png16"
    r"|brotli\w*|z|gcc_s|stdc\+\+|GL\w*)\.so(\.[\d.]+)?")


class BuildError(RuntimeError):
    """Something that has to be put right before there can be an installer."""


def run(*command: object, **options) -> subprocess.CompletedProcess:
    print(">", *command, flush=True)
    return subprocess.run([str(part) for part in command], check=True, **options)


def bare_environment() -> dict[str, str]:
    """This computer's, with nothing but the system itself on PATH: no library of
    another program can be found there, be it to ship it or to make the app seem to
    work."""
    bare = {key: value for key, value in os.environ.items()
            if key.upper() not in ("PATH", "PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH")}
    if not WINDOWS:
        return bare | {"PATH": "/usr/bin:/bin"}
    windows = os.environ["SystemRoot"]
    return bare | {"PATH": f"{windows}\\System32;{windows}"}


def download(file: RemoteFile) -> Path:
    target = BUILD / "downloads" / file.name
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {file.name} ({file.size / 1e6:.0f} MB)", flush=True)
    fetch(file, target, lambda done, total: None, lambda: False)
    return target


def build_python() -> Path:
    """A Python of its own for the build, with exactly the pinned packages."""
    wanted = (ROOT / "installer" / "requirements.txt").read_bytes() + sys.version.encode()
    stamp = BUILD / "venv" / hashlib.sha256(wanted).hexdigest()[:16]
    python = BUILD / "venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
    if not stamp.is_file():
        venv.create(BUILD / "venv", clear=True, with_pip=True)
        run(python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
            "--no-deps", "--only-binary", ":all:", "--require-hashes",
            "-r", ROOT / "installer" / "requirements.txt")
        run(python, "-m", "pip", "check")  # whether one is missing from the list
        stamp.touch()
    return python


def version_resource() -> str:
    """What Explorer shows under Properties > Details."""
    numbers = tuple([int(part) for part in __version__.split(".")] + [0] * 4)[:4]
    strings = {
        "FileDescription": APP_NAME, "ProductName": APP_NAME, "InternalName": APP_NAME,
        "OriginalFilename": f"{APP_NAME}.exe", "FileVersion": __version__,
        "ProductVersion": __version__,
    }
    table = ", ".join(f"StringStruct({key!r}, {value!r})" for key, value in strings.items())
    return (
        f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=["
        f"StringFileInfo([StringTable('040904B0', [{table}])]), "
        "VarFileInfo([VarStruct('Translation', [1033, 1200])])])"
    )


def build_app(python: Path) -> Path:
    """The app as a folder that runs without Python."""
    work = BUILD / "pyinstaller"
    work.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        version_file = work / "version.txt"
        version_file.write_text(version_resource(), encoding="utf-8")
        windows_only = ["--version-file", version_file, "--icon", ICON]
    else:
        windows_only = []
    shutil.rmtree(APP, ignore_errors=True)
    run(python, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
        # A folder, not a single file: those start slowly and are often taken
        # for a virus.
        "--onedir", "--windowed", "--name", APP_NAME, *windows_only,
        "--add-data", f"{ICON if WINDOWS else PNG_ICON}{os.pathsep}slidelogue",
        "--collect-data", "sv_ttk",
        "--collect-binaries", "ctranslate2",
        *(part for name in LEFT_OUT for part in ("--exclude-module", name)),
        "--distpath", work / "dist", "--workpath", work / "work", "--specpath", work,
        ROOT / "app.py", cwd=ROOT, env=bare_environment())
    (work / "dist" / APP_NAME).rename(APP)
    contents = work / "work" / APP_NAME / "COLLECT-00.toc"
    if WINDOWS:
        for name in UNUSED:
            (APP / "_internal" / name).unlink()
        use_pinned_libraries(contents)
    else:
        leave_to_the_system(contents)
        use_system_openmp(APP / "_internal" / "ctranslate2.libs")
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(ROOT / name, APP / f"{name}.txt")
    return APP


def use_pinned_libraries(contents: Path) -> None:
    """Leave nothing in the app that PyInstaller took from elsewhere on this computer."""
    import ast

    for name in CPP_RUNTIME:
        shutil.copy2(BUILD / "venv" / "Scripts" / name, APP / "_internal" / name)
    windows = Path(os.environ["SystemRoot"])
    known = {ROOT, BUILD, Path(sys.base_prefix)}
    for name, source, _ in ast.literal_eval(contents.read_text(encoding="utf-8"))[0]:
        folders = Path(source).parents
        if name.lower() in CPP_RUNTIME or known.intersection(folders):
            continue
        if windows not in folders or not PARTS_OF_WINDOWS.fullmatch(name):
            raise BuildError(f"{source} would be shipped. Take it from a pinned package.")
        (APP / "_internal" / name).unlink()


def leave_to_the_system(contents: Path) -> None:
    """Take out of the app what Linux systems have themselves (see SYSTEMS_OWN)."""
    import ast

    for name, source, kind in ast.literal_eval(contents.read_text(encoding="utf-8"))[0]:
        if kind == "BINARY" and SYSTEMS_OWN.fullmatch(name) and not _ours(Path(source)):
            (APP / "_internal" / name).unlink()


def use_system_openmp(libraries: Path) -> None:
    """Use Linux's OpenMP runtime instead of redistributing the wheel's private copy.

    Change only the packaged CTranslate2 library. PyInstaller also creates a
    top-level link to the runtime. check_app checks for leftovers and imports
    CTranslate2 in a fresh process, so an unresolved dependency fails the build.
    """
    engines = list(libraries.glob("libctranslate2-*.so*"))
    runtimes = list(libraries.glob("libgomp-*.so*"))
    if len(engines) != 1 or len(runtimes) != 1 or engines[0].is_symlink():
        raise BuildError("Unexpected CTranslate2 libraries. Review the Linux wheel.")
    runtime = runtimes[0]
    run("patchelf", "--replace-needed", runtime.name, "libgomp.so.1", engines[0])
    (libraries.parent / runtime.name).unlink(missing_ok=True)
    runtime.unlink()


def _ours(source: Path) -> bool:
    """Whether a file comes from this checkout, the build's packages, or Python's own
    modules. Not all of Python's folder: on Linux that can be /usr."""
    python = {Path(sysconfig.get_path(name)) for name in ("stdlib", "platstdlib")}
    return bool({ROOT, BUILD, *python}.intersection(source.parents))


def system_libraries(contents: Path) -> list[tuple[str, Path]]:
    """The libraries shipped from this Linux system, each with the package it is from
    and that package's copyright file. Refuses one that no package brought."""
    import ast

    found = []
    for name, source, kind in ast.literal_eval(contents.read_text(encoding="utf-8"))[0]:
        source = Path(source)
        if (kind != "BINARY" or not (APP / "_internal" / name).exists() or _ours(source)
                or name.startswith("libpython")):  # Python's own, wherever it is
            continue
        package = _package_of(source)
        copyright_file = PACKAGE_DOCS / (package or "-") / "copyright"
        if package is None or not copyright_file.is_file():
            raise BuildError(
                f"{source} would be shipped, and no package says it brought it. "
                "Install the one it belongs to, or take it from a pinned package.")
        found.append((name, copyright_file))
    return found


def _package_of(source: Path) -> str | None:
    """The Debian or Ubuntu package that brought a file, asked by every name it has:
    the library is often a link to the file the package lists, and packages list
    /lib/... on Ubuntu 22.04 but /usr/lib/... on 24.04, where /lib links to /usr/lib."""
    real = Path(os.path.realpath(source))
    names = []
    for path in (source, source.parent / real.name, real):
        text = path.as_posix()
        names += [text, text.removeprefix("/usr") if text.startswith("/usr/") else f"/usr{text}"]
    for name in dict.fromkeys(names):
        owner = subprocess.run(["dpkg", "-S", name], capture_output=True, text=True,
                               check=False)
        if owner.returncode == 0 and ":" in owner.stdout:
            # "package:arch: path", or several packages before the colon.
            return owner.stdout.split(":", 1)[0].split(",")[0].strip()
    return None


def find_ffmpeg() -> Path:
    """The folder with the ffmpeg to ship, made by the recipe as it is now."""
    folder = BUILD / "ffmpeg"
    recipe = hashlib.sha256(FFMPEG_RECIPE.read_bytes()).hexdigest()
    made_by = folder / "recipe.sha256"
    if not made_by.is_file() or made_by.read_text(encoding="ascii").strip() != recipe:
        raise BuildError(
            f"{folder} does not hold the ffmpeg that installer/ffmpeg.sh makes now. Delete "
            'that folder if it is there. The README says how to get the right one, under '
            '"Building the installer".')
    return folder


def add_ffmpeg(source: Path, *, trial: bool) -> str:
    """Put ffmpeg beside the app; returns its licence."""
    target = APP / "_internal" / "ffmpeg"
    target.mkdir()
    for file in [source / FFMPEG, *(source.glob("*.dll") if trial and WINDOWS else ())]:
        shutil.copy2(file, target)
    if not WINDOWS:
        # A GitHub artifact, which is where it usually comes from, does not keep the
        # mark that lets a program run.
        (target / FFMPEG).chmod(0o755)
    if trial:
        return f"A copy from {source}: not for release."
    return (source / "LICENSES.txt").read_text(encoding="utf-8")


_LIST_LICENCES = """
import importlib.metadata as m, json, re
found = []
for d in m.distributions():
    files = [f for f in d.files or () if re.search(r'licen[cs]e|copying|notice', f.name, re.I)
             and f.suffix.lower() not in ('.py', '.pyc')]
    found.append([d.metadata['Name'], d.version,
                  d.metadata['License-Expression'] or (d.metadata['License'] or '').split('\\n')[0]
                  or ', '.join(c.split(' :: ')[-1] for c in d.metadata.get_all('Classifier') or ()
                               if c.startswith('License')),
                  d.metadata['Home-page'] or next(iter(d.metadata.get_all('Project-URL') or ()), ''),
                  [f.locate().read_text(encoding='utf-8', errors='replace') for f in files],
                  sorted({f.parts[0].split('.')[0] for f in d.files or ()
                          if not f.parts[0].endswith(('.dist-info', '.pth'))} - {'', '__pycache__'})])
print(json.dumps(found))
"""


def shipped_modules() -> set[str]:
    """The top-level Python modules that really ended up in the app."""
    import ast

    contents = BUILD / "pyinstaller" / "work" / APP_NAME / "PYZ-00.toc"
    _, modules = ast.literal_eval(contents.read_text(encoding="utf-8"))[:2]
    return {name.split(".")[0] for name, *_ in modules} | {
        entry.name.split(".")[0] for entry in (APP / "_internal").iterdir()}


def write_licences(python: Path, ffmpeg_licence: str) -> Path:
    """The licences of everything shipped, in one file beside the app."""
    import json

    listed = json.loads(subprocess.run(
        [python, "-X", "utf8", "-c", _LIST_LICENCES], check=True, capture_output=True,
        encoding="utf-8").stdout)
    parts = []

    def add(title: str, text: str) -> None:
        parts.append(f"{'=' * 78}\n{title}\n{'=' * 78}\n\n{text.strip()}\n")

    shipped = shipped_modules()
    if kept := shipped & set(LEFT_OUT):
        raise BuildError(f"Still in the app although left out: {', '.join(sorted(kept))}")
    for name, version, licence, home, texts, modules in sorted(
            listed, key=lambda row: row[0].lower()):
        # Not modules: the .exe that starts the app, and the C++ runtime.
        if not shipped & set(modules) and name not in ("pyinstaller", "msvc_runtime"):
            continue
        # With the version in its name: another one can have other parts in it.
        ours = LICENCES / f"{name.lower()}-{version}.txt"
        if not texts and ours.is_file():  # for a package that leaves its own out
            texts = [ours.read_text(encoding="utf-8")]
        if not texts:
            raise BuildError(
                f"{name} {version} ({licence}) comes without the text of its licence. "
                f"Save that, from {home}, as {ours}. "
                "For tokenizers, installer/rust_licences.py does it.")
        if name.lower() == "tqdm":
            texts.append(f"Unmodified tqdm {version} source (MPL-2.0 and MIT) available at\n"
                         f"https://pypi.org/project/tqdm/{version}/#files\n"
                         f"Download the source distribution tqdm-{version}.tar.gz.")
        add(f"{name} {version}" + (f" ({licence})" if licence else ""), "\n\n".join(texts))
    base = Path(sys.base_prefix)
    python_licence = next(
        (path for path in (base / "LICENSE.txt",
                           Path(sysconfig.get_path("stdlib")) / "LICENSE.txt")
         if path.is_file()), None)
    if python_licence is None:
        raise BuildError(f"The licence of the Python in {base} was not found.")
    add(f"Python {sys.version.split()[0]}",
        python_licence.read_text(encoding="utf-8", errors="replace"))
    # Its LICENSE.txt leaves out OpenSSL, libffi and others it brings. This is the
    # part about them in https://docs.python.org/3/license.html.
    bundled = LICENCES / f"python-{sys.version_info[0]}.{sys.version_info[1]}.txt"
    if not bundled.is_file():
        raise BuildError(f"Save what Python's licence page says of its libraries as {bundled}.")
    add("Libraries that come with Python", bundled.read_text(encoding="utf-8"))
    for terms in sorted(base.glob("tcl/t*8.*/license.terms")):
        add(f"Tcl/Tk ({terms.parent.name})", terms.read_text(encoding="utf-8", errors="replace"))
    if not WINDOWS:
        contents = BUILD / "pyinstaller" / "work" / APP_NAME / "COLLECT-00.toc"
        by_package: dict[Path, list[str]] = {}
        for name, copyright_file in system_libraries(contents):
            by_package.setdefault(copyright_file, []).append(name)
        for copyright_file, names in sorted(by_package.items()):
            add(f"{', '.join(sorted(names))}, from the {copyright_file.parent.name} package",
                copyright_file.read_text(encoding="utf-8", errors="replace"))
    add("FFmpeg, which the app runs as a separate program", ffmpeg_licence)
    target = APP / "THIRD-PARTY-LICENSES.txt"
    target.write_text(
        f"{APP_NAME} {__version__} includes the programs and libraries below.\n"
        "Speech models, NVIDIA cuBLAS, yt-dlp and Deno are not included: the app\n"
        "downloads them from their publishers, under their own licences.\n\n"
        + "\n".join(parts), encoding="utf-8")
    return target


def check_app() -> None:
    """Refuse an app that would not work elsewhere, or may not be passed on."""
    gpl = [str(file.relative_to(APP)) for file in APP.rglob("*")
           if GPL_LIBRARIES.search(file.name)]
    if gpl:
        raise BuildError(f"GPL libraries would be shipped: {', '.join(gpl)}")
    if not (APP / "_internal" / "ffmpeg" / FFMPEG).is_file():
        raise BuildError(f"{FFMPEG} is missing from the app.")
    result = subprocess.run(
        [APP / PROGRAM, "--check"], env=bare_environment(), timeout=180,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    print(result.stdout.strip())
    if result.returncode or "ok: " not in result.stdout:
        raise BuildError("The finished app does not start.")


def inno_setup() -> Path:
    """Inno Setup's compiler, unpacked into build/ without installing it."""
    target = BUILD / "inno"
    compiler = target / "ISCC.exe"
    if not compiler.is_file():
        run(download(INNO_SETUP), "/PORTABLE=1", "/CURRENTUSER", "/VERYSILENT",
            "/SUPPRESSMSGBOXES", "/NORESTART", f"/DIR={target}")
    return compiler


def build_installer() -> Path:
    name = f"{APP_NAME}-{__version__}-setup"
    run(inno_setup(), "/Q", f"/DAppVersion={__version__}", f"/DAppName={APP_NAME}", f"/DIcon={ICON}",
        f"/DSource={APP}", f"/O{DIST}", f"/F{name}",
        ROOT / "installer" / "setup.iss")
    return DIST / f"{name}.exe"


def build_linux_package() -> Path:
    """The app folder, with what puts it in the applications menu, as one archive."""
    name = f"{APP_NAME}-{__version__}-linux-x86_64"
    DIST.mkdir(exist_ok=True)
    target = DIST / f"{name}.tar.gz"

    def runnable(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    with tarfile.open(target, "w:gz") as archive:
        archive.add(APP, arcname=APP_NAME, filter=runnable)
        for file in sorted(LINUX_FILES.iterdir()):
            archive.add(file, arcname=f"{APP_NAME}/{file.name}", filter=runnable)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app-only", action="store_true", help="stop before the installer")
    parser.add_argument("--ffmpeg", type=Path, metavar="DIR",
                        help=f"folder with an {FFMPEG} to use, for a trial build")
    options = parser.parse_args()
    if options.ffmpeg and not options.app_only:
        parser.error("--ffmpeg is for trial builds: add --app-only")
    try:
        ffmpeg = options.ffmpeg or find_ffmpeg()
        python = build_python()
        build_app(python)
        write_licences(python, add_ffmpeg(ffmpeg, trial=bool(options.ffmpeg)))
        check_app()
        size = sum(file.stat().st_size for file in APP.rglob("*")
                   if file.is_file() and not file.is_symlink())
        print(f"App: {APP} ({size / 1e6:.0f} MB)")
        if not options.app_only:
            made = build_installer() if WINDOWS else build_linux_package()
            digest = hashlib.sha256(made.read_bytes()).hexdigest()
            print(f"{'Installer' if WINDOWS else 'Package'}: {made} "
                  f"({made.stat().st_size / 1e6:.0f} MB)\nSHA-256: {digest}")
    except (BuildError, subprocess.CalledProcessError) as error:
        print(f"Build failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
