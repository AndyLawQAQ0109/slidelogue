"""Whisper's timed subtitles are kept beside the plain transcript.

The transcriber is stubbed with a fake that, like the real one, writes into
--output_dir under the name of its input file, plus formats nobody asked for.
"""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slidelogue.pipeline import (
    BatchItem,
    PipelineCancelled,
    PipelineOptions,
    PipelineRunner,
    file_url,
)

_FORMATS = ("txt", "srt", "vtt", "tsv", "json")


class TimestampTests(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.output = self.root / "out"
        self.template = PipelineOptions(url="", filename="", save_directory=self.output)

    def whisper(self, formats=_FORMATS):
        def run(command, on_log):
            if "--transcribe" not in command:
                return
            media = Path(command[command.index("--transcribe") + 1])
            out = Path(command[command.index("--output_dir") + 1])
            for extension in formats:
                (out / f"{media.stem}.{extension}").write_text(
                    f"{extension} of {media.name}", encoding="utf-8")
        return run

    def run_items(self, items, whisper=None, download=None):
        with ExitStack() as stack:
            stack.enter_context(patch.object(
                PipelineRunner, "_run_command", side_effect=whisper or self.whisper()))
            if download:
                stack.enter_context(
                    patch.object(PipelineRunner, "_download", side_effect=download))
            return PipelineRunner().run_batch(
                items, self.template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

    def test_a_file_keeps_text_subtitles_and_notes_and_no_other_format(self) -> None:
        lecture = self.root / "Week 1 recording.mp4"
        lecture.write_bytes(b"media")

        report = self.run_items([BatchItem(file_url(lecture), "W01")])

        folder = self.output / "W01"
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         ["W01.notes.md", "W01.srt", "W01.txt", "W01.url"])
        self.assertEqual((folder / "W01.srt").read_text(encoding="utf-8"),
                         "srt of Week 1 recording.mp4")
        result = report.outcomes[0].result
        self.assertEqual(result.subtitles_path, folder / "W01.srt")
        self.assertEqual(result.transcript_path, folder / "W01.txt")

    def test_a_downloaded_video_gets_subtitles_too(self) -> None:
        def download(options, on_log, on_stage):
            video = options.output_directory / f"{options.filename}.mp4"
            video.write_bytes(b"video")
            return video

        report = self.run_items([BatchItem("https://youtu.be/abc", "L01")],
                                download=download)

        folder = self.output / "L01"
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         ["L01.mp4", "L01.notes.md", "L01.srt", "L01.txt", "L01.url"])
        self.assertEqual(report.outcomes[0].result.subtitles_path, folder / "L01.srt")

    def test_no_subtitles_still_keeps_the_transcript(self) -> None:
        lecture = self.root / "talk.m4a"
        lecture.write_bytes(b"media")

        report = self.run_items([BatchItem(file_url(lecture))],
                                whisper=self.whisper(formats=("txt",)))

        self.assertEqual(report.done, 1)
        self.assertIsNone(report.outcomes[0].result.subtitles_path)
        self.assertTrue((self.output / "talk" / "talk.txt").is_file())

    def test_files_already_in_the_folder_are_not_touched(self) -> None:
        lecture = self.root / "talk.m4a"
        lecture.write_bytes(b"media")
        folder = self.output / "talk"
        folder.mkdir(parents=True)
        # Put there by the user or another program, not by this run.
        (folder / "talk.vtt").write_text("kept", encoding="utf-8")
        (folder / "talk.json").write_text("kept", encoding="utf-8")

        self.run_items([BatchItem(file_url(lecture))])

        self.assertEqual((folder / "talk.vtt").read_text(encoding="utf-8"), "kept")
        self.assertEqual((folder / "talk.json").read_text(encoding="utf-8"), "kept")

    def test_a_cancel_during_whisper_leaves_no_transcript_and_no_scratch(self) -> None:
        lecture = self.root / "talk.m4a"
        lecture.write_bytes(b"media")
        runner = PipelineRunner()

        def cancelled(command, on_log):
            self.whisper()(command, on_log)
            runner.cancel()
            raise PipelineCancelled("The operation was cancelled.")

        with patch.object(PipelineRunner, "_run_command", side_effect=cancelled):
            report = runner.run_batch(
                [BatchItem(file_url(lecture))], self.template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

        self.assertTrue(report.cancelled)
        folder = self.output / "talk"
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["talk.url"])
