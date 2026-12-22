"""Putting a newer version in place of the app on Linux, with a script for the app."""

import io
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue import linux_update
from slidelogue.linux_update import UpdateError

_on_linux = skipUnless(sys.platform == "linux", "runs a script as the app")


class LinuxUpdateTests(TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(os.path.realpath(folder.name))
        self.app = self.base / "My apps" / "Slidelogue"
        self.write("Slidelogue", "old")
        self.write("_internal/old.so", "old")
        self.write("_internal/both.so", "old")
        self.write("models/small/model.bin", "the user's")
        self.write("my notes.txt", "the user's")
        self.before = self.files()

    def write(self, name: str, text: str) -> None:
        file = self.app / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def files(self) -> dict[str, str]:
        return {file.relative_to(self.app).as_posix(): file.read_text()
                for file in self.app.rglob("*") if file.is_file()}

    def package(self, program: str = "#!/bin/sh\nexit 0\n", **more: str) -> Path:
        package = self.base / "new.tar.gz"
        files = {"Slidelogue": program, "_internal/both.so": "new", "install.sh": "new", **more}
        with tarfile.open(package, "w:gz") as archive:
            for name, text in files.items():
                info = tarfile.TarInfo(f"Slidelogue/{name}")
                info.size, info.mode = len(text.encode()), 0o755
                archive.addfile(info, io.BytesIO(text.encode()))
        return package

    def refused(self, package: Path, why: str) -> None:
        with self.assertRaisesRegex(UpdateError, why):
            linux_update.prepare(package, self.app)
        self.assertEqual(self.files(), self.before)
        self.assertFalse((self.app / linux_update._WORK).exists())

    @_on_linux
    def test_only_the_apps_own_files_are_replaced(self) -> None:
        linux_update.prepare(self.package(), self.app)
        self.assertEqual((self.app / "Slidelogue").read_text(), "old")  # not before it is asked to
        linux_update.put_in_place(self.app)
        with patch.object(linux_update.os, "execve") as started:
            linux_update.start_again(self.app)
        self.assertEqual(self.files(), {
            "Slidelogue": "#!/bin/sh\nexit 0\n", "_internal/both.so": "new", "install.sh": "new",
            "models/small/model.bin": "the user's", "my notes.txt": "the user's"})
        self.assertTrue(os.access(self.app / "Slidelogue", os.X_OK))
        program, arguments, environment = started.call_args.args
        self.assertEqual(program, str(self.app / "Slidelogue"))
        self.assertEqual(arguments, [program])
        self.assertEqual(environment["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    @_on_linux
    def test_one_that_does_not_run_here_is_not_put_in_place(self) -> None:
        self.refused(self.package("#!/bin/sh\necho no libnew.so.2\nexit 1\n"), "no libnew.so.2")

    @_on_linux
    def test_it_is_tried_with_the_check_and_as_a_program_of_its_own(self) -> None:
        self.refused(self.package(
            '#!/bin/sh\necho "$1 $PYINSTALLER_RESET_ENVIRONMENT"\nexit 1\n'), "--check 1")

    @_on_linux
    def test_what_a_cut_off_update_left_is_cleared(self) -> None:
        self.write(f"{linux_update._WORK}/old/_internal/x.so", "left")
        linux_update.prepare(self.package(), self.app)
        self.assertFalse((self.app / linux_update._WORK / "old").exists())

    def test_a_damaged_package_changes_nothing(self) -> None:
        package = self.package()
        whole = package.read_bytes()
        for content in (whole[:len(whole) // 2], b"<html>Sign in to this Wi-Fi", b""):
            with self.subTest(content=content[:10]):
                package.write_bytes(content)
                self.refused(package, "Could not unpack")

    def test_a_package_with_something_else_in_it_changes_nothing(self) -> None:
        self.refused(self.package(**{"models/small/model.bin": "new"}), "should")
        with tarfile.open(self.base / "new.tar.gz", "w:gz") as archive:
            archive.addfile(tarfile.TarInfo("Other/file"))
        self.refused(self.base / "new.tar.gz", "should")

    def test_nothing_gets_out_of_the_folder(self) -> None:
        self.refused(self.package(**{"../../../../outside.txt": "new"}), "Could not unpack")
        self.assertFalse((self.base / "outside.txt").exists())

    def test_a_change_that_fails_halfway_is_taken_back(self) -> None:
        with patch.object(linux_update, "_check"):
            linux_update.prepare(self.package(), self.app)
        rename, calls = Path.rename, []

        def fail(source: Path, target: Path) -> Path:
            calls.append(source)
            if len(calls) == 4:
                raise PermissionError(13, "Permission denied")
            return rename(source, target)

        with patch.object(Path, "rename", fail), self.assertRaises(PermissionError):
            linux_update.put_in_place(self.app)
        self.assertGreater(len(calls), 4)
        self.assertEqual(self.files(), self.before)

    @_on_linux
    def test_another_window_of_the_same_app_is_seen(self) -> None:
        self.assertFalse(linux_update.open_elsewhere(self.app))
        program = self.app / "Slidelogue"
        program.write_bytes(Path("/bin/sleep").resolve().read_bytes())
        program.chmod(0o755)
        window = subprocess.Popen([program, "30"])
        self.addCleanup(window.wait)
        self.addCleanup(window.kill)
        until = time.monotonic() + 5
        while not linux_update.open_elsewhere(self.app) and time.monotonic() < until:
            time.sleep(0.05)
        self.assertTrue(linux_update.open_elsewhere(self.app))
