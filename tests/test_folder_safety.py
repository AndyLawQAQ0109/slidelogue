"""Folders whose ownership cannot be read, folders that cannot be
read at all, and what the window tells the user about them.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from slidelogue import ui
from slidelogue.pipeline import (
    BatchItem,
    BatchReport,
    ItemOutcome,
    ItemStatus,
    PipelineOptions,
    PipelineResult,
    PipelineRunner,
    folder_video_id,
    is_reserved_filename,
    sanitize_filename,
    write_source_url,
)
from slidelogue.ui import SlidelogueApp


class _Folders(TestCase):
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
            return PipelineResult(transcript, transcript, write_source_url(options))

        with patch.object(PipelineRunner, "_run_one", side_effect=fake_run_one):
            return PipelineRunner().run_batch(
                items, self.template,
                on_log=lambda line: None,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
                skip_existing=skip_existing,
            )

    def _folder(self, name: str, url_bytes: bytes | None) -> Path:
        folder = self.base / name
        folder.mkdir()
        (folder / f"{name}.txt").write_text(f"original {name}", encoding="utf-8")
        if url_bytes is not None:
            (folder / f"{name}.url").write_bytes(url_bytes)
        return folder


def _shortcut(url: str, encoding: str) -> bytes:
    return f"[InternetShortcut]\r\nURL={url}\r\n".encode(encoding)


class UnreadableOwnerTests(_Folders):
    def test_a_utf16_shortcut_is_read(self) -> None:
        folder = self._folder("L01", _shortcut("https://youtu.be/first", "utf-16"))
        self.assertEqual(folder_video_id(folder, "L01"), "first")

    def test_another_videos_utf16_or_damaged_shortcut_protects_its_folder(self) -> None:
        cases = {
            "utf-16": _shortcut("https://youtu.be/first", "utf-16"),
            "damaged": b"\x00\x81garbage with no link",
        }
        for label, url_bytes in cases.items():
            for skip_existing in (True, False):
                with self.subTest(label, skip_existing=skip_existing):
                    folder = self.base / f"{label}-{skip_existing}"
                    self._folder(folder.name, url_bytes)
                    self.started.clear()

                    report = self._run(
                        [BatchItem(url="https://youtu.be/second", name=folder.name)],
                        skip_existing=skip_existing,
                    )

                    self.assertEqual(self.started, [])
                    self.assertEqual(report.outcomes[0].status, ItemStatus.FAILED)
                    self.assertEqual(
                        (folder / f"{folder.name}.txt").read_text(encoding="utf-8"),
                        f"original {folder.name}",
                    )
                    self.assertEqual((folder / f"{folder.name}.url").read_bytes(), url_bytes)

    def test_the_same_video_in_a_utf16_shortcut_still_resumes(self) -> None:
        self._folder("L01", _shortcut("https://youtu.be/first", "utf-16"))

        report = self._run([BatchItem(url="https://youtu.be/first", name="L01")])

        self.assertEqual(report.outcomes[0].status, ItemStatus.SKIPPED)
        self.assertEqual(self.started, [])


class UnreadableFolderTests(_Folders):
    def test_a_folder_that_cannot_be_checked_fails_only_its_own_link(self) -> None:
        with patch.object(
            PipelineRunner, "_finished_name",
            side_effect=[PermissionError("Access is denied"), None],
        ):
            report = self._run([
                BatchItem(url="https://youtu.be/a", name="A"),
                BatchItem(url="https://youtu.be/b", name="B"),
            ])

        self.assertEqual([o.status for o in report.outcomes],
                         [ItemStatus.FAILED, ItemStatus.DONE])
        self.assertIn("Access is denied", report.outcomes[0].message)
        self.assertEqual(self.started, ["B"])

    def test_the_late_transcript_check_cannot_stop_the_queue(self) -> None:
        real_is_file = Path.is_file

        def is_file(path: Path) -> bool:
            if path.name == "Title.txt":
                raise OSError("The network name is no longer available")
            return real_is_file(path)

        with patch.object(PipelineRunner, "_resolve_name", return_value="Title"), \
                patch.object(Path, "is_file", is_file):
            report = self._run([
                BatchItem(url="https://youtu.be/a"),
                BatchItem(url="https://youtu.be/b", name="B"),
            ])

        self.assertEqual([o.status for o in report.outcomes],
                         [ItemStatus.FAILED, ItemStatus.DONE])
        self.assertEqual(self.started, ["B"])


class MoreReservedNamesTests(TestCase):
    def test_superscript_ports_and_console_names_are_reserved(self) -> None:
        for name in ("COM¹", "lpt³", "CONIN$", "conout$.txt", "COM² .mp4"):
            with self.subTest(name):
                self.assertTrue(is_reserved_filename(name))
                self.assertFalse(is_reserved_filename(sanitize_filename(name)))


def _app() -> MagicMock:
    app = MagicMock()
    app._last_output = None
    return app


class WindowTests(TestCase):
    def test_the_skip_box_is_locked_while_working(self) -> None:
        app = _app()
        SlidelogueApp._set_working(app, True)
        app.skip_existing_check.configure.assert_called_with(state="disabled")
        SlidelogueApp._set_working(app, False)
        app.skip_existing_check.configure.assert_called_with(state="normal")

    def test_open_folder_points_at_a_skipped_video(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            app = _app()
            app._run_directory = base
            report = BatchReport(outcomes=[
                ItemOutcome(BatchItem("https://youtu.be/a"), "Ep one", ItemStatus.SKIPPED),
            ])
            with patch.object(ui, "messagebox"):
                SlidelogueApp._handle_complete(app, report)
            self.assertEqual(app._last_output, base / "Ep one")

    def test_a_queue_that_failed_does_not_say_complete(self) -> None:
        app = _app()
        app._run_directory = Path(".")
        failed = ItemOutcome(BatchItem("https://youtu.be/a"), "a", ItemStatus.FAILED,
                             message="Private video")
        with patch.object(ui, "messagebox"):
            SlidelogueApp._handle_complete(app, BatchReport(outcomes=[failed, failed]))
        app._show_stage.assert_called_with("Finished with errors", 0)


class ReplaceDialogTests(_Folders):
    def test_the_dialog_separates_replaced_failing_and_unknown_links(self) -> None:
        write = lambda name, url: write_source_url(  # noqa: E731
            PipelineOptions(url=url, filename=name, save_directory=self.base))
        self._folder("L01", None)
        write("L01", "https://youtu.be/other")         # another video's folder
        self._folder("L02", None)
        write("L02", "https://youtu.be/two")           # this video's own transcript
        self._folder("Old Title", None)
        write("Old Title", "https://youtu.be/three")   # found by its video, no name given
        items = [
            BatchItem("https://youtu.be/one", "L01"),
            BatchItem("https://youtu.be/two", "L02"),
            BatchItem("https://youtu.be/three"),
            BatchItem("https://youtu.be/four"),
        ]
        app = MagicMock()
        with patch.object(ui, "messagebox") as box:
            box.askyesno.return_value = True
            SlidelogueApp._confirm_replacing(app, items, self.template)
        message = box.askyesno.call_args.args[1]

        self.assertIn("Up to 2 already have a transcript that will be replaced (L02, Old Title)",
                      message)
        self.assertIn("1 name(s) belong to another video's folder and will fail", message)
        self.assertIn("(L01)", message)
        self.assertIn("1 link(s) are named from their video title", message)
