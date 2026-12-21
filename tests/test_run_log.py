import os
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from slidelogue import run_log
from slidelogue.run_log import ERRORS_FILE, RunLog, about, logs_directory, record_error


class AboutTests(unittest.TestCase):
    def on(self, system: str, **parts: object) -> str:
        with patch.object(run_log, "sys", SimpleNamespace(platform=system, **parts)), \
                patch.object(run_log, "packaged", return_value=True), \
                patch.object(run_log, "__version__", "1.2.3"):
            return about()

    def on_windows(self, build: int) -> str:
        return self.on("win32", getwindowsversion=lambda: (10, 0, build, 2, ""))

    def test_windows_11_is_told_from_10_by_its_build(self) -> None:
        self.assertEqual(self.on_windows(19045), "Slidelogue 1.2.3, Windows 10 (10.0.19045)")
        self.assertEqual(self.on_windows(22000), "Slidelogue 1.2.3, Windows 11 (10.0.22000)")

    def test_linux_is_named_as_it_names_itself(self) -> None:
        with patch.object(run_log.platform, "freedesktop_os_release",
                          return_value={"PRETTY_NAME": "Ubuntu 22.04.5 LTS"}):
            self.assertEqual(self.on("linux"), "Slidelogue 1.2.3, Ubuntu 22.04.5 LTS")

    def test_a_linux_without_a_name_is_still_logged(self) -> None:
        unreadable = UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid")
        for problem in (OSError(), KeyError("PRETTY_NAME"), unreadable):
            with self.subTest(problem), \
                    patch.object(run_log.platform, "freedesktop_os_release", side_effect=problem):
                self.assertEqual(self.on("linux"), "Slidelogue 1.2.3, linux")

    def test_the_source_says_that_it_is(self) -> None:
        self.assertIn(" from source, ", about())


class RunLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.directory = Path(self._temp.name) / "logs"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_writes_timestamped_lines_to_a_file_named_after_the_run(self) -> None:
        log = RunLog(self.directory, now=datetime(2026, 11, 24, 12, 52, 33))
        log.write("ERROR: [youtube] abc: Requested format is not available")
        log.close()

        self.assertEqual(log.path, self.directory / "2026-11-24_125233.log")
        text = log.path.read_text(encoding="utf-8")
        first, second = text.splitlines()
        self.assertRegex(first, r"^\d\d:\d\d:\d\d  " + re.escape(about()) + "$")
        self.assertRegex(second, r"^\d\d:\d\d:\d\d  ERROR: \[youtube\] abc: Requested")

    def test_lines_reach_disk_before_the_run_ends(self) -> None:
        # The point of the file is surviving a crash or a closed window.
        log = RunLog(self.directory)
        log.write("[1/20] Leçon 1 经济学")
        self.assertIn("Leçon 1 经济学", log.path.read_text(encoding="utf-8"))
        log.close()

    def test_download_progress_is_left_out(self) -> None:
        log = RunLog(self.directory)
        log.write("YT_PROGRESS: 12.5%|3.1MiB/s|ETA 00:40")
        log.write("Saved video: x.mp4")
        log.close()
        text = log.path.read_text(encoding="utf-8")
        self.assertNotIn("YT_PROGRESS", text)
        self.assertIn("Saved video: x.mp4", text)

    def test_keeps_only_the_newest_runs(self) -> None:
        self.directory.mkdir()
        for day in range(1, 61):
            (self.directory / f"2026-01-01_{day:06d}.log").write_text("", encoding="utf-8")
        RunLog(self.directory, now=datetime(2026, 11, 24)).close()

        kept = sorted(p.name for p in self.directory.glob("*.log"))
        self.assertEqual(len(kept), RunLog.KEEP)
        self.assertEqual(kept[-1], "2026-11-24_000000.log")
        self.assertNotIn("2026-01-01_000001.log", kept)

    def test_an_unwritable_location_is_silently_ignored(self) -> None:
        blocker = Path(self._temp.name) / "file"
        blocker.write_text("", encoding="utf-8")
        log = RunLog(blocker / "logs")  # a folder cannot be made under a file
        self.assertIsNone(log.path)
        log.write("nothing happens")
        log.close()

    def test_source_logs_and_pasted_cookies_live_outside_the_checkout(self) -> None:
        from slidelogue.settings import pasted_cookies_path

        with patch.dict("os.environ", {"LOCALAPPDATA": str(self.directory)}):
            base = self.directory / "Slidelogue"
            self.assertEqual(logs_directory(), base / "logs")
            self.assertEqual(pasted_cookies_path(), base / "youtube_cookies.txt")

    def test_links_headers_and_paths_are_removed_from_both_logs(self) -> None:
        message = (
            "Playlist: 2 videos behind https://example.org/private?token=secret#part\n"
            "Cookie: session=secret; second=secret\nAuthorization: Bearer secret\n"
            "Saved video: C:\\Users\\Private Name\\secret.mp4\n"
            '  File "/home/secret/reporter.py", line 1\n'
            "file:///home/secret/video\nShare: \\\\server\\secret\\test\n"
            "Folder: /home/secret/videos\nERROR: no audio")
        log = RunLog(self.directory)
        log.write(message)
        log.close()
        for path in (log.path, record_error(message, self.directory)):
            saved = path.read_text(encoding="utf-8")
            for value in ("secret", "example.org", "Private Name", "server"):
                self.assertNotIn(value, saved)
            self.assertIn("ERROR: no audio", saved)
            self.assertIn("Playlist: 2 videos behind [link]", saved)

    @unittest.skipIf(os.name == "nt", "Windows uses the user directory permissions")
    def test_new_logs_are_private_even_with_a_permissive_umask(self) -> None:
        self.addCleanup(os.umask, os.umask(0o022))
        log = RunLog(self.directory)
        log.close()
        for path in (log.path, record_error("example", self.directory)):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_pruning_leaves_errors_and_unrelated_files_alone(self) -> None:
        self.directory.mkdir()
        for name in (ERRORS_FILE, "other.log"):
            (self.directory / name).touch()
        with patch.object(RunLog, "KEEP", 1):
            RunLog(self.directory).close()
        self.assertEqual(len(list(self.directory.glob("*.log"))), 3)


class RecordErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.directory = Path(self._temp.name) / "logs"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_appends_each_error_with_its_time(self) -> None:
        first = record_error("Traceback: one\n", self.directory, datetime(2026, 12, 13, 9, 0, 1))
        record_error("Traceback: two", self.directory, datetime(2026, 12, 13, 9, 0, 2))
        self.assertEqual(first, self.directory / ERRORS_FILE)
        text = first.read_text(encoding="utf-8")
        self.assertIn(f"--- 2026-12-13 09:00:01  {about()}\nTraceback: one\n", text)
        self.assertLess(text.index("one"), text.index("two"))

    def test_a_full_file_starts_again(self) -> None:
        self.directory.mkdir(parents=True)
        (self.directory / ERRORS_FILE).write_text("x" * 1_000_001, encoding="utf-8")
        path = record_error("Traceback: new", self.directory)
        self.assertNotIn("xxx", path.read_text(encoding="utf-8"))

    def test_a_folder_that_cannot_be_made_gives_none(self) -> None:
        blocker = Path(self._temp.name) / "file"
        blocker.write_text("", encoding="utf-8")
        self.assertIsNone(record_error("Traceback", blocker / "logs"))


class ReportUnexpectedTests(unittest.TestCase):
    def test_keeps_the_traceback_and_names_the_file_in_the_message(self) -> None:
        from unittest.mock import patch

        from slidelogue import ui

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ERRORS_FILE

            def record(details: str) -> Path:
                path.write_text(details, encoding="utf-8")
                return path

            try:
                raise ValueError("bad value")
            except ValueError as error:
                caught = error
            with patch.object(ui, "record_error", side_effect=record), \
                    patch.object(ui.messagebox, "showerror") as shown:
                ui.report_unexpected(None, ValueError, caught, caught.__traceback__)

            self.assertIn("Traceback", path.read_text(encoding="utf-8"))
            message = shown.call_args.args[1]
            self.assertIn("ValueError: bad value", message)
            self.assertIn(str(path), message)

    def test_an_error_in_a_background_thread_is_kept_too(self) -> None:
        from unittest.mock import patch

        from slidelogue import ui

        kept = []
        with patch.object(ui, "record_error", side_effect=lambda details: kept.append(details)
                          or Path("errors.log")):
            try:
                raise KeyError("model")
            except KeyError as error:
                message = ui.unexpected(error)
        self.assertIn("KeyError", kept[0])
        self.assertIn("Traceback", kept[0])
        self.assertEqual(message, "Unexpected error: 'model' (details in errors.log)")


if __name__ == "__main__":
    unittest.main()
