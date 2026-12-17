import contextlib
import importlib.util
import io
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue.pipeline import BatchReport, ItemOutcome, ItemStatus, SignIn

_SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "run_queue.py"
_spec = importlib.util.spec_from_file_location("run_queue", _SCRIPT)
run_queue = importlib.util.module_from_spec(_spec)
sys.modules["run_queue"] = run_queue  # dataclasses look their module up while loading
_spec.loader.exec_module(run_queue)

FOUR_HOURS = 4 * 3600


def start_sleeper() -> subprocess.Popen:
    """A real, separate process that stays alive for the length of a test."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def finished_process_id() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def lock_text(pid: int, started: datetime | None = None, host: str | None = None) -> str:
    return (f"started {started or datetime.now():%Y-%m-%d %H:%M:%S}\n"
            f"pid {pid}\nhost {host or socket.gethostname()}\n")


def age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


class FakeRunLog:
    path = None

    def write(self, message: str) -> None:
        pass

    def close(self) -> None:
        pass


class FakeRunner:
    """Stands in for PipelineRunner: nothing is downloaded or transcribed."""

    def __init__(self, during_item=None) -> None:
        self.during_item = during_item or (lambda index: None)
        self.batches = 0

    def run_batch(self, items, template, on_log, on_stage, on_item, on_outcome=None):
        self.batches += 1
        outcomes = []
        for index, item in enumerate(items, start=1):
            on_item(index, len(items), item)
            self.during_item(index)
            outcomes.append(ItemOutcome(item, item.name, ItemStatus.DONE))
            if on_outcome:
                on_outcome(index, outcomes[-1])
        return BatchReport(outcomes)

    def cancel(self) -> None:
        pass


class QueueTestCase(TestCase):
    def setUp(self) -> None:
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.folder = Path(self._temp.name)
        self.lock = self.folder / run_queue.LOCK_NAME
        (self.folder / "queue.txt").write_text(
            "https://www.youtube.com/watch?v=aaaaaaaaaaa | Lesson 1\n"
            "https://www.youtube.com/watch?v=bbbbbbbbbbb | Lesson 2\n",
            encoding="utf-8",
        )

    def live_process_id(self) -> int:
        process = start_sleeper()
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process.pid

    def run_main(self, *extra: str, runner: FakeRunner | None = None,
                 sign_in=None) -> tuple[int, str]:
        runner = runner or FakeRunner()
        sign_in = sign_in or patch.object(run_queue, "saved_sign_in", return_value=SignIn())
        output = io.StringIO()
        with patch.object(run_queue, "missing_dependencies", return_value=[]), \
                patch.object(run_queue, "installed_models",
                             return_value=[SimpleNamespace(name="turbo")]), \
                patch.object(run_queue, "RunLog", FakeRunLog), \
                patch.object(run_queue, "PipelineRunner", return_value=runner), \
                sign_in, contextlib.redirect_stdout(output):
            code = run_queue.main([str(self.folder), *extra])
        return code, output.getvalue()


class SetupFailureTests(QueueTestCase):
    def test_a_queue_of_files_does_not_need_what_only_links_need(self) -> None:
        def missing(include_downloader=True, youtube=True):
            return ["Deno"] if include_downloader and youtube else []

        lecture = self.folder / "Lecture 1.mp4"
        lecture.write_bytes(b"media")
        for line, code in ((str(lecture), 0), ("https://vimeo.com/1 | x", 0),
                           ("https://vimeo.com/1 | x\nhttps://youtu.be/abc | y", 2)):
            (self.folder / "queue.txt").write_text(line, encoding="utf-8")
            with patch.object(run_queue, "saved_sign_in", return_value=SignIn()), \
                    patch.object(run_queue, "missing_dependencies", side_effect=missing), \
                    patch.object(run_queue, "installed_models",
                                 return_value=[SimpleNamespace(name="turbo")]), \
                    patch.object(run_queue, "RunLog", FakeRunLog), \
                    patch.object(run_queue, "PipelineRunner", return_value=FakeRunner()), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(run_queue.main([str(self.folder)]), code, output.getvalue())

    def test_an_unknown_content_choice_leaves_no_lock_behind(self) -> None:
        code, output = self.run_main("--content", "French")
        self.assertEqual(code, 2)
        self.assertIn("French", output)
        self.assertFalse(self.lock.exists())

    def test_a_failure_while_reading_the_sign_in_leaves_no_lock_behind(self) -> None:
        broken = patch.object(run_queue, "saved_sign_in", side_effect=RuntimeError("settings"))
        with self.assertRaises(RuntimeError):
            self.run_main(sign_in=broken)
        self.assertFalse(self.lock.exists())

    def test_a_failed_setup_does_not_block_the_next_run(self) -> None:
        self.run_main("--content", "French")
        runner = FakeRunner()
        code, output = self.run_main(runner=runner)
        self.assertEqual(code, 0, output)
        self.assertEqual(runner.batches, 1)


class TakeLockTests(QueueTestCase):
    def test_a_free_folder_is_locked_in_the_name_of_this_process(self) -> None:
        lock = run_queue.take_lock(self.folder)
        self.assertIsNotNone(lock)
        self.assertIn(f"pid {os.getpid()}\n", self.lock.read_text(encoding="utf-8"))

    def test_a_second_take_in_the_same_folder_is_refused(self) -> None:
        self.assertIsNotNone(run_queue.take_lock(self.folder))
        self.assertIsNone(run_queue.take_lock(self.folder))

    def test_a_lock_held_by_a_running_process_is_respected_however_old(self) -> None:
        # A batch of long lectures on CPU easily outlasts any fixed time limit.
        self.lock.write_text(lock_text(self.live_process_id()), encoding="utf-8")
        age(self.lock, FOUR_HOURS)
        self.assertIsNone(run_queue.take_lock(self.folder))

    def test_a_lock_left_by_a_process_that_is_gone_is_taken_over_at_once(self) -> None:
        self.lock.write_text(lock_text(finished_process_id()), encoding="utf-8")
        self.assertIsNotNone(run_queue.take_lock(self.folder))
        self.assertIn(f"pid {os.getpid()}\n", self.lock.read_text(encoding="utf-8"))

    @skipUnless(os.name == "nt", "process start times are read on Windows only")
    def test_a_process_id_reused_by_a_newer_process_does_not_hold_the_lock(self) -> None:
        # This test process started long after 2001, so it cannot be that lock's owner.
        self.lock.write_text(lock_text(os.getpid(), datetime(2001, 1, 1)), encoding="utf-8")
        self.assertIsNotNone(run_queue.take_lock(self.folder))

    def test_a_lock_without_an_owner_falls_back_to_its_age(self) -> None:
        # A lock that names no owner (made by hand, or cut short while written) holds only a time.
        self.lock.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S}\n", encoding="utf-8")
        self.assertIsNone(run_queue.take_lock(self.folder))
        age(self.lock, FOUR_HOURS)
        self.assertIsNotNone(run_queue.take_lock(self.folder))

    def test_a_lock_from_another_computer_falls_back_to_its_age(self) -> None:
        # Its process id means nothing here, so its time is all there is to go on.
        self.lock.write_text(lock_text(finished_process_id(), host="another-computer"),
                             encoding="utf-8")
        self.assertIsNone(run_queue.take_lock(self.folder))
        age(self.lock, FOUR_HOURS)
        self.assertIsNotNone(run_queue.take_lock(self.folder))

    def test_process_liveness(self) -> None:
        self.assertTrue(run_queue.process_running(os.getpid()))
        self.assertTrue(run_queue.process_running(self.live_process_id()))
        self.assertFalse(run_queue.process_running(finished_process_id()))
        self.assertFalse(run_queue.process_running(0))


class LockDuringRunTests(QueueTestCase):
    def test_a_second_runner_stops_while_the_first_is_still_working(self) -> None:
        self.lock.write_text(lock_text(self.live_process_id()), encoding="utf-8")
        age(self.lock, FOUR_HOURS)
        runner = FakeRunner()
        code, output = self.run_main(runner=runner)
        self.assertEqual(code, 3)
        self.assertIn("Another run is already working", output)
        self.assertEqual(runner.batches, 0)
        self.assertTrue(self.lock.exists())

    def test_the_lock_is_removed_when_the_run_ends(self) -> None:
        code, output = self.run_main()
        self.assertEqual(code, 0, output)
        self.assertFalse(self.lock.exists())

    def test_the_lock_time_is_renewed_for_every_video(self) -> None:
        renewed = []

        def during_item(index: int) -> None:
            renewed.append(time.time() - self.lock.stat().st_mtime < 60)
            age(self.lock, FOUR_HOURS)  # as if this video took four hours

        code, output = self.run_main("--batch", "10", runner=FakeRunner(during_item))
        self.assertEqual(code, 0, output)
        self.assertEqual(renewed, [True, True])

    def test_the_lock_time_is_renewed_while_one_long_video_runs(self) -> None:
        renewed = []

        def during_item(index: int) -> None:
            age(self.lock, FOUR_HOURS)
            time.sleep(1.5)
            renewed.append(time.time() - self.lock.stat().st_mtime < 60)

        with patch.object(run_queue, "LOCK_REFRESH_SECONDS", 0):
            code, output = self.run_main(runner=FakeRunner(during_item))
        self.assertEqual(code, 0, output)
        self.assertEqual(renewed, [True, True])

    def test_a_lock_another_run_has_taken_over_is_left_in_place(self) -> None:
        successor = lock_text(self.live_process_id())

        def during_item(index: int) -> None:
            self.lock.write_text(successor, encoding="utf-8")

        code, output = self.run_main(runner=FakeRunner(during_item))
        self.assertEqual(code, 0, output)
        self.assertEqual(self.lock.read_text(encoding="utf-8"), successor)


class DeviceTests(QueueTestCase):
    def device(self, *extra: str, chosen: str) -> str:
        """What the videos are transcribed on, with this chosen in the window."""
        runner, used = FakeRunner(), []
        run_batch = runner.run_batch

        def noting(items, template, *rest, **options):
            used.append(template.device)
            return run_batch(items, template, *rest, **options)

        runner.run_batch = noting
        with patch.object(run_queue, "load_settings", return_value={"device": chosen}):
            self.assertEqual(self.run_main(*extra, runner=runner)[0], 0)
        return used[0]

    def test_it_follows_the_window_unless_told_otherwise(self) -> None:
        self.assertEqual(self.device(chosen="cpu"), "cpu")
        self.assertEqual(self.device(chosen="auto"), "auto")
        self.assertEqual(self.device("--device", "auto", chosen="cpu"), "auto")
        self.assertEqual(self.device("--device", "cpu", chosen="auto"), "cpu")
