"""The course page: every lecture in a folder on one searchable page."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slidelogue import course_site
from slidelogue.course_site import SITE_NAME, find_lectures, render_site, site_path, write_site
from slidelogue.pipeline import BatchItem, PipelineOptions, PipelineRunner, file_url


def srt(text: str) -> str:
    return f"1\n00:00:01,000 --> 00:00:03,000\n{text}\n"


class _Base(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.base = Path(self.directory.name) / "Econ 101"
        self.base.mkdir()

    def lecture(self, name: str, text: str = "Hello.", slide: str | None = None) -> Path:
        folder = self.base / name
        folder.mkdir()
        (folder / f"{name}.srt").write_text(srt(text), encoding="utf-8")
        if slide:
            (folder / "frames").mkdir()
            (folder / "frames" / "frames.json").write_text(json.dumps(
                {"video": "v.mp4", "frames": [{"file": slide, "start": 0, "end": 9}]}),
                encoding="utf-8")
        return folder


class FindTests(_Base):
    def test_lectures_with_subtitles_in_explorer_order(self) -> None:
        for name in ("Lesson 10", "Lesson 2", "Lesson 1"):
            self.lecture(name)
        (self.base / "No subtitles").mkdir()  # a transcript without subtitles
        (self.base / "No subtitles" / "No subtitles.txt").write_text("x", encoding="utf-8")
        (self.base / "stray.txt").write_text("x", encoding="utf-8")

        names = [lecture.name for lecture in find_lectures(self.base)]

        self.assertEqual(names, ["Lesson 1", "Lesson 2", "Lesson 10"])

    def test_a_missing_folder_has_no_lectures(self) -> None:
        self.assertEqual(find_lectures(self.base / "nope"), [])


class RenderTests(_Base):
    def test_each_lecture_is_a_chapter_with_its_slides_linked_from_the_base(self) -> None:
        self.lecture("Week #1 & more", "Supply <b>rises</b>.", slide="01 a.jpg")

        page = render_site("Econ 101", find_lectures(self.base))

        self.assertIn('<a href="#lecture-1">Week #1 &amp; more</a>', page)
        self.assertIn('<article id="lecture-1"><h2>Week #1 &amp; more</h2>', page)
        # The folder name is part of the link, encoded like the file name.
        self.assertIn('src="Week%20%231%20%26%20more/frames/01%20a.jpg"', page)
        self.assertIn('loading="lazy"', page)
        self.assertIn("Supply &lt;b&gt;rises&lt;/b&gt;.", page)
        self.assertIn('id="search"', page)
        self.assertIn("1 lecture.", page)

    def test_the_search_script_filters_lectures_and_counts_hits(self) -> None:
        page = render_site("Course", [])
        self.assertIn('querySelectorAll("article")', page)
        self.assertIn("matching paragraph", page)


class WriteTests(_Base):
    def test_the_page_is_written_into_the_base_folder(self) -> None:
        self.lecture("Lesson 1", "Opportunity cost.")
        path = write_site(self.base)
        self.assertEqual(path, self.base / SITE_NAME)
        text = path.read_text(encoding="utf-8")
        self.assertIn("<title>Econ 101</title>", text)
        self.assertIn("Opportunity cost.", text)
        self.assertFalse((self.base / (SITE_NAME + ".tmp")).exists())

    def test_nothing_is_written_without_lectures(self) -> None:
        self.assertIsNone(write_site(self.base))
        self.assertFalse(site_path(self.base).exists())

    def test_one_unreadable_folder_does_not_cost_the_page(self) -> None:
        self.lecture("Lesson 1")
        self.lecture("Lesson 2")
        real = course_site.load_sections

        def flaky(folder, name):
            if name == "Lesson 1":
                raise PermissionError("denied")
            return real(folder, name)

        with patch.object(course_site, "load_sections", side_effect=flaky):
            lectures = find_lectures(self.base)
        self.assertEqual([lecture.name for lecture in lectures], ["Lesson 2"])


class PipelineSiteTests(_Base):
    def run_queue(self, names):
        def whisper(command, on_log):
            media = Path(command[command.index("--transcribe") + 1])
            out = Path(command[command.index("--output_dir") + 1])
            (out / f"{media.stem}.txt").write_text("Hi.", encoding="utf-8")
            (out / f"{media.stem}.srt").write_text(srt(f"words of {media.stem}"),
                                                   encoding="utf-8")

        items = []
        for name in names:
            media = Path(self.directory.name) / f"{name}.mp4"
            media.write_bytes(b"media")
            items.append(BatchItem(file_url(media)))
        log: list[str] = []
        with patch.object(PipelineRunner, "_run_command", side_effect=whisper):
            PipelineRunner().run_batch(
                items, PipelineOptions(url="", filename="", save_directory=self.base),
                on_log=log.append, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        return log

    def test_a_run_rebuilds_the_page_with_every_lecture_so_far(self) -> None:
        self.run_queue(["Lesson 1"])
        log = self.run_queue(["Lesson 2"])

        text = site_path(self.base).read_text(encoding="utf-8")
        self.assertIn("words of Lesson 1", text)
        self.assertIn("words of Lesson 2", text)
        self.assertTrue(any(line.startswith("Saved course notes:") for line in log))

    def test_a_page_that_cannot_be_written_does_not_fail_the_run(self) -> None:
        with patch("slidelogue.pipeline.write_site", side_effect=PermissionError("denied")):
            log = self.run_queue(["Lesson 1"])
        self.assertTrue((self.base / "Lesson 1" / "Lesson 1.txt").is_file())
        self.assertIn("Course notes page not saved: denied", log)
