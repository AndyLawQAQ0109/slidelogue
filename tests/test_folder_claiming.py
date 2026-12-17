"""Which folder a video is written into, across separate runs.

A transcript is the source of truth, so the one rule that must hold on every
path is that a video never lands in a folder another video already owns.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slidelogue.pipeline import (
    BatchItem,
    BatchReport,
    ItemStatus,
    PipelineError,
    PipelineOptions,
    PipelineResult,
    PipelineRunner,
    folder_owners,
    folder_video_id,
    write_source_url,
)


class FolderClaimingTests(TestCase):
    """Downloading and transcribing are stubbed out; the folders are real."""

    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name)
        self.template = PipelineOptions(url="", filename="", save_directory=self.base)
        self.started: list[str] = []

    def _run(self, items, skip_existing=True) -> BatchReport:
        def fake_run_one(options, on_log, on_stage):
            self.started.append(options.filename)
            transcript = options.output_directory / f"{options.filename}.txt"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text(f"transcript of {options.url}", encoding="utf-8")
            source = write_source_url(options)
            return PipelineResult(transcript, transcript, source)

        # A fresh runner per call, the way the window's Start builds one per run.
        with patch.object(PipelineRunner, "_run_one", side_effect=fake_run_one):
            return PipelineRunner().run_batch(
                items,
                self.template,
                on_log=lambda line: None,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
                skip_existing=skip_existing,
            )

    def _save(self, name: str, url: str | None, transcript: bool = True) -> Path:
        """A folder as an earlier run, or the user, left it."""
        folder = self.base / name
        folder.mkdir(parents=True)
        if url is not None:
            write_source_url(PipelineOptions(url=url, filename=name, save_directory=self.base))
        if transcript:
            (folder / f"{name}.txt").write_text(f"original {name}", encoding="utf-8")
        return folder

    def _text(self, folder: Path) -> str:
        return (folder / f"{folder.name}.txt").read_text(encoding="utf-8")

    # An inline name must not overwrite another video's folder.

    def test_an_inline_name_used_by_another_video_fails_instead_of_overwriting(self) -> None:
        lesson = self._save("L01", "https://youtu.be/first")

        for skip_existing in (True, False):
            with self.subTest(skip_existing=skip_existing):
                report = self._run([BatchItem(url="https://youtu.be/second", name="L01")],
                                   skip_existing=skip_existing)

                self.assertEqual(self.started, [])
                self.assertEqual(report.outcomes[0].status, ItemStatus.FAILED)
                # The message says which folder and which video are in the way.
                self.assertIn(str(lesson), report.outcomes[0].message)
                self.assertIn("first", report.outcomes[0].message)
                self.assertEqual(self._text(lesson), "original L01")
                self.assertEqual(folder_video_id(lesson, "L01"), "first")

    def test_a_clash_fails_only_that_link(self) -> None:
        self._save("L01", "https://youtu.be/first")
        report = self._run([
            BatchItem(url="https://youtu.be/second", name="L01"),
            BatchItem(url="https://youtu.be/third", name="L02"),
        ])
        self.assertEqual(self.started, ["L02"])
        self.assertEqual((report.done, report.failed), (1, 1))

    def test_a_numbered_inline_name_skips_folders_of_other_videos(self) -> None:
        # Two links named "Mine" in one queue became "Mine" and "Mine (2)".
        self._run([BatchItem(url="https://youtu.be/a", name="Mine"),
                   BatchItem(url="https://youtu.be/b", name="Mine")])
        self.started.clear()

        # A later queue repeats the name again for a third video.
        report = self._run([BatchItem(url="https://youtu.be/a", name="Mine"),
                            BatchItem(url="https://youtu.be/c", name="Mine")])

        self.assertEqual(self.started, ["Mine (3)"])
        self.assertEqual((report.skipped, report.done), (1, 1))
        self.assertEqual(folder_video_id(self.base / "Mine (2)", "Mine (2)"), "b")
        self.assertEqual(self._text(self.base / "Mine (2)"),
                         "transcript of https://youtu.be/b")

    def test_running_one_video_refuses_a_folder_another_video_owns(self) -> None:
        # The last line of defence, whatever chose the folder.
        folder = self._save("Ep", "https://youtu.be/first")
        options = PipelineOptions(url="https://youtu.be/second", filename="Ep",
                                  save_directory=self.base)

        with patch.object(PipelineRunner, "_download") as download:
            with self.assertRaises(PipelineError) as raised:
                PipelineRunner()._run_one(options, lambda line: None, lambda s, p: None)

        download.assert_not_called()
        self.assertIn("first", str(raised.exception))
        self.assertEqual(folder_video_id(folder, "Ep"), "first")
        self.assertEqual(self._text(folder), "original Ep")

    # A video with two folders resumes from the finished one.

    def test_owners_prefers_the_folder_with_the_transcript(self) -> None:
        # Sorts first, but only a failed attempt's .url is in it.
        self._save("Attempt", "https://youtu.be/a", transcript=False)
        self._save("Episode", "https://youtu.be/a")

        self.assertEqual(folder_owners(self.base), {"a": "Episode"})

    def test_a_video_with_an_abandoned_folder_is_not_transcribed_again(self) -> None:
        self._save("Attempt", "https://youtu.be/a", transcript=False)
        self._save("Episode", "https://youtu.be/a")

        report = self._run([BatchItem(url="https://youtu.be/a")])

        self.assertEqual(self.started, [])
        self.assertEqual(report.outcomes[0].status, ItemStatus.SKIPPED)
        self.assertEqual(report.outcomes[0].name, "Episode")

    # A folder without a source link (made by hand, or its .url deleted) resumes.

    def test_a_folder_without_a_link_is_resumed_for_a_bare_link(self) -> None:
        unlinked = self._save("Some Title", url=None)

        with patch.object(PipelineRunner, "_resolve_name", return_value="Some Title"):
            report = self._run([BatchItem(url="https://youtu.be/a")])

        self.assertEqual(self.started, [])
        self.assertEqual(report.outcomes[0].status, ItemStatus.SKIPPED)
        self.assertEqual(report.outcomes[0].name, "Some Title")
        self.assertEqual([p.name for p in self.base.iterdir()], ["Some Title"])
        self.assertEqual(self._text(unlinked), "original Some Title")

    def test_replacing_does_not_reach_a_folder_without_a_link(self) -> None:
        # Nothing proves that transcript is this video's, so it is not replaced.
        unlinked = self._save("Some Title", url=None)

        with patch.object(PipelineRunner, "_resolve_name", return_value="Some Title"):
            self._run([BatchItem(url="https://youtu.be/a")], skip_existing=False)

        self.assertEqual(self.started, ["Some Title (2)"])
        self.assertEqual(self._text(unlinked), "original Some Title")

    def test_resuming_a_folder_without_a_link_never_takes_another_videos(self) -> None:
        # A .url naming another video, and one too damaged to name anything.
        other = self._save("Some Title", "https://youtu.be/other")
        damaged = self._save("Some Title (2)", url=None)
        (damaged / "Some Title (2).url").write_text("garbage", encoding="utf-8")

        with patch.object(PipelineRunner, "_resolve_name", return_value="Some Title"):
            report = self._run([BatchItem(url="https://youtu.be/a")])

        self.assertEqual(self.started, ["Some Title (3)"])
        self.assertEqual(report.done, 1)
        self.assertEqual(self._text(other), "original Some Title")
        self.assertEqual(self._text(damaged), "original Some Title (2)")

    def test_a_folder_without_a_link_or_transcript_is_not_resumed(self) -> None:
        self._save("Some Title", url=None, transcript=False)

        with patch.object(PipelineRunner, "_resolve_name", return_value="Some Title"):
            self._run([BatchItem(url="https://youtu.be/a")])

        self.assertEqual(self.started, ["Some Title (2)"])
