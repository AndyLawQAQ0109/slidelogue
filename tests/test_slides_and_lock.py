"""The slide images and the queue lock."""

import contextlib
import importlib.util
import io
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from slidelogue import ui
from slidelogue.course_site import site_path, write_site
from slidelogue.keyframes import FRAMES_DIRNAME
from slidelogue.notes import write_notes
from slidelogue.pipeline import (
    SLIDES_DIRNAME,
    BatchItem,
    ItemStatus,
    PipelineCancelled,
    PipelineOptions,
    PipelineResult,
    PipelineRunner,
    SignIn,
    slides_missing,
)
from slidelogue.run_lock import LOCK_NAME, take_lock
from slidelogue.ui import SlidelogueApp


def _load_tool(name: str):
    path = Path(__file__).resolve().parents[1] / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


run_queue = _load_tool("run_queue")
extract_tool = _load_tool("extract_keyframes")


class _Folder(TestCase):
    def setUp(self) -> None:
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        # Resolved, as the app resolves folders: a temporary folder can come as a
        # short name such as C:\Users\RUNNER~1, when the user name is long.
        self.base = Path(self._temp.name).resolve()
        self.template = PipelineOptions(url="", filename="", save_directory=self.base,
                                        save_slides=True)

    def _lesson(self, name: str, video: bool = True) -> Path:
        folder = self.base / name
        folder.mkdir()
        (folder / f"{name}.txt").write_text("original", encoding="utf-8")
        if video:
            (folder / f"{name}.mp4").write_bytes(b"not really a video")
        return folder

    def _run(self, runner: PipelineRunner, items, stages=None):
        return runner.run_batch(
            items, self.template,
            on_log=lambda line: None,
            on_stage=lambda stage, percent: (stages if stages is not None else []).append(
                (stage, percent)),
            on_item=lambda index, total, item: None,
        )


class SlideFillInTests(_Folder):
    def test_a_folder_without_a_link_found_by_its_title_also_gets_slide_images(self) -> None:
        self._lesson("Lesson A")  # transcript and video, but no .url
        runner = PipelineRunner()
        with patch.object(PipelineRunner, "_resolve_name", return_value="Lesson A"), \
                patch.object(PipelineRunner, "_save_slides") as save:
            report = self._run(runner, [BatchItem("https://youtu.be/a")])

        self.assertEqual(report.outcomes[0].status, ItemStatus.SKIPPED)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], self.base / "Lesson A" / "Lesson A.mp4")

    def test_the_window_is_told_the_slide_step_is_over(self) -> None:
        self._lesson("L01")
        stages: list = []
        with patch.object(PipelineRunner, "_save_slides"):
            self._run(PipelineRunner(), [BatchItem("https://youtu.be/a", "L01")], stages)
        self.assertEqual(stages[-1], ("Skipped", 100))

    def test_a_cancel_while_filling_in_keeps_the_skip_and_stops_the_queue(self) -> None:
        self._lesson("L01")
        self._lesson("L02")
        runner = PipelineRunner()

        def cancel(*args, **kwargs):
            runner.cancel()
            raise PipelineCancelled("Stopped while saving slide images.")

        with patch.object(PipelineRunner, "_save_slides", side_effect=cancel):
            report = self._run(runner, [BatchItem("https://youtu.be/a", "L01"),
                                        BatchItem("https://youtu.be/b", "L02")])

        self.assertEqual([o.status for o in report.outcomes], [ItemStatus.SKIPPED])
        self.assertTrue(report.cancelled)

    def test_a_cancel_during_slide_images_keeps_the_finished_transcript(self) -> None:
        runner = PipelineRunner()
        options = PipelineOptions(url="https://youtu.be/a", filename="L01",
                                  save_directory=self.base, save_slides=True)
        video = self.base / "L01" / "L01.mp4"

        def download(*args):
            video.parent.mkdir(parents=True, exist_ok=True)
            video.write_bytes(b"video")
            return video

        def whisper(command, on_log):
            # Whisper writes into the --output_dir it is given, named after its input.
            out = Path(command[command.index("--output_dir") + 1])
            (out / "L01.txt").write_text("transcript", encoding="utf-8")

        def cancel(*args, **kwargs):
            runner.cancel()
            raise PipelineCancelled("Stopped while saving slide images.")

        with patch.object(PipelineRunner, "_download", side_effect=download), \
                patch.object(PipelineRunner, "_run_command", side_effect=whisper), \
                patch.object(PipelineRunner, "_save_slides", side_effect=cancel):
            result = runner._run_one(options, lambda line: None, lambda stage, percent: None)

        self.assertIsInstance(result, PipelineResult)
        self.assertEqual(result.transcript_path.read_text(encoding="utf-8"), "transcript")


class SharedLockTests(_Folder):
    def test_the_lock_file_keeps_its_name(self) -> None:
        # Written out, not LOCK_NAME: other runs find a running one by exactly this name.
        theirs = self.base / ".slidelogue.lock"
        theirs.write_text("", encoding="utf-8")
        self.assertIsNone(take_lock(self.base))
        theirs.unlink()
        take_lock(self.base)
        self.assertTrue(theirs.exists())


class WithoutNumpyTests(_Folder):
    def test_checking_and_skipping_slides_work_without_the_keyframes_module(self) -> None:
        folder = self._lesson("L01")
        log: list[str] = []
        with patch.dict(sys.modules, {"slidelogue.keyframes": None}):
            self.assertTrue(slides_missing(folder))
            PipelineRunner()._save_slides(folder / "L01.mp4", log.append,
                                          lambda stage, percent: None)
        self.assertTrue(any("pip install -r requirements.txt" in line for line in log))

    def test_the_folder_name_matches_the_keyframes_module(self) -> None:
        self.assertEqual(SLIDES_DIRNAME, FRAMES_DIRNAME)


class InterruptedThread:
    """Runs the batch at once, then delivers a Ctrl+C on the first join."""

    def __init__(self, target, daemon=None) -> None:
        self.target = target
        self.alive = True
        self.joins = 0

    def start(self) -> None:
        self.target()

    def is_alive(self) -> bool:
        return self.alive

    def join(self, timeout=None) -> None:
        self.joins += 1
        if self.joins == 1:
            raise KeyboardInterrupt
        self.alive = False


class RunQueueTests(_Folder):
    def setUp(self) -> None:
        super().setUp()
        (self.base / "queue.txt").write_text(
            "https://www.youtube.com/watch?v=aaaaaaaaaaa | Lesson 1\n"
            "https://www.youtube.com/watch?v=bbbbbbbbbbb | Lesson 2\n",
            encoding="utf-8",
        )

    def _main(self, *extra: str, thread=InterruptedThread) -> tuple[int, str]:
        class Runner:
            def run_batch(self, items, template, on_log, on_stage, on_item, on_outcome):
                from slidelogue.pipeline import BatchReport, ItemOutcome
                outcomes = []
                for index, item in enumerate(items, start=1):
                    on_item(index, len(items), item)
                    outcomes.append(ItemOutcome(item, item.name, ItemStatus.DONE))
                    on_outcome(index, outcomes[-1])
                return BatchReport(outcomes)

            def cancel(self) -> None:
                pass

        log = SimpleNamespace(path=None, write=lambda message: None, close=lambda: None)
        output = io.StringIO()
        with patch.object(run_queue, "missing_dependencies", return_value=[]), \
                patch.object(run_queue, "installed_models",
                             return_value=[SimpleNamespace(name="turbo")]), \
                patch.object(run_queue, "RunLog", return_value=log), \
                patch.object(run_queue, "PipelineRunner", return_value=Runner()), \
                patch.object(run_queue, "saved_sign_in", return_value=SignIn()), \
                patch.object(run_queue.threading, "Thread", thread), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = run_queue.main([str(self.base), *extra])
        return code, output.getvalue()

    def test_a_batch_size_below_one_is_refused_before_the_lock(self) -> None:
        with self.assertRaises(SystemExit):
            self._main("--batch", "0")
        self.assertFalse((self.base / LOCK_NAME).exists())

    def test_ctrl_c_still_counts_the_videos_finished_before_it(self) -> None:
        code, output = self._main()
        self.assertIn("Total: 2 transcribed", output)
        self.assertIn("(stopped early)", output)
        self.assertEqual(code, 1)
        self.assertFalse((self.base / LOCK_NAME).exists())


class ExtractToolTests(_Folder):
    def test_a_single_lesson_folder_is_its_own_target(self) -> None:
        self._lesson("052-1 Lesson")
        videos, without = extract_tool.videos_under(self.base / "052-1 Lesson", redo=False)
        self.assertEqual(videos, [self.base / "052-1 Lesson" / "052-1 Lesson.mp4"])
        self.assertEqual(without, [])

    def test_folders_without_a_video_are_reported(self) -> None:
        self._lesson("L01")
        self._lesson("L02", video=False)
        videos, without = extract_tool.videos_under(self.base, redo=False)
        self.assertEqual([v.parent.name for v in videos], ["L01"])
        self.assertEqual(without, ["L02"])

    def test_it_will_not_start_while_a_run_holds_the_folder(self) -> None:
        self._lesson("L01")
        held = take_lock(self.base)
        self.addCleanup(held.release)
        with patch.object(extract_tool, "extract_keyframes") as extract, \
                contextlib.redirect_stdout(io.StringIO()):
            code = extract_tool.main([str(self.base)])
        self.assertEqual(code, 3)
        extract.assert_not_called()


class WindowLockTests(_Folder):
    def _app(self) -> MagicMock:
        app = MagicMock()
        app._working = False
        app._lock = None
        app.skip_existing_var.get.return_value = True
        app._validated_batch.return_value = (
            [BatchItem("https://youtu.be/a", "L01")], self.template)
        return app

    def test_the_window_will_not_start_in_a_folder_another_run_holds(self) -> None:
        held = take_lock(self.base)
        self.addCleanup(held.release)
        app = self._app()
        with patch.object(ui, "missing_dependencies", return_value=[]), \
                patch.object(ui, "messagebox") as box, \
                patch.object(ui.threading, "Thread") as thread:
            SlidelogueApp._start(app)
        thread.assert_not_called()
        self.assertEqual(box.showerror.call_args.args[0], "Folder in use")

    def test_the_window_holds_the_lock_for_its_run_and_lets_go_after(self) -> None:
        app = self._app()
        with patch.object(ui, "missing_dependencies", return_value=[]), \
                patch.object(ui, "RunLog"), patch.object(ui.threading, "Thread"):
            SlidelogueApp._start(app)
        self.assertTrue((self.base / LOCK_NAME).exists())
        self.assertIsNone(take_lock(self.base))  # a second run is turned away

        SlidelogueApp._release_lock(app)
        self.assertFalse((self.base / LOCK_NAME).exists())

    def test_slide_images_are_remembered_for_their_folder_only(self) -> None:
        same = SlidelogueApp._same_folder
        self.assertTrue(same(r"D:\Videos\French", r"D:\Videos\French "))
        self.assertFalse(same(r"D:\Videos\French", r"D:\Videos\Chemistry"))
        self.assertFalse(same("", r"D:\Videos"))


class CourseFolderTests(_Folder):
    def test_a_course_folder_with_a_loose_video_is_still_a_course(self) -> None:
        self._lesson("L01")
        self._lesson("L02")
        (self.base / "intro.mp4").write_bytes(b"loose")
        (self.base / ".git").mkdir()
        (self.base / "Term 1").mkdir()  # a group folder, not a video's

        videos, without = extract_tool.videos_under(self.base, redo=False)

        self.assertEqual([v.parent.name for v in videos], ["L01", "L02"])
        self.assertEqual(without, [])

    def test_the_lock_goes_on_the_course_folder_even_with_a_loose_video(self) -> None:
        self._lesson("L01")
        (self.base / "intro.mp4").write_bytes(b"loose")
        with patch.object(extract_tool, "take_lock") as take, \
                patch.object(extract_tool, "extract_keyframes", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            extract_tool.main([str(self.base)])
        self.assertEqual(take.call_args.args[0], self.base)

    def test_a_lesson_whose_video_was_deleted_is_reported(self) -> None:
        self._lesson("052-1 X", video=False)
        videos, without = extract_tool.videos_under(self.base / "052-1 X", redo=False)
        self.assertEqual((videos, without), ([], ["052-1 X"]))

    def test_the_tool_renews_its_lock_for_every_video(self) -> None:
        lock = MagicMock()
        with patch.object(extract_tool, "extract_keyframes", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()):
            extract_tool._extract([self.base / "a.mp4", self.base / "b.mp4"], lock)
        self.assertEqual(lock.refresh.call_count, 2)

    def redo(self, notes: str | None) -> tuple[Path, str]:
        """Redo L01's images, which get other names, and return its folder and
        what was printed. `notes` replaces its notes first."""
        folder = self._lesson("L01")
        (folder / "L01.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nHello.\n",
                                        encoding="utf-8")

        def extract(video, settings=None, name="02 00m00s-00m09s.jpg"):
            (folder / "frames").mkdir(exist_ok=True)
            (folder / "frames" / "frames.json").write_text(json.dumps(
                {"presenter": True, "frames": [{"file": name, "start": 0, "end": 9}]}),
                encoding="utf-8")
            return [folder / "frames" / name]

        extract(None, name="01 00m00s-00m08s.jpg")
        write_notes(folder, "L01")
        if notes is not None:
            (folder / "L01.notes.md").write_text(notes, encoding="utf-8")
        for path in (folder / "frames" / "frames.json", folder / "L01.notes.md"):
            os.utime(path, (path.stat().st_atime, path.stat().st_mtime - 60))
        write_site(self.base)
        printed = io.StringIO()
        with patch.object(extract_tool, "extract_keyframes", side_effect=extract), \
                contextlib.redirect_stdout(printed):
            self.assertEqual(extract_tool.main([str(self.base), "--redo", "--presenter"]), 0)
        return folder, printed.getvalue()

    def test_redoing_images_updates_what_shows_them(self) -> None:
        folder, _ = self.redo(None)
        self.assertIn("02%2000m00s-00m09s.jpg", (folder / "L01.notes.md").read_text(encoding="utf-8"))
        self.assertIn("02%2000m00s-00m09s.jpg", site_path(self.base).read_text(encoding="utf-8"))
        self.assertEqual((folder / "L01.txt").read_text(encoding="utf-8"), "original")

    def test_a_lecture_with_edited_notes_is_not_redone(self) -> None:
        folder, printed = self.redo("my edits")
        self.assertEqual((folder / "L01.notes.md").read_text(encoding="utf-8"), "my edits")
        self.assertIn("00m08s", (folder / "frames" / "frames.json").read_text(encoding="utf-8"))
        self.assertIn("Rename it first", printed)

    def test_the_course_page_is_updated_after_a_stop(self) -> None:
        self.redo(None)
        site_path(self.base).write_text("out of date", encoding="utf-8")
        with patch.object(extract_tool, "extract_keyframes", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            extract_tool.main([str(self.base), "--redo"])
        self.assertIn("Hello.", site_path(self.base).read_text(encoding="utf-8"))

    def test_another_video_does_not_replace_the_images_of_the_lecture(self) -> None:
        folder = self._lesson("L01")
        (folder / "frames").mkdir()
        (folder / "frames" / "frames.json").write_text('{"video": "L01.mp4"}', encoding="utf-8")
        (folder / "b.mp4").write_bytes(b"")
        self.assertEqual(extract_tool.videos_under(folder / "L01.mp4", redo=False)[0], [])
        for options in ([], ["--redo"]):
            printed = io.StringIO()
            with patch.object(extract_tool, "extract_keyframes") as extract, \
                    contextlib.redirect_stdout(printed):
                extract_tool.main([str(folder / "b.mp4"), "--no-presenter", *options])
            extract.assert_not_called()
            self.assertIn("the slide images there are of L01.mp4", printed.getvalue())

    def test_images_made_the_other_way_are_kept_and_pointed_out(self) -> None:
        folder, _ = self.redo(None)
        printed = io.StringIO()
        with patch.object(extract_tool, "extract_keyframes") as extract, \
                contextlib.redirect_stdout(printed):
            extract_tool.main([str(self.base), "--no-presenter"])
            extract_tool.main([str(folder / "L01.mp4"), "--no-presenter"])
        extract.assert_not_called()
        self.assertEqual(printed.getvalue().count("keep slide images made with --presenter"), 2)

    def test_a_cancel_after_the_last_video_ended_is_not_a_stop(self) -> None:
        self._lesson("L01")
        runner = PipelineRunner()
        report = runner.run_batch(
            [BatchItem("https://youtu.be/a", "L01")],
            PipelineOptions(url="", filename="", save_directory=self.base),
            on_log=lambda line: None,
            on_stage=lambda stage, percent: None,
            on_item=lambda index, total, item: None,
            on_outcome=lambda index, outcome: runner.cancel(),
        )
        self.assertEqual(report.outcomes[0].status, ItemStatus.SKIPPED)
        self.assertFalse(report.cancelled)

    def test_missing_numpy_is_reported_once_per_queue(self) -> None:
        for name in ("L01", "L02", "L03"):
            self._lesson(name)
        log: list[str] = []
        with patch.dict(sys.modules, {"slidelogue.keyframes": None}):
            PipelineRunner().run_batch(
                [BatchItem(f"https://youtu.be/{n}", n) for n in ("L01", "L02", "L03")],
                self.template,
                on_log=log.append,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        self.assertEqual(sum("pip install" in line for line in log), 1)


class SlidesMemoryTests(TestCase):
    def _app(self, remembered: str, folder: str, ticked: bool) -> MagicMock:
        app = MagicMock()
        app._slides_folder = remembered
        app.directory_var.get.return_value = folder
        app.save_slides_var.get.return_value = ticked
        app._same_folder = SlidelogueApp._same_folder
        return app

    def test_ticking_remembers_the_current_folder(self) -> None:
        app = self._app("", r"D:\Course", True)
        self.assertEqual(SlidelogueApp._remembered_slides_folder(app), r"D:\Course")

    def test_unticking_in_that_folder_forgets_it(self) -> None:
        app = self._app(r"D:\Course", r"D:\Course", False)
        self.assertEqual(SlidelogueApp._remembered_slides_folder(app), "")

    def test_a_run_elsewhere_with_the_box_off_keeps_the_course(self) -> None:
        app = self._app(r"D:\Course", r"D:\Videos\Chemistry", False)
        self.assertEqual(SlidelogueApp._remembered_slides_folder(app), r"D:\Course")


class WindowLockTimerTests(TestCase):
    def test_the_window_renews_its_lock_until_it_lets_go(self) -> None:
        app = MagicMock()
        app._lock = MagicMock()
        app.root.after.return_value = "timer-1"
        SlidelogueApp._renew_lock(app)
        app._lock.refresh.assert_called_once()
        self.assertEqual(app._lock_timer, "timer-1")

        lock = app._lock
        SlidelogueApp._release_lock(app)
        app.root.after_cancel.assert_called_once_with("timer-1")
        lock.release.assert_called_once()
        self.assertIsNone(app._lock)


class SecondCtrlCThread(InterruptedThread):
    """As on Windows: the second Ctrl+C lands outside join(), once it returns."""

    def __init__(self, target, daemon=None) -> None:
        super().__init__(target, daemon)
        self.interrupted = False
        self.second_sent = False

    def join(self, timeout=None) -> None:
        if not self.interrupted:
            self.interrupted = True
            raise KeyboardInterrupt

    def is_alive(self) -> bool:
        if self.interrupted and not self.second_sent:
            self.second_sent = True
            raise KeyboardInterrupt
        return self.alive


class SecondCtrlCTests(TestCase):
    def test_a_second_ctrl_c_still_prints_the_totals(self) -> None:
        case = RunQueueTests("test_ctrl_c_still_counts_the_videos_finished_before_it")
        case.setUp()
        self.addCleanup(case.doCleanups)
        code, output = case._main(thread=SecondCtrlCThread)
        self.assertIn("Total: 2 transcribed", output)
        self.assertFalse((case.base / LOCK_NAME).exists())


class FolderDetectionTests(_Folder):
    def test_a_lesson_folder_renamed_by_hand_is_still_found(self) -> None:
        self._lesson("L01")
        renamed = self.base / "L05"
        renamed.mkdir()
        (renamed / "Lesson 5.mp4").write_bytes(b"video")
        videos, without = extract_tool.videos_under(self.base, redo=False)
        self.assertEqual([v.name for v in videos], ["L01.mp4", "Lesson 5.mp4"])

    def test_a_course_with_notes_named_after_it_is_still_a_course(self) -> None:
        course = self.base / "French"
        course.mkdir()
        (course / "French.txt").write_text("notes", encoding="utf-8")
        lesson = course / "L01"
        lesson.mkdir()
        (lesson / "L01.mp4").write_bytes(b"video")
        videos, _ = extract_tool.videos_under(course, redo=False)
        self.assertEqual(videos, [lesson / "L01.mp4"])
        self.assertEqual(extract_tool.lock_folder(course), course)

    def test_a_video_file_locks_its_course(self) -> None:
        self._lesson("L01")
        self.assertEqual(extract_tool.lock_folder(self.base / "L01" / "L01.mp4"), self.base)
        self.assertEqual(extract_tool.lock_folder(self.base / "L01"), self.base)

    def test_a_channel_of_group_folders_is_not_reported_as_done(self) -> None:
        group = self.base / "Term 1"
        (group / "Lesson 01").mkdir(parents=True)
        (group / "Lesson 01" / "Lesson 01.mp4").write_bytes(b"video")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = extract_tool.main([str(self.base)])
        self.assertEqual(code, 2)
        self.assertIn("No video folders", output.getvalue())
        self.assertNotIn("Nothing to do", output.getvalue())


class CourseIntroTests(_Folder):
    def test_a_course_with_an_intro_named_after_it_is_still_a_course(self) -> None:
        course = self.base / "French"
        (course / "L01").mkdir(parents=True)
        (course / "French.mp4").write_bytes(b"intro")
        (course / "L01" / "L01.mp4").write_bytes(b"lesson")
        videos, _ = extract_tool.videos_under(course, redo=False)
        self.assertEqual([v.name for v in videos], ["L01.mp4"])
        self.assertEqual(extract_tool.lock_folder(course), course.resolve())

    def test_a_channel_with_a_stray_video_and_group_folders_has_nothing_to_do(self) -> None:
        (self.base / "stray.mp4").write_bytes(b"video")
        (self.base / "Term 1" / "Lesson 01").mkdir(parents=True)
        (self.base / "Term 1" / "Lesson 01" / "Lesson 01.mp4").write_bytes(b"video")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = extract_tool.main([str(self.base)])
        self.assertEqual(code, 2)
        self.assertIn("No video folders", output.getvalue())

    def test_a_mistyped_path_is_not_reported_as_done(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = extract_tool.main([str(self.base / "French coures")])
        self.assertEqual(code, 2)
        self.assertIn("Not found", output.getvalue())
        self.assertNotIn("Nothing to do", output.getvalue())

    def test_a_relative_lesson_path_still_locks_its_course(self) -> None:
        import os
        self._lesson("L01")
        here = os.getcwd()
        os.chdir(self.base / "L01")
        self.addCleanup(os.chdir, here)
        self.assertEqual(extract_tool.lock_folder(Path(".")), self.base.resolve())
        self.assertEqual(extract_tool.lock_folder(Path("L01.mp4")), self.base.resolve())

    def test_ctrl_c_handling_is_put_back_after_the_run(self) -> None:
        import signal
        before = signal.getsignal(signal.SIGINT)
        case = RunQueueTests("test_ctrl_c_still_counts_the_videos_finished_before_it")
        case.setUp()
        self.addCleanup(case.doCleanups)
        case._main(thread=SecondCtrlCThread)
        self.assertIs(signal.getsignal(signal.SIGINT), before)


class RenamedLessonTests(_Folder):
    def test_a_renamed_lesson_with_a_notes_folder_is_found_both_ways(self) -> None:
        lesson = self.base / "L01"
        (lesson / "notes").mkdir(parents=True)
        (lesson / "lesson-old.mp4").write_bytes(b"video")
        self.assertEqual(
            [v.name for v in extract_tool.videos_under(self.base, redo=False)[0]],
            ["lesson-old.mp4"],
        )
        self.assertEqual(
            [v.name for v in extract_tool.videos_under(lesson, redo=False)[0]],
            ["lesson-old.mp4"],
        )
        self.assertEqual(extract_tool.lock_folder(lesson), self.base.resolve())

    def test_ctrl_c_is_ignored_before_the_kill_starts(self) -> None:
        import signal
        order: list[str] = []
        real_ignore = run_queue._ignore_ctrl_c

        def ignore():
            order.append("ignore")
            return real_ignore()

        class Runner:
            def cancel(self) -> None:
                order.append("cancel")

        class NeverStartedThread(InterruptedThread):
            def start(self) -> None:
                pass  # Ctrl+C arrives before the batch does anything

        case = RunQueueTests("test_ctrl_c_still_counts_the_videos_finished_before_it")
        case.setUp()
        self.addCleanup(case.doCleanups)
        before = signal.getsignal(signal.SIGINT)
        log = SimpleNamespace(path=None, write=lambda message: None, close=lambda: None)
        with patch.object(run_queue, "_ignore_ctrl_c", ignore),                 patch.object(run_queue, "PipelineRunner", return_value=Runner()),                 patch.object(run_queue, "missing_dependencies", return_value=[]),                 patch.object(run_queue, "installed_models",
                             return_value=[SimpleNamespace(name="turbo")]),                 patch.object(run_queue, "RunLog", return_value=log),                 patch.object(run_queue, "saved_sign_in", return_value=SignIn()),                 patch.object(run_queue.threading, "Thread", NeverStartedThread),                 contextlib.redirect_stdout(io.StringIO()):
            run_queue.main([str(case.base)])
        self.assertEqual(order[:2], ["ignore", "cancel"])
        self.assertIs(signal.getsignal(signal.SIGINT), before)
