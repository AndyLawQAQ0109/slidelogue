"""Queueing audio and video files that are already on this computer.

A file is held as a file:// URL, so it goes through the same queue, folder
claiming and resume rules as a link. Whisper and ffmpeg are stubbed out; the
files and folders are real.
"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue import ui
from slidelogue.pipeline import (
    BatchItem,
    ItemStatus,
    PipelineOptions,
    PipelineRunner,
    SLIDES_DIRNAME,
    file_url,
    folder_video_id,
    local_path,
    media_files_in,
    missing_dependencies,
    needs_downloader,
    parse_batch_input,
    source_id,
)


class _Files(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.course = self.root / "course"
        self.course.mkdir()
        self.output = self.root / "notes"

    def media(self, name: str, folder: Path | None = None) -> Path:
        path = (folder or self.course) / name
        path.write_bytes(b"media")
        return path


class ChoosingTests(TestCase):
    def offered(self, system: str) -> list[str]:
        """The patterns that Add files… shows files by."""
        app = SimpleNamespace(root=None, _append_lines=lambda lines: None)
        with patch.object(ui.filedialog, "askopenfilenames", return_value=()) as choose, \
                patch.object(ui.os, "name", system):
            ui.SlidelogueApp._add_files(app)
        return choose.call_args.kwargs["filetypes"][0][1].split()

    def test_capitals_in_an_ending_count_only_where_the_system_tells_them_apart(self) -> None:
        self.assertIn("*.mp4", self.offered("nt"))
        self.assertNotIn("*.MP4", self.offered("nt"))
        self.assertLessEqual({"*.mp4", "*.MP4", "*.wav", "*.WAV"}, set(self.offered("posix")))


class ParsingTests(_Files):
    def test_a_file_path_is_queued_as_a_file_url(self) -> None:
        lecture = self.media("Lecture 1.mp4")
        items = parse_batch_input(str(lecture))
        self.assertEqual(len(items), 1)
        self.assertEqual(local_path(items[0].url), lecture.resolve())
        self.assertEqual(items[0].label, str(lecture.resolve()))

    def test_quotes_from_copy_as_path_are_ignored_and_a_name_is_kept(self) -> None:
        lecture = self.media("Lecture 1.mp4")
        items = parse_batch_input(f'"{lecture}" | L01')
        self.assertEqual(items[0].name, "L01")
        self.assertEqual(local_path(items[0].url), lecture.resolve())

    def test_audio_files_are_accepted(self) -> None:
        podcast = self.media("episode.m4a")
        self.assertEqual(len(parse_batch_input(str(podcast))), 1)

    def test_a_folder_stands_for_its_media_files_in_explorer_order(self) -> None:
        for name in ("Lesson 10.mp4", "Lesson 2.mp4", "notes.pdf", "Lesson 1.mp3"):
            self.media(name)
        (self.course / "already saved").mkdir()
        self.media("inside.mp4", self.course / "already saved")

        items = parse_batch_input(str(self.course))

        self.assertEqual([local_path(item.url).name for item in items],
                         ["Lesson 1.mp3", "Lesson 2.mp4", "Lesson 10.mp4"])

    def test_a_folder_cannot_be_given_one_name(self) -> None:
        self.media("a.mp4")
        with self.assertRaisesRegex(ValueError, "Line 1: a folder"):
            parse_batch_input(f"{self.course} | Course")

    @skipUnless(os.name == "nt", "Windows file names ignore case")
    def test_the_same_file_twice_is_queued_once(self) -> None:
        lecture = self.media("Lecture.mp4")
        text = f"{lecture}\n{str(lecture).upper()} | L01"
        items = parse_batch_input(text)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "L01")

    def test_links_and_files_can_share_a_queue(self) -> None:
        lecture = self.media("Lecture.mp4")
        items = parse_batch_input(f"https://youtu.be/abc\n{lecture}")
        self.assertEqual(len(items), 2)
        self.assertTrue(needs_downloader(items))
        self.assertFalse(needs_downloader(items[1:]))

    def test_bad_lines_say_which_line_and_why(self) -> None:
        self.media("slides.pdf")
        cases = {
            str(self.course / "missing.mp4"): "was not found",
            str(self.course / "slides.pdf"): "not an audio or video file",
            "lecture.mp4": "full path",
            str(self.root / "notes"): "was not found",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                with self.assertRaisesRegex(ValueError, f"Line 2: .*{reason}"):
                    parse_batch_input(f"# comment\n{line}")

    def test_an_empty_folder_is_reported(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "no audio or video"):
            parse_batch_input(str(empty))
        self.assertEqual(media_files_in(empty), [])


class IdentityTests(_Files):
    @skipUnless(os.name == "nt", "Windows file names ignore case")
    def test_a_file_is_the_same_source_however_it_is_spelled(self) -> None:
        lecture = self.media("Lecture.mp4")
        self.assertEqual(source_id(file_url(lecture)),
                         source_id(file_url(Path(str(lecture).upper()))))
        self.assertNotEqual(source_id(file_url(lecture)),
                            source_id(file_url(self.media("Other.mp4"))))

    def test_links_keep_their_video_id(self) -> None:
        self.assertEqual(source_id("https://www.youtube.com/watch?v=abc"), "abc")
        self.assertIsNone(local_path("https://youtu.be/abc"))

    def test_non_ascii_names_survive_the_round_trip(self) -> None:
        lecture = self.media("第 1 课 Leçon.mp4")
        self.assertEqual(local_path(file_url(lecture)), lecture.resolve())

    def test_yt_dlp_is_only_required_for_links(self) -> None:
        with patch("slidelogue.pipeline.shutil.which", return_value=None), \
                patch("slidelogue.pipeline.importlib.util.find_spec", return_value=None):
            self.assertEqual(missing_dependencies(include_downloader=False),
                             ["ffmpeg", "faster-whisper"])
            self.assertIn("yt-dlp", missing_dependencies())


class RunTests(_Files):
    def setUp(self) -> None:
        super().setUp()
        self.commands: list[list[str]] = []
        self.template = PipelineOptions(url="", filename="", save_directory=self.output)

    def fake_command(self, command, on_log) -> None:
        """Whisper writes `<input stem>.txt` into --output_dir, like the real one."""
        self.commands.append(list(command))
        if "--transcribe" in command:
            media = Path(command[command.index("--transcribe") + 1])
            out = Path(command[command.index("--output_dir") + 1])
            (out / f"{media.stem}.txt").write_text(f"words of {media.name}", encoding="utf-8")

    def run_queue(self, text: str, template: PipelineOptions | None = None, **patches):
        with patch.object(PipelineRunner, "_run_command", side_effect=self.fake_command), \
                patch.object(PipelineRunner, "_save_slides") as save:
            report = PipelineRunner().run_batch(
                parse_batch_input(text), template or self.template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        return report, save

    def test_a_file_is_transcribed_in_place_into_its_own_folder(self) -> None:
        lecture = self.media("Lecture 1.mp4")

        report, _ = self.run_queue(str(lecture))

        self.assertEqual(report.done, 1)
        folder = self.output / "Lecture 1"
        self.assertEqual((folder / "Lecture 1.txt").read_text(encoding="utf-8"),
                         "words of Lecture 1.mp4")
        # Nothing was downloaded and the video was not copied.
        self.assertEqual(["--transcribe" in command for command in self.commands], [True])
        self.assertFalse(any(path.suffix == ".mp4" for path in folder.iterdir()))
        self.assertFalse((folder / ".whisper-output").exists())
        # The shortcut points back at the original file.
        self.assertEqual(folder_video_id(folder, "Lecture 1"), source_id(file_url(lecture)))
        self.assertEqual(report.outcomes[0].result.video_path, lecture.resolve())

    def test_a_named_file_gets_the_name_even_though_whisper_uses_the_file_name(self) -> None:
        lecture = self.media("2024-03-01 recording.mp4")

        self.run_queue(f"{lecture} | L01")

        folder = self.output / "L01"
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["L01.txt", "L01.url"])

    def test_a_second_run_skips_the_file(self) -> None:
        lecture = self.media("Lecture 1.mp4")
        self.run_queue(str(lecture))
        self.commands.clear()

        report, _ = self.run_queue(str(lecture))

        self.assertEqual(report.skipped, 1)
        self.assertEqual(self.commands, [])

    def test_two_files_with_the_same_name_get_separate_folders(self) -> None:
        other = self.root / "other"
        other.mkdir()
        first = self.media("Intro.mp4")
        second = self.media("Intro.mp4", other)

        report, _ = self.run_queue(f"{first}\n{second}")

        self.assertEqual([outcome.name for outcome in report.outcomes], ["Intro", "Intro (2)"])
        self.assertEqual((self.output / "Intro (2)" / "Intro (2).txt").read_text(
            encoding="utf-8"), "words of Intro.mp4")

    def test_slide_images_are_saved_in_the_output_folder_not_beside_the_file(self) -> None:
        lecture = self.media("Lecture 1.mp4")
        template = PipelineOptions(url="", filename="", save_directory=self.output,
                                   save_slides=True)

        _, save = self.run_queue(str(lecture), template)

        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], lecture.resolve())
        self.assertEqual(save.call_args.args[3], self.output / "Lecture 1" / SLIDES_DIRNAME)

    def test_a_skipped_file_gets_slides_from_the_original(self) -> None:
        lecture = self.media("Lecture 1.mp4")
        self.run_queue(str(lecture))
        template = PipelineOptions(url="", filename="", save_directory=self.output,
                                   save_slides=True)

        report, save = self.run_queue(str(lecture), template)

        self.assertEqual(report.skipped, 1)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], lecture.resolve())
        self.assertEqual(save.call_args.args[3], self.output / "Lecture 1" / SLIDES_DIRNAME)

    def test_a_file_moved_away_after_queueing_fails_only_that_item(self) -> None:
        gone = self.media("gone.mp4")
        kept = self.media("kept.mp4")
        items = parse_batch_input(f"{gone}\n{kept}")
        gone.unlink()

        with patch.object(PipelineRunner, "_run_command", side_effect=self.fake_command):
            report = PipelineRunner().run_batch(
                items, self.template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

        self.assertEqual([o.status for o in report.outcomes],
                         [ItemStatus.FAILED, ItemStatus.DONE])
        self.assertIn("was not found", report.outcomes[0].message)

    def test_whisper_writing_nothing_is_a_failure_and_leaves_no_scratch_folder(self) -> None:
        lecture = self.media("Lecture 1.mp4")
        with patch.object(PipelineRunner, "_run_command"):
            report = PipelineRunner().run_batch(
                [BatchItem(file_url(lecture))], self.template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

        self.assertEqual(report.failed, 1)
        self.assertFalse((self.output / "Lecture 1" / ".whisper-output").exists())
        self.assertFalse((self.output / "Lecture 1" / "Lecture 1.txt").exists())
