"""Finding and updating the programs the app runs, installed and from the source."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue import pipeline, programs, run_log, settings, transcriber
from slidelogue.downloads import DownloadError, move_location
from slidelogue.pipeline import (
    PipelineCancelled,
    PipelineError,
    PipelineRunner,
    SignIn,
    explain_yt_dlp_failure,
    js_runtime,
    missing_dependencies,
)


class ProgramsTestCase(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.data = self.base / "data"
        self.downloaded = self.program(self.data / "programs")
        environment = patch.dict(
            "os.environ", {"APPDATA": str(self.base / "settings"),
                           "SLIDELOGUE_DATA": str(self.data), "PATH": ""})
        environment.start()
        self.addCleanup(environment.stop)
        # As with a Python of the whole computer, also when the tests run in a .venv.
        python = patch.object(sys, "prefix", sys.base_prefix)
        python.start()
        self.addCleanup(python.stop)

    def program(self, folder: Path, name: str = "yt-dlp") -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (f"{name}.exe" if os.name == "nt" else name)
        path.write_bytes(b"MZ")
        path.chmod(0o755)  # for shutil.which, outside Windows
        return path

    def installed(self):
        """As inside the installed app."""
        return patch.multiple(sys, create=True, frozen=True, _MEIPASS=str(self.base / "app"))


class FindingTests(ProgramsTestCase):
    def test_the_installed_app_prefers_what_it_brought(self) -> None:
        mine = self.program(self.base / "mine")
        self.program(self.base / "mine", "ffmpeg")
        bundled = self.program(self.base / "app" / "ffmpeg", "ffmpeg")
        os.environ["PATH"] = str(mine.parent)
        with self.installed():
            programs.use_own_programs()
            programs.use_own_programs()  # the transcriber does it again
        self.assertEqual(Path(shutil.which("yt-dlp")), self.downloaded)
        self.assertEqual(Path(shutil.which("ffmpeg")), bundled)
        self.assertEqual(programs.own_yt_dlp(), self.downloaded)

    def test_from_the_source_the_users_own_come_first(self) -> None:
        mine = self.program(self.base / "mine")
        os.environ["PATH"] = str(mine.parent)
        programs.use_own_programs()
        self.assertEqual(Path(shutil.which("yt-dlp")), mine)
        self.assertIsNone(programs.own_yt_dlp())

        mine.unlink()
        self.assertEqual(programs.own_yt_dlp(), self.downloaded)

    def test_moved_programs_are_found_in_the_new_place(self) -> None:
        programs.use_own_programs()
        moved = self.program(self.base / "moved" / "programs")
        with patch.dict("os.environ", {"SLIDELOGUE_DATA": str(self.base / "moved")}):
            programs.use_own_programs()
            self.assertEqual(programs.own_yt_dlp(), moved)
            self.assertNotIn(str(self.downloaded.parent), os.environ["PATH"])

    def test_links_need_a_javascript_runtime_too_and_files_do_not(self) -> None:
        programs.use_own_programs()
        self.assertIn("Deno", missing_dependencies())
        self.assertNotIn("Deno", missing_dependencies(include_downloader=False))
        self.assertNotIn("Deno", missing_dependencies(youtube=False))
        self.program(self.data / "programs", "deno")
        self.assertNotIn("Deno", missing_dependencies())

    def test_programs_moved_by_another_window_are_not_missing(self) -> None:
        self.program(self.data / "programs", "deno")
        self.assertFalse({"yt-dlp", "Deno"} & set(missing_dependencies()))
        (self.base / "moved").mkdir()
        (self.data / "programs").rename(self.base / "moved" / "programs")
        with patch.dict("os.environ", {"SLIDELOGUE_DATA": str(self.base / "moved")}):
            self.assertFalse({"yt-dlp", "Deno"} & set(missing_dependencies()))

    @skipUnless(os.name == "nt", "the stand-in is a batch file")
    def test_a_node_too_old_for_yt_dlp_does_not_stand_in_for_deno(self) -> None:
        node = self.base / "node" / "node.bat"
        node.parent.mkdir()
        os.environ["PATH"] = str(node.parent)
        for says, runtime in (("v18.20.4", None), ("v22.0.0", "node"), ("v24.13.0", "node"),
                              ("nothing", "node")):
            node.write_text(f"@echo {says}", encoding="utf-8")
            pipeline._ask_version.cache_clear()
            self.assertEqual(js_runtime(), runtime, says)
        node.write_text("@echo v18.20.4", encoding="utf-8")
        pipeline._ask_version.cache_clear()
        self.assertIn("Deno", missing_dependencies())
        self.program(self.data / "programs", "deno")
        self.assertEqual(js_runtime(), "deno")


class LibraryPathTests(TestCase):
    def after(self, environment: dict[str, str], *, platform: str = "linux",
              frozen: bool = True) -> dict[str, str | None]:
        with patch.dict("os.environ", environment), \
                patch.multiple(sys, create=True, frozen=frozen, platform=platform):
            for name in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG"):
                if name not in environment:
                    os.environ.pop(name, None)
            programs.give_back_library_path()
            return {name: os.environ.get(name)
                    for name in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG")}

    def test_programs_the_app_starts_get_the_users_libraries_back(self) -> None:
        self.assertEqual(
            self.after({"LD_LIBRARY_PATH": "/app/_internal:/mine",
                        "LD_LIBRARY_PATH_ORIG": "/mine"}),
            {"LD_LIBRARY_PATH": "/mine", "LD_LIBRARY_PATH_ORIG": None})
        self.assertEqual(self.after({"LD_LIBRARY_PATH": "/app/_internal"}),
                         {"LD_LIBRARY_PATH": None, "LD_LIBRARY_PATH_ORIG": None})

    def test_from_the_source_or_on_windows_nothing_changes(self) -> None:
        set_by_user = {"LD_LIBRARY_PATH": "/mine", "LD_LIBRARY_PATH_ORIG": "/other"}
        self.assertEqual(self.after(set_by_user, frozen=False), set_by_user)
        self.assertEqual(self.after(set_by_user, platform="win32"), set_by_user)


class CertificateTests(TestCase):
    def after(self, environment: dict[str, str], *, platform: str = "linux",
              frozen: bool = True, files: tuple[str, ...] = ()) -> str | None:
        with patch.dict("os.environ", environment), \
                patch.multiple(sys, create=True, frozen=frozen, platform=platform), \
                patch.object(programs.os.path, "isfile", lambda path: path in files):
            for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
                if name not in environment:
                    os.environ.pop(name, None)
            programs.use_system_certificates()
            return os.environ.get("SSL_CERT_FILE")

    def test_the_installed_app_trusts_what_the_system_trusts(self) -> None:
        fedora = "/etc/pki/tls/certs/ca-bundle.crt"
        self.assertEqual(self.after({}, files=(fedora,)), fedora)
        self.assertIsNone(self.after({}))  # none found: OpenSSL looks where it will

    def test_the_users_own_choice_or_the_source_is_left_alone(self) -> None:
        fedora = ("/etc/pki/tls/certs/ca-bundle.crt",)
        self.assertEqual(self.after({"SSL_CERT_FILE": "/mine.pem"}, files=fedora),
                         "/mine.pem")
        self.assertIsNone(self.after({"SSL_CERT_DIR": "/mine"}, files=fedora))
        self.assertIsNone(self.after({}, frozen=False, files=fedora))
        self.assertIsNone(self.after({}, platform="win32", files=fedora))


class UpdateTests(ProgramsTestCase):
    def setUp(self) -> None:
        super().setUp()
        programs.use_own_programs()

    def run_yt_dlp(self, update_error: Exception | None = None,
                   runner: PipelineRunner | None = None) -> list[list[str]]:
        commands: list[list[str]] = []
        self.log: list[str] = []

        def run(command, on_log):
            commands.append(list(command))
            if command[-1] == "-U" and update_error:
                raise update_error

        with patch.object(PipelineRunner, "_run_command", side_effect=run):
            (runner or PipelineRunner())._run_yt_dlp(["yt-dlp", "link"], self.log.append, SignIn())
        return commands

    def test_it_is_updated_before_use_once_a_day(self) -> None:
        update = ["yt-dlp", "--ignore-config", "--no-plugin-dirs", "--encoding", "utf-8", "-U"]
        download = ["yt-dlp", "link"]
        self.assertEqual(self.run_yt_dlp(), [update, download])
        self.assertEqual(self.run_yt_dlp(), [download])

        yesterday = time.time() - 25 * 60 * 60
        os.utime(self.data / "programs" / "yt-dlp-updated", (yesterday, yesterday))
        self.assertEqual(self.run_yt_dlp(), [update, download])

    def test_failing_to_update_does_not_stop_the_download(self) -> None:
        commands = self.run_yt_dlp(PipelineError("no connection"))
        self.assertEqual(commands[-1], ["yt-dlp", "link"])
        self.assertIn("no connection", self.log[-1])
        self.assertTrue(programs.yt_dlp_update_due())  # and the next run tries again

    def test_a_failed_update_is_not_tried_again_before_every_video(self) -> None:
        runner = PipelineRunner()
        self.assertEqual(len(self.run_yt_dlp(PipelineError("blocked"), runner)), 2)
        self.assertEqual(self.run_yt_dlp(PipelineError("blocked"), runner), [["yt-dlp", "link"]])

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_the_programs_cannot_be_moved_away_while_they_run(self) -> None:
        deno = self.program(self.data / "programs", "deno")
        seen = []

        def run(command, on_log):
            if command[-1] == "-U":  # it replaces itself
                self.downloaded.rename(self.downloaded)
                return
            with self.assertRaises(PermissionError):
                deno.unlink()
            with self.assertRaisesRegex(DownloadError, "in use"):
                move_location(self.base / "moved", lambda *_: None, lambda: False)
            seen.append(command)

        with patch.object(PipelineRunner, "_run_command", side_effect=run):
            PipelineRunner()._run_yt_dlp(["yt-dlp", "link"], lambda line: None, SignIn())
        self.assertEqual(len(seen), 1)
        deno.unlink()  # let go of again

    def test_cancelling_the_update_cancels_the_run(self) -> None:
        with self.assertRaises(PipelineCancelled):
            self.run_yt_dlp(PipelineCancelled("stopped"))

    def test_one_the_user_installed_is_left_alone(self) -> None:
        mine = self.program(self.base / "mine")
        os.environ["PATH"] = str(mine.parent)
        self.assertEqual(self.run_yt_dlp(), [["yt-dlp", "link"]])

    def test_without_deno_waiting_is_not_the_advice(self) -> None:
        said = explain_yt_dlp_failure(["n challenge solving failed"], SignIn())
        self.assertIn("Support for links", said)
        self.assertNotIn("later", said)

    def test_nobody_is_told_to_use_pip_on_a_copy_that_updates_itself(self) -> None:
        self.program(self.data / "programs", "deno")
        for said in ("n challenge solving failed", "The page needs to be reloaded"):
            self.assertNotIn("pip", explain_yt_dlp_failure([said], SignIn()))
            self.assertIn("updates yt-dlp by itself", explain_yt_dlp_failure([said], SignIn()))


class OwnFilesTests(ProgramsTestCase):
    def test_the_installed_app_keeps_cookies_and_logs_out_of_its_program_folder(self) -> None:
        # The user chose that folder, and it can be on a disk that others use.
        with self.installed(), patch.dict("os.environ", {"LOCALAPPDATA": str(self.base)}):
            # Nor where the downloads were put: cookies are a login.
            self.assertEqual(settings.pasted_cookies_path(),
                             self.base / "Slidelogue" / "youtube_cookies.txt")
            self.assertEqual(run_log.logs_directory(), self.base / "Slidelogue" / "logs")


class FinishTests(TestCase):
    def finish(self, task: str, **options) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-c", "import sys; from slidelogue.programs import finish_with\n"
             f"def task():\n    {task}\nfinish_with(task)"],
            cwd=Path(programs.__file__).parents[1], text=True, timeout=30, **options)

    def test_the_exit_code_and_what_was_said_arrive(self) -> None:
        done = self.finish("print('said', end=''); return 3", capture_output=True)
        self.assertEqual((done.returncode, done.stdout), (3, "said"))
        self.assertEqual(self.finish("sys.exit(2)").returncode, 2)

    def test_an_error_is_told_and_nothing_waits(self) -> None:
        done = self.finish("raise RuntimeError('broke')", capture_output=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("broke", done.stderr)

    def test_with_nobody_left_to_tell_it_still_ends(self) -> None:
        self.assertEqual(self.finish(
            "sys.stdout = sys.stderr = None; raise OSError('the pipe is gone')").returncode, 1)


class EngineWithoutPyAvTests(TestCase):
    def test_a_missing_pyav_is_stood_in_for(self) -> None:
        # The installed app leaves PyAV out, and faster-whisper imports it.
        engine = ModuleType("faster_whisper")
        engine.WhisperModel = object
        with patch.dict(sys.modules, {"faster_whisper": engine}), \
                patch.object(transcriber.importlib.util, "find_spec", return_value=None):
            sys.modules.pop("av", None)
            self.assertIs(transcriber.import_engine(), object)
            self.assertIn("av", sys.modules)
