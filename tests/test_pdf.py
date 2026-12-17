"""Printing the slide notes as a PDF with a headless browser."""

import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue import notes
from slidelogue.notes import (
    NoBrowserError,
    NotesError,
    Section,
    Segment,
    Slide,
    find_browser,
    pdf_path,
    print_command,
    render_html,
    write_pdf,
)
from slidelogue.pipeline import BatchItem, PipelineOptions, PipelineRunner, file_url

SRT = "1\n00:00:01,000 --> 00:00:03,000\nHello & welcome.\n"
BROWSER = Path("C:/Browsers/msedge.exe")


def fake_print(command, **kwargs):
    """Stands in for the browser: writes a PDF where --print-to-pdf says."""
    target = next(arg for arg in command if arg.startswith("--print-to-pdf="))
    page = Path.from_uri(command[-1]) if hasattr(Path, "from_uri") else None
    if page is not None:
        assert page.is_file(), "the page must exist while it is printed"
    Path(target.split("=", 1)[1]).write_bytes(b"%PDF-1.7 fake")
    return subprocess.CompletedProcess(command, 0, b"", b"")


class _Folder(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name) / "Week 1"
        self.folder.mkdir()
        (self.folder / "Week 1.srt").write_text(SRT, encoding="utf-8")

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir()
                      if p.name not in {"Week 1.srt", "Week 1.notes.pdf"})


class HtmlTests(TestCase):
    def test_text_is_escaped_and_images_are_linked_like_the_markdown(self) -> None:
        slide = Slide(1, "01 a b.jpg", ((0.0, 9.0),))
        section = Section(slide, 0.0, 9.0, segments=[Segment(1, 3, "if a < b & c")])

        page = render_html("Week <1>", [section])

        self.assertIn("<h1>Week &lt;1&gt;</h1>", page)
        self.assertIn("if a &lt; b &amp; c", page)
        self.assertIn('<img src="frames/01%20a%20b.jpg" alt="Slide 1">', page)
        self.assertIn("<time>00:01</time>", page)
        self.assertIn('<meta charset="utf-8">', page)

    @skipUnless(os.name == "nt", "Windows paths")
    def test_the_print_command_uses_its_own_profile_and_no_headers(self) -> None:
        command = print_command(BROWSER, Path("C:/x/.p.html"), Path("C:/x/out.pdf"),
                                Path("C:/tmp/profile"))
        self.assertEqual(command[0], str(BROWSER))
        self.assertIn("--headless=new", command)
        self.assertIn("--no-pdf-header-footer", command)
        self.assertIn("--user-data-dir=" + str(Path("C:/tmp/profile")), command)
        self.assertIn("--print-to-pdf=" + str(Path("C:/x/out.pdf")), command)
        self.assertTrue(command[-1].startswith("file:///"))


class WritePdfTests(_Folder):
    def test_a_pdf_is_printed_and_the_page_is_cleaned_up(self) -> None:
        with patch.object(notes.subprocess, "run", side_effect=fake_print) as run:
            path = write_pdf(self.folder, "Week 1", BROWSER)

        self.assertEqual(path, pdf_path(self.folder, "Week 1"))
        self.assertEqual(path.read_bytes(), b"%PDF-1.7 fake")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(run.call_args.args[0][0], str(BROWSER))

    @skipUnless(os.name != "nt", "Snap packages are Linux's")
    def test_a_snap_browser_is_given_a_folder_it_can_see(self) -> None:
        """Ubuntu's Chromium has a /tmp of its own: what it is to read goes beside the page."""
        seen = []

        def run(command, **kwargs):
            seen.append(Path(next(arg for arg in command
                                  if arg.startswith("--user-data-dir=")).split("=", 1)[1]))
            return fake_print(command)

        with TemporaryDirectory() as programs:
            # As Ubuntu's /usr/bin/chromium-browser, and a browser of its own.
            wrapper = Path(programs) / "chromium-browser"
            wrapper.write_text("#!/bin/sh\nexec /snap/bin/chromium \"$@\"\n", encoding="utf-8")
            plain = Path(programs) / "chromium"
            plain.write_text("#!/bin/sh\nexec /usr/lib/chromium/chromium \"$@\"\n",
                             encoding="utf-8")
            for browser, beside in ((Path("/snap/bin/chromium"), True), (wrapper, True),
                                    (plain, False)):
                with self.subTest(browser=str(browser)), \
                        patch.object(notes.subprocess, "run", side_effect=run), \
                        patch.object(notes.Path, "home", return_value=self.folder.parent):
                    write_pdf(self.folder, "Week 1", browser)
                    self.assertEqual(seen[-1].is_relative_to(self.folder), beside)
                    self.assertEqual(self.leftovers(), [])

    @skipUnless(os.name != "nt", "Snap packages are Linux's")
    def test_a_snap_browser_is_not_asked_outside_the_home_folder(self) -> None:
        """It may not open anything there, and would only say it made no PDF."""
        with TemporaryDirectory() as home, \
                patch.object(notes.subprocess, "run") as run, \
                patch.object(notes.Path, "home", return_value=Path(home)), \
                self.assertRaisesRegex(NotesError, "Snap package.*outside your home folder"):
            write_pdf(self.folder, "Week 1", Path("/snap/bin/chromium"))
        run.assert_not_called()
        self.assertEqual(self.leftovers(), [])

    def print_after_the_end(self, *, prints: bool, seconds: float = 0.3) -> Path | None:
        """Print with a browser that starts itself anew and ends at once, as Edge does
        when the app was started from the desktop."""
        still_there = []

        def relaunched(command, profile: Path) -> None:
            time.sleep(seconds)
            still_there.append(Path.from_uri(command[-1]).is_file())
            profile.mkdir(parents=True)
            (profile / "lockfile").touch()
            time.sleep(seconds)
            if prints:
                fake_print(command)
                time.sleep(seconds)
            (profile / "lockfile").unlink()

        def run(command, **kwargs):
            profile = next(arg for arg in command if arg.startswith("--user-data-dir="))
            thread = threading.Thread(
                target=relaunched, args=(command, Path(profile.split("=", 1)[1])))
            thread.start()
            self.addCleanup(thread.join)
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with patch.object(notes.subprocess, "run", side_effect=run):
            try:
                return write_pdf(self.folder, "Week 1", BROWSER)
            finally:
                self.assertEqual(still_there, [True])
                self.assertEqual(self.leftovers(), [])

    def test_a_browser_that_starts_itself_anew_is_waited_for(self) -> None:
        path = self.print_after_the_end(prints=True)
        self.assertEqual(path.read_bytes(), b"%PDF-1.7 fake")

    def test_one_that_then_makes_nothing_is_an_error(self) -> None:
        with self.assertRaisesRegex(NotesError, "made no PDF"):
            self.print_after_the_end(prints=False)

    def test_one_that_never_shows_is_not_waited_for_long(self) -> None:
        nothing = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(notes.subprocess, "run", return_value=nothing), \
                patch.object(notes, "_RELAUNCH_SECONDS", 0.1), \
                self.assertRaisesRegex(NotesError, "made no PDF"):
            write_pdf(self.folder, "Week 1", BROWSER)

    def test_one_that_never_ends_is_given_up(self) -> None:
        def run(command, **kwargs):
            profile = next(arg for arg in command if arg.startswith("--user-data-dir="))
            lock = Path(profile.split("=", 1)[1]) / "lockfile"
            lock.parent.mkdir()
            lock.touch()
            return subprocess.CompletedProcess(command, 0, b"", b"")

        with patch.object(notes.subprocess, "run", side_effect=run), \
                patch.object(notes, "PRINT_TIMEOUT_SECONDS", 0.2), \
                self.assertRaisesRegex(NotesError, "did not finish"):
            write_pdf(self.folder, "Week 1", BROWSER)

    def test_edge_gets_no_reason_to_start_itself_anew(self) -> None:
        with patch.dict("os.environ", {"__COMPAT_LAYER": "DetectorsAppHealth"}), \
                patch.object(notes.subprocess, "run", side_effect=fake_print) as run:
            write_pdf(self.folder, "Week 1", BROWSER)
        environment = run.call_args.kwargs["env"]
        self.assertNotIn("__COMPAT_LAYER", environment)
        self.assertIn("PATH", environment)

    def print_with_a_file_held(self, let_go_after: int | None) -> tuple[Path, list[Path]]:
        """Print while a helper of the browser holds a file of its profile, as Edge's
        crash reporter did, until so many tries to delete it, or None for ever."""
        temporary = Path(self.directory.name) / "temp"
        temporary.mkdir()
        held, pauses = [], []

        def held_print(command, **kwargs):
            profile = Path(next(arg for arg in command if arg.startswith("--user-data-dir="))
                           .split("=", 1)[1])
            profile.mkdir()
            held.append((profile / "CrashpadMetrics-active.pma").open("wb"))
            return fake_print(command, **kwargs)

        def wait(seconds: float) -> None:
            pauses.append(seconds)
            if let_go_after is not None and len(pauses) > let_go_after:
                held[0].close()

        with patch.object(notes.subprocess, "run", side_effect=held_print), \
                patch.object(tempfile, "tempdir", str(temporary)), \
                patch("time.sleep", side_effect=wait):
            path = write_pdf(self.folder, "Week 1", BROWSER)
        left = list(temporary.iterdir())
        held[0].close()
        return path, left

    def test_a_pdf_is_kept_though_the_browser_still_holds_a_file(self) -> None:
        path, _ = self.print_with_a_file_held(let_go_after=None)
        self.assertEqual(path.read_bytes(), b"%PDF-1.7 fake")
        self.assertEqual(self.leftovers(), [])

    def test_what_the_browser_held_is_deleted_once_it_lets_go(self) -> None:
        path, left = self.print_with_a_file_held(let_go_after=2)
        self.assertTrue(path.is_file())
        self.assertEqual(left, [])

    def test_a_browser_that_makes_nothing_keeps_the_old_pdf(self) -> None:
        pdf_path(self.folder, "Week 1").write_bytes(b"old")
        failed = subprocess.CompletedProcess([], 1, b"", b"line one\nGPU crashed")
        with patch.object(notes.subprocess, "run", return_value=failed):
            with self.assertRaisesRegex(NotesError, "exit code 1.*GPU crashed"):
                write_pdf(self.folder, "Week 1", BROWSER)

        self.assertEqual(pdf_path(self.folder, "Week 1").read_bytes(), b"old")
        self.assertEqual(self.leftovers(), [])

    def test_a_hung_browser_is_stopped(self) -> None:
        hung = subprocess.TimeoutExpired("msedge", 180)
        with patch.object(notes.subprocess, "run", side_effect=hung):
            with self.assertRaisesRegex(NotesError, "did not finish"):
                write_pdf(self.folder, "Week 1", BROWSER)
        self.assertEqual(self.leftovers(), [])

    def test_no_subtitles_means_no_pdf_and_no_browser_needed(self) -> None:
        (self.folder / "Week 1.srt").unlink()
        with patch.object(notes, "find_browser", return_value=None):
            self.assertIsNone(write_pdf(self.folder, "Week 1"))

    def test_no_browser_is_its_own_error(self) -> None:
        with patch.object(notes, "find_browser", return_value=None):
            with self.assertRaises(NoBrowserError):
                write_pdf(self.folder, "Week 1")
        self.assertEqual(self.leftovers(), [])


@skipUnless(find_browser(), "needs Edge or Chrome")
@skipUnless(os.name != "nt", "Windows has its own places for browsers")
class LinuxBrowserTests(TestCase):
    def test_the_vendors_own_come_before_chromium(self) -> None:
        with TemporaryDirectory() as directory, \
                patch.dict("os.environ", {"PATH": directory}):
            self.assertIsNone(find_browser())
            for name in ("chromium", "google-chrome"):
                (Path(directory) / name).write_text("#!/bin/sh\n", encoding="utf-8")
                (Path(directory) / name).chmod(0o755)
                self.assertEqual(find_browser(), Path(directory) / name)


class RealBrowserTests(_Folder):
    def test_a_real_pdf_with_a_slide_image(self) -> None:
        frames = self.folder / "frames"
        frames.mkdir()
        # A 2x2 JPEG is enough to prove the relative image link resolves.
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=c=navy:s=64x36:d=1", "-frames:v", "1",
                        str(frames / "01 slide.jpg")], check=True)
        (frames / "frames.json").write_text(json.dumps(
            {"video": "v.mp4", "frames": [{"file": "01 slide.jpg", "start": 0, "end": 5}]}),
            encoding="utf-8")
        (self.folder / "Week 1.srt").write_text(
            "1\n00:00:01,000 --> 00:00:03,000\n供给和需求 Leçon d'économie\n", encoding="utf-8")

        path = write_pdf(self.folder, "Week 1")

        data = path.read_bytes()
        self.assertTrue(data.startswith(b"%PDF"))
        self.assertIn(b"/Image", data)  # the slide made it in
        self.assertEqual(self.leftovers(), ["frames"])

    def test_large_slide_images_are_printed_smaller(self) -> None:
        frames = self.folder / "frames"
        frames.mkdir()
        image = frames / "01 slide.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=1920x1080:d=1,noise=alls=20", "-frames:v", "1", "-q:v", "2",
                        str(image)], check=True)
        (frames / "frames.json").write_text(json.dumps(
            {"video": "v.mp4", "frames": [{"file": "01 slide.jpg", "start": 0, "end": 5}]}),
            encoding="utf-8")
        before = image.read_bytes()
        data = write_pdf(self.folder, "Week 1").read_bytes()
        self.assertIn(b"/Width 1280", data)
        self.assertLess(len(data), len(before) / 2)
        self.assertEqual(image.read_bytes(), before)


class PipelinePdfTests(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.log: list[str] = []

    def run_queue(self, names, save_pdf=True):
        def whisper(command, on_log):
            media = Path(command[command.index("--transcribe") + 1])
            out = Path(command[command.index("--output_dir") + 1])
            (out / f"{media.stem}.txt").write_text("Hi.", encoding="utf-8")
            (out / f"{media.stem}.srt").write_text(SRT, encoding="utf-8")

        items = []
        for name in names:
            media = self.root / f"{name}.mp4"
            media.write_bytes(b"media")
            items.append(BatchItem(file_url(media)))
        template = PipelineOptions(url="", filename="", save_directory=self.root / "out",
                                   save_pdf=save_pdf)
        with patch.object(PipelineRunner, "_run_command", side_effect=whisper):
            return PipelineRunner().run_batch(
                items, template, on_log=self.log.append,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

    def test_each_video_gets_a_pdf_when_asked(self) -> None:
        with patch("slidelogue.pipeline.write_pdf") as write:
            self.run_queue(["A", "B"])
            self.assertEqual(write.call_count, 2)
            write.reset_mock()
            self.run_queue(["C"], save_pdf=False)
            write.assert_not_called()

    def test_without_a_browser_it_is_said_once_and_the_videos_still_finish(self) -> None:
        with patch.object(notes, "find_browser", return_value=None):
            report = self.run_queue(["A", "B"])
        self.assertEqual(report.done, 2)
        self.assertEqual(sum("was found, so no PDF was made" in line for line in self.log), 1)

    def test_a_skipped_video_gets_a_missing_pdf_but_keeps_an_existing_one(self) -> None:
        with patch("slidelogue.pipeline.write_pdf"):
            self.run_queue(["A"], save_pdf=False)
        with patch("slidelogue.pipeline.write_pdf") as write:
            report = self.run_queue(["A"])
        self.assertEqual(report.skipped, 1)
        write.assert_called_once()

        pdf_path(self.root / "out" / "A", "A").write_bytes(b"%PDF")
        with patch("slidelogue.pipeline.write_pdf") as write:
            self.run_queue(["A"])
        write.assert_not_called()
