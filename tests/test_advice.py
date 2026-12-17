"""The commands the app tells the user to type."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue.pipeline import SignIn, explain_yt_dlp_failure, pip_command, use_own_programs


class PipCommandTests(TestCase):
    def command(self, python: str) -> str:
        with patch.object(sys, "executable", python):
            return pip_command("x")

    @skipUnless(os.name == "nt", "PowerShell's quoting")
    def test_packages_go_to_the_python_the_app_runs_on(self) -> None:
        self.assertEqual(self.command(r"D:\app\.venv\Scripts\python.exe"),
                         r"D:\app\.venv\Scripts\python.exe -m pip install x")
        self.assertEqual(self.command(r"C:\My app\it's\python.exe"),
                         r"& 'C:\My app\it''s\python.exe' -m pip install x")

    @skipUnless(os.name == "nt", "only Windows has pythonw")
    def test_a_python_without_a_console_is_not_named(self) -> None:
        self.assertEqual(self.command(r"C:\pythonw\pythonw.exe"),
                         r"C:\pythonw\python.exe -m pip install x")

    @skipUnless(os.name != "nt", "a terminal's quoting")
    def test_elsewhere_it_is_quoted_for_a_terminal(self) -> None:
        self.assertEqual(self.command("/home/me/app/.venv/bin/python"),
                         "/home/me/app/.venv/bin/python -m pip install x")
        self.assertEqual(self.command("/home/me/my app/it's/python"),
                         "'/home/me/my app/it'\"'\"'s/python' -m pip install x")

    @skipUnless(os.name != "nt", "a terminal's quoting")
    def test_a_terminal_understands_it(self) -> None:
        with TemporaryDirectory() as directory:
            python = Path(directory) / "my app" / "it's" / "python"
            python.parent.mkdir(parents=True)
            python.symlink_to(sys.executable)
            command = self.command(str(python)).replace(
                "-m pip install x", "-c 'print(\"started\")'")
            done = subprocess.run(["sh", "-c", command], capture_output=True, text=True,
                                  check=False)
        self.assertEqual(done.stdout, "started\n", done.stderr)

    def test_the_advice_about_an_old_yt_dlp_names_it(self) -> None:
        for said in ("ERROR: The page needs to be reloaded.", "n challenge solving failed"):
            self.assertIn(pip_command('-U "yt-dlp[default]"'),
                          explain_yt_dlp_failure([said], SignIn()))

    @skipUnless(os.name == "nt", "PowerShell is what the advice is for")
    def test_powershell_understands_it(self) -> None:
        plain = pip_command("x").replace("install x", "--version")
        quoted = f"& '{sys.executable}' -m pip --version"
        for command in (plain, quoted):
            done = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                                  capture_output=True, text=True, check=False)
            self.assertTrue(done.stdout.startswith("pip "), done.stderr)


class OwnProgramsTests(TestCase):
    def path_after(self, prefix: str) -> str:
        with patch.object(sys, "prefix", prefix), patch.object(sys, "base_prefix", "base"), \
                patch.dict("os.environ", {"PATH": "before", "SLIDELOGUE_DATA": "data"}):
            use_own_programs()
            return os.environ["PATH"]

    @skipUnless(os.name == "nt", "elsewhere the folder is called bin")
    def test_a_venv_comes_first_without_being_activated(self) -> None:
        self.assertEqual(self.path_after("venv"),
                         os.pathsep.join((str(Path("venv") / "Scripts"), "before",
                                          str(Path("data") / "programs"))))

    def test_otherwise_only_what_the_app_downloaded_is_added_last(self) -> None:
        self.assertEqual(self.path_after("base"),
                         os.pathsep.join(("before", str(Path("data") / "programs"))))
