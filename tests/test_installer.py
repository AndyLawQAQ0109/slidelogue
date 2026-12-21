"""What the installer has to know about the app, kept in step with it."""

import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue.programs import RUNNING_MARK
from slidelogue.removal import DELETE_FLAG, LOCATION_FILE
from slidelogue.settings import MARKER

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "installer" / "setup.iss"
sys.path.insert(0, str(_ROOT / "installer"))

import build  # noqa: E402
import rust_licences  # noqa: E402


class SetupScriptTests(TestCase):
    def setUp(self) -> None:
        self.script = _SCRIPT.read_text(encoding="utf-8")

    def test_it_asks_to_close_the_app_first(self) -> None:
        self.assertIn(f"\nAppMutex={RUNNING_MARK}\n", self.script)

    def test_deleting_is_left_to_the_app_which_knows_where_things_are(self) -> None:
        self.assertIn(f"'{DELETE_FLAG} ", self.script)
        self.assertNotIn("DelTree", self.script)

    def test_an_update_leaves_the_downloads_in_the_apps_folder_alone(self) -> None:
        section = self.script.split("[InstallDelete]")[1].split("\n[")[0]
        deleted = [line for line in section.splitlines() if line.startswith("Type:")]
        self.assertEqual(deleted, [r'Type: filesandordirs; Name: "{app}\_internal"'])
        self.assertNotIn("[UninstallDelete]", self.script)

    def test_it_does_not_ask_about_a_folder_that_holds_only_downloads(self) -> None:
        # Left by an uninstall. About any other folder it still asks.
        self.assertIn("\nDirExistsWarning=no\n", self.script)
        self.assertIn(f"not FileExists(AddBackslash(Folder) + '{MARKER}')", self.script)
        self.assertIn("SetupMessage(msgDirExists)", self.script)

    def test_it_says_where_things_are_when_the_app_cannot(self) -> None:
        for place in ("ExpandConstant('{app}')", r"{localappdata}\{#AppName}", r"{userappdata}\{#AppName}", LOCATION_FILE):
            self.assertIn(place, self.script)


class LicenceTests(TestCase):
    def test_the_saved_licences_are_those_of_the_versions_shipped(self) -> None:
        # Another version can have other software built into it.
        pinned = (_ROOT / "installer" / "requirements.txt").read_text(encoding="utf-8")
        versions = dict(re.findall(r"^([\w-]+)==([^\s;]+)", pinned, re.MULTILINE))
        for file in (_ROOT / "installer" / "licences").glob("*.txt"):
            name, version = file.stem.rsplit("-", 1)
            if name != "python":
                self.assertEqual(version, versions[name], file.name)

    def test_installer_dependencies_have_wheel_hashes(self) -> None:
        requirements = (_ROOT / "installer" / "requirements.txt").read_text(encoding="utf-8")
        for line in requirements.replace("\\\n", "").splitlines():
            if line and not line.startswith("#"):
                self.assertRegex(line, r"==\S+.* --hash=sha256:[0-9a-f]{64}$")

    def test_the_app_has_a_licence_and_says_whose_it_is(self) -> None:
        self.assertIn("Apache License", (_ROOT / "LICENSE").read_text(encoding="utf-8"))
        self.assertIn("The Slidelogue Authors", (_ROOT / "NOTICE").read_text(encoding="utf-8"))


class PinnedLibraryTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.app, self.contents = base / "app" / "_internal", base / "COLLECT-00.toc"
        pinned = base / "venv" / "Scripts"
        for folder in (self.app, pinned):
            folder.mkdir(parents=True)
        for name in build.CPP_RUNTIME:
            (pinned / name).write_text("pinned", encoding="utf-8")
        for patcher in (patch.object(build, "BUILD", base),
                        patch.object(build, "APP", base / "app"),
                        patch.object(sys, "base_prefix", "C:\\Python"),
                        patch.dict("os.environ", {"SystemRoot": "C:\\Windows"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def collected(self, *names: str, folder: str = "C:\\windows\\system32") -> None:
        """What PyInstaller leaves: the files, and its list of where they are from."""
        entries = [("mine.dll", "C:\\python\\mine.dll", "BINARY")] + [
            (name, f"{folder}\\{name}", "BINARY") for name in names]
        for name, *_ in entries:
            (self.app / name).write_text("collected", encoding="utf-8")
        self.contents.write_text(repr((entries,)), encoding="utf-8")

    @skipUnless(os.name == "nt", "Windows paths")
    def test_what_came_from_this_computers_windows_is_replaced_or_left_out(self) -> None:
        self.collected("MSVCP140.dll", "ucrtbase.dll", "api-ms-win-crt-heap-l1-1-0.dll")
        build.use_pinned_libraries(self.contents)
        self.assertEqual(
            {file.name.lower(): file.read_text(encoding="utf-8") for file in self.app.iterdir()},
            {"mine.dll": "collected"} | dict.fromkeys(build.CPP_RUNTIME, "pinned"))

    @skipUnless(os.name == "nt", "Windows paths")
    def test_anything_else_from_there_stops_the_build(self) -> None:
        self.collected("msvcp140_1.dll")
        with self.assertRaisesRegex(build.BuildError, "msvcp140_1.dll"):
            build.use_pinned_libraries(self.contents)

    @skipUnless(os.name == "nt", "Windows paths")
    def test_so_does_anything_from_another_program(self) -> None:
        # Java, for one, comes with parts of Windows of its own.
        self.collected("ucrtbase.dll", folder="C:\\Program Files\\Java\\bin")
        with self.assertRaisesRegex(build.BuildError, "Java"):
            build.use_pinned_libraries(self.contents)

    def test_other_programs_are_not_on_the_path_while_building(self) -> None:
        with patch.dict("os.environ", {"Path": "C:\\Java\\bin;C:\\Windows", "PYTHONPATH": "x"}), \
                patch.object(build, "run") as run, \
                patch.object(build, "version_resource", return_value=""), \
                self.assertRaises(FileNotFoundError):  # for nothing was built
            build.build_app(Path("python.exe"))
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["PATH"], "C:\\Windows\\System32;C:\\Windows"
                         if build.WINDOWS else "/usr/bin:/bin")
        self.assertNotIn("PYTHONPATH", environment)


class FfmpegTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.folder = self.base / "ffmpeg"
        self.folder.mkdir()
        (self.base / "app" / "_internal").mkdir(parents=True)
        for name in (build.FFMPEG, "LICENSES.txt", "ffmpeg-sources.tar", "other.dll"):
            (self.folder / name).write_text(name, encoding="utf-8")
        for name, value in (("BUILD", self.base), ("APP", self.base / "app")):
            patcher = patch.object(build, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def made_by(self, recipe: bytes) -> None:
        (self.folder / "recipe.sha256").write_text(
            hashlib.sha256(recipe).hexdigest() + "\n", encoding="ascii")

    def test_the_one_our_recipe_makes_is_shipped_with_its_licences(self) -> None:
        self.made_by(build.FFMPEG_RECIPE.read_bytes())
        self.assertEqual(build.add_ffmpeg(build.find_ffmpeg(), trial=False), "LICENSES.txt")
        shipped = [file.name for file in (self.base / "app/_internal/ffmpeg").iterdir()]
        self.assertEqual(shipped, [build.FFMPEG])

    @skipUnless(not build.WINDOWS, "Windows has no mark for programs that can run")
    def test_it_can_run_though_it_came_without_the_mark(self) -> None:
        """As from a GitHub artifact, which does not keep it."""
        (self.folder / build.FFMPEG).chmod(0o644)
        self.made_by(build.FFMPEG_RECIPE.read_bytes())
        build.add_ffmpeg(build.find_ffmpeg(), trial=False)
        self.assertTrue(os.access(self.base / "app/_internal/ffmpeg" / build.FFMPEG, os.X_OK))

    def test_one_from_an_earlier_recipe_or_from_elsewhere_stops_the_build(self) -> None:
        with self.assertRaisesRegex(build.BuildError, "README"):
            build.find_ffmpeg()
        self.made_by(b"an earlier recipe")
        with self.assertRaisesRegex(build.BuildError, "README"):
            build.find_ffmpeg()

    def test_the_recipe_is_the_same_file_on_windows_and_linux(self) -> None:
        self.assertNotIn(b"\r", build.FFMPEG_RECIPE.read_bytes())


@skipUnless(not build.WINDOWS, "the Linux package is built on Linux")
class LinuxPackageTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.app = self.base / "app"
        (self.app / "_internal").mkdir(parents=True)
        self.contents = self.base / "COLLECT-00.toc"
        self.docs = self.base / "doc"
        for name, value in (("BUILD", self.base / "build"), ("APP", self.app),
                            ("DIST", self.base / "dist"), ("PACKAGE_DOCS", self.docs)):
            patcher = patch.object(build, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def collected(self, *sources: str) -> None:
        """What PyInstaller leaves: the files, and its list of where they are from."""
        entries = [(Path(source).name, source, "BINARY") for source in sources]
        for name, *_ in entries:
            (self.app / "_internal" / name).write_text("collected", encoding="utf-8")
        self.contents.write_text(repr((entries,)), encoding="utf-8")

    def shipped(self) -> set[str]:
        return {file.name for file in (self.app / "_internal").iterdir()}

    def test_what_every_desktop_has_is_left_to_it(self) -> None:
        system = "/lib/x86_64-linux-gnu"
        self.collected(f"{system}/libX11.so.6", f"{system}/libfontconfig.so.1",
                       f"{system}/libstdc++.so.6", f"{system}/libz.so.1",
                       f"{system}/libtk8.6.so", f"{system}/libssl.so.3",
                       f"{build.BUILD}/venv/ctranslate2.libs/libz-1234abcd.so.1")
        build.leave_to_the_system(self.contents)
        self.assertEqual(self.shipped(),
                         {"libtk8.6.so", "libssl.so.3", "libz-1234abcd.so.1"})

    def owned_by(self, package: str | None, listed: str | None = None):
        """dpkg, knowing the package of every file, or of the one `listed` only."""
        def run(command, **options):
            if package is None or listed not in (None, command[-1]):
                return subprocess.CompletedProcess(command, 1, "", "not found")
            return subprocess.CompletedProcess(
                command, 0, f"{package}:amd64: {command[-1]}\n", "")
        return patch.object(build.subprocess, "run", side_effect=run)

    def test_a_package_is_found_whichever_way_its_system_lists_it(self) -> None:
        (self.docs / "libbz2-1.0").mkdir(parents=True)
        (self.docs / "libbz2-1.0" / "copyright").write_text("terms", encoding="utf-8")
        for collected, listed in (
                ("/lib/x86_64-linux-gnu/libbz2.so.1.0", "/lib/x86_64-linux-gnu/libbz2.so.1.0"),
                ("/lib/x86_64-linux-gnu/libbz2.so.1.0", "/usr/lib/x86_64-linux-gnu/libbz2.so.1.0"),
                ("/usr/lib/x86_64-linux-gnu/libbz2.so.1.0", "/lib/x86_64-linux-gnu/libbz2.so.1.0")):
            with self.subTest(collected=collected, listed=listed), \
                    self.owned_by("libbz2-1.0", listed):
                self.collected(collected)
                self.assertEqual(build.system_libraries(self.contents),
                                 [("libbz2.so.1.0", self.docs / "libbz2-1.0" / "copyright")])

    def test_each_library_from_the_system_comes_with_its_packages_licence(self) -> None:
        self.collected("/lib/x86_64-linux-gnu/libtk8.6.so",
                       "/opt/python/lib/libpython3.13.so.1.0",
                       f"{build.BUILD}/venv/ctranslate2.libs/libgomp-e985bcbb.so.1.0.0")
        (self.docs / "libtk8.6").mkdir(parents=True)
        (self.docs / "libtk8.6" / "copyright").write_text("Tk's terms", encoding="utf-8")
        with self.owned_by("libtk8.6"):
            self.assertEqual(build.system_libraries(self.contents),
                             [("libtk8.6.so", self.docs / "libtk8.6" / "copyright")])

    def test_one_that_no_package_brought_stops_the_build(self) -> None:
        self.collected("/usr/local/lib/libmine.so.1")
        with self.owned_by(None), self.assertRaisesRegex(build.BuildError, "libmine"):
            build.system_libraries(self.contents)

    def test_only_the_system_openmp_runtime_is_used(self) -> None:
        libs = self.app / "_internal" / "ctranslate2.libs"
        libs.mkdir()
        engine = libs / "libctranslate2-test.so.4"
        runtime = libs / "libgomp-test.so.1"
        engine.touch()
        runtime.touch()
        link = libs.parent / runtime.name
        link.symlink_to(runtime)
        with patch.object(build, "run") as run:
            build.use_system_openmp(libs)
        run.assert_called_once_with("patchelf", "--replace-needed", runtime.name,
                                    "libgomp.so.1", engine)
        self.assertFalse(runtime.exists())
        self.assertFalse(link.is_symlink())
        self.assertTrue(engine.exists())
        self.assertTrue(build.GPL_LIBRARIES.search(runtime.name))

    def test_gpl_libraries_are_never_shipped(self) -> None:
        self.assertIn("readline", build.LEFT_OUT)
        self.assertTrue(build.GPL_LIBRARIES.search("libreadline.so.8"))

    def test_the_package_holds_the_app_and_what_puts_it_in_the_menu(self) -> None:
        program = self.app / build.APP_NAME
        program.write_bytes(b"\x7fELF")
        program.chmod(0o755)
        package = build.build_linux_package()
        self.assertRegex(package.name, r"-linux-x86_64\.tar\.gz$")
        with tarfile.open(package) as archive:
            members = {member.name: member for member in archive.getmembers()}
        for name in (build.APP_NAME, "install.sh"):
            member = members[f"{build.APP_NAME}/{name}"]
            self.assertTrue(member.mode & 0o111, name)
            self.assertEqual((member.uid, member.uname), (0, ""))
        self.assertIn(f"{build.APP_NAME}/_internal", members)

    def test_the_menu_entry_comes_and_goes(self) -> None:
        folder = self.base / "my apps" / build.APP_NAME
        (folder / "_internal" / "slidelogue").mkdir(parents=True)
        (folder / "_internal" / "slidelogue" / "slidelogue.png").write_bytes(b"png")
        script = folder / "install.sh"
        script.write_bytes((build.LINUX_FILES / "install.sh").read_bytes())
        script.chmod(0o755)
        asked = folder / "asked"
        program = folder / build.APP_NAME
        program.write_text(
            f'#!/bin/sh\necho "$@" > "{asked}"\n'
            'if [ "$1" = --check ] && [ -f "$HOME/missing" ]; then exit 1; fi\n',
            encoding="utf-8")
        program.chmod(0o755)
        home = self.base / "home"
        entry = home / ".local/share/applications/slidelogue.desktop"

        def run(*arguments: str, answer: str = "") -> None:
            subprocess.run([str(script), *arguments], input=answer, text=True, check=True,
                           capture_output=True, env={"HOME": str(home), "PATH": "/usr/bin:/bin"})

        home.mkdir()
        missing = home / "missing"
        missing.touch()
        with self.assertRaises(subprocess.CalledProcessError):
            run()
        self.assertFalse(entry.exists())
        missing.unlink()
        run()
        self.assertEqual(asked.read_text(encoding="utf-8").strip(), "--check")
        asked.unlink()
        self.assertIn(f'Exec="{program}"\n', entry.read_text(encoding="utf-8"))
        self.assertTrue((home / ".local/share/icons/hicolor/256x256/apps/slidelogue.png").is_file())
        run("--remove", answer="n\n")
        self.assertFalse(entry.exists())
        self.assertFalse(asked.exists())
        run()
        missing.touch()  # removing the app never needs a working speech engine
        run("--remove", answer="y\n")
        self.assertTrue(asked.read_text(encoding="utf-8").startswith("--delete-data "))


class RustLicenceTests(TestCase):
    @staticmethod
    def source(**files: str) -> bytes:
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            for name, text in files.items():
                entry = tarfile.TarInfo("one-1.0/" + name)
                content = text.encode("utf-8")
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        return data.getvalue()

    def test_licence_files_are_found_wherever_they_are(self) -> None:
        data = self.source(**{"LICENSE-MIT": "a", "c/COPYING": "b", "src/license.rs": "c",
                              "README.md": "d"})
        self.assertEqual(rust_licences.licence_texts(data), {"LICENSE-MIT": "a", "c/COPYING": "b"})

    def test_code_taken_from_others_keeps_the_licence_at_its_top(self) -> None:
        # The same terms in several files are told once, with all who are named.
        data = self.source(**{
            "src/a.c": "/*-\n * a.c\n * Copyright (c) 2001  Ann\n *\n * Permission is hereby\n"
                       " * granted.\n */\nint a;\n",
            "src/b.rs": "// Copyright (c) 2002 Bob\n//\n// Permission is hereby granted.\nfn b() {}\n",
            "src/c.rs": "// Copyright (c) 2003 Cat\nfn c() {}\n",
            "tests/d.rs": "// Copyright (c) 2004 Dan\n// Permission is hereby granted.\n",
        })
        self.assertEqual(rust_licences.notices_in_source(data, known=""), {
            "src/a.c": "Copyright (c) 2001 Ann\nCopyright (c) 2002 Bob\n\n"
                       "Permission is hereby\ngranted."})
        self.assertEqual(rust_licences.notices_in_source(
            data, known="Copyright (c) 2001 Ann Copyright (c) 2002 Bob"), {})

    def test_a_text_that_several_share_is_told_once(self) -> None:
        told = rust_licences.document([("one 1.0", "MIT", {"LICENSE": "Free,\nfor all.\n"}),
                                       ("two 2.0", "MIT", {"COPYING": "Free, for all."})])
        self.assertEqual(told.count("for all."), 1)
        self.assertIn("one 1.0: LICENSE\ntwo 2.0: COPYING\n", told)
        self.assertIn("  two 2.0 (MIT)\n", told)

    def test_the_saved_ones_are_those_of_what_is_inside_tokenizers(self) -> None:
        saved = next((_ROOT / "installer" / "licences").glob("tokenizers-*.txt"))
        text = saved.read_text(encoding="utf-8")
        for part in ("onig_sys", "esaxx-rs", "regex-syntax", "Yuta Mori", "K.Kosako"):
            self.assertIn(part, text)
