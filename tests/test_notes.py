"""Slide notes: lining up Whisper's timed words with the slide images."""

import json
import os
import shutil
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slidelogue import notes
from slidelogue.keyframes import FRAMES_DIRNAME
from slidelogue.notes import (
    Segment,
    Slide,
    build_sections,
    format_time,
    join_text,
    notes_path,
    parse_srt,
    read_slides,
    render_markdown,
    write_notes,
)
from slidelogue.pipeline import BatchItem, PipelineOptions, PipelineRunner, file_url

SRT = """﻿1
00:00:01,000 --> 00:00:04,500
Welcome to the course.

2
00:00:12,000 --> 00:00:15,000
Supply goes up,
demand goes down.

3
01:02:03,250 --> 01:02:05,000
Last words.
"""


def srt(*cues: tuple[float, float, str]) -> str:
    def stamp(seconds: float) -> str:
        ms = round(seconds * 1000)
        return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "\n".join(f"{n}\n{stamp(a)} --> {stamp(b)}\n{text}\n"
                     for n, (a, b, text) in enumerate(cues, 1))


def frames_json(directory: Path, frames: list[dict]) -> None:
    folder = directory / FRAMES_DIRNAME
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "frames.json").write_text(json.dumps({"video": "v.mp4", "frames": frames}),
                                        encoding="utf-8")


class ParseTests(TestCase):
    def test_cues_keep_their_times_and_joined_lines(self) -> None:
        segments = parse_srt(SRT.replace("\n", "\r\n"))
        self.assertEqual([s.text for s in segments],
                         ["Welcome to the course.", "Supply goes up, demand goes down.",
                          "Last words."])
        self.assertEqual((segments[0].start, segments[0].end), (1.0, 4.5))
        self.assertEqual(segments[2].start, 3723.25)

    def test_empty_cues_and_junk_are_skipped(self) -> None:
        text = "1\n00:00:01,000 --> 00:00:02,000\n\n\nnot a cue\n\n" + srt((3, 4, "Kept"))
        self.assertEqual([s.text for s in parse_srt(text)], ["Kept"])

    def test_slides_are_numbered_by_first_appearance(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            frames_json(root, [
                {"file": "02 b.jpg", "start": 30, "end": 60, "shown_again": [[90, 95]]},
                {"file": "01 a.jpg", "start": 0, "end": 30, "hidden_share": 0.2},
                {"file": "broken"},
            ])
            slides = read_slides(root / FRAMES_DIRNAME)
        self.assertEqual([(s.number, s.file) for s in slides], [(1, "01 a.jpg"), (2, "02 b.jpg")])
        self.assertEqual(slides[1].intervals, ((30.0, 60.0), (90.0, 95.0)))
        self.assertEqual(slides[0].hidden_share, 0.2)

    def test_no_index_means_no_slides(self) -> None:
        with TemporaryDirectory() as directory:
            self.assertEqual(read_slides(Path(directory)), [])
            (Path(directory) / "frames.json").write_text("{not json", encoding="utf-8")
            self.assertEqual(read_slides(Path(directory)), [])


class SectionTests(TestCase):
    a = Slide(1, "01.jpg", ((10.0, 40.0), (100.0, 120.0)))
    b = Slide(2, "02.jpg", ((40.0, 100.0),))

    def test_words_follow_the_slide_on_screen_and_repeats_get_their_own_stretch(self) -> None:
        segments = [Segment(2, 5, "intro"), Segment(12, 20, "on a"), Segment(38, 44, "edge"),
                    Segment(50, 60, "on b"), Segment(105, 110, "back on a"),
                    Segment(130, 140, "after the end")]

        sections = build_sections(segments, [self.a, self.b])

        self.assertEqual([(s.slide.number if s.slide else None, s.repeat,
                           [x.text for x in s.segments]) for s in sections], [
            (None, False, ["intro"]),
            (1, False, ["on a"]),
            # Its middle (41s) is past the change, so it goes with the new slide.
            (2, False, ["edge", "on b"]),
            # Still the last slide shown after its recorded end.
            (1, True, ["back on a", "after the end"]),
        ])
        self.assertEqual((sections[0].start, sections[0].end), (2, 5))
        self.assertEqual(sections[-1].end, 140)

    def test_a_silent_slide_is_kept_and_no_empty_opening(self) -> None:
        sections = build_sections([Segment(50, 60, "on b")], [self.a, self.b])
        self.assertEqual([(s.slide.number, [x.text for x in s.segments]) for s in sections],
                         [(1, []), (2, ["on b"]), (1, [])])

    def test_without_slides_the_talk_is_cut_into_timed_stretches(self) -> None:
        segments = [Segment(t, t + 5, f"at {t}") for t in (0, 100, 299, 301, 700)]
        sections = build_sections(segments, [])
        self.assertEqual([[x.text for x in s.segments] for s in sections],
                         [["at 0", "at 100", "at 299"], ["at 301"], ["at 700"]])
        self.assertTrue(all(s.slide is None for s in sections))


class RenderTests(TestCase):
    def test_times(self) -> None:
        self.assertEqual(format_time(65.9), "01:05")
        self.assertEqual(format_time(3723), "1:02:03")

    def test_spaces_only_between_words_of_spaced_scripts(self) -> None:
        self.assertEqual(join_text(["今天讲供给。", "然后讲需求。"]), "今天讲供给。然后讲需求。")
        self.assertEqual(join_text(["Supply.", "Demand."]), "Supply. Demand.")
        self.assertEqual(join_text(["讲 DNA", "结构"]), "讲 DNA 结构")

    def test_markdown_shows_each_slide_then_its_words(self) -> None:
        slide = Slide(1, "01 00m10s-00m40s.jpg", ((10.0, 40.0),), hidden_share=0.3)
        sections = build_sections(
            [Segment(2, 5, "Hello."), Segment(12, 20, "First point."),
             Segment(80, 85, "A minute later.")], [slide])

        text = render_markdown("Week 1", sections)

        self.assertTrue(text.startswith("# Week 1\n"))
        self.assertIn("## Before the first slide · 00:02–00:05", text)
        self.assertIn("## Slide 1 · 00:10–01:25", text)
        # Spaces in the file name are encoded so every Markdown viewer finds it.
        self.assertIn("![Slide 1](frames/01%2000m10s-00m40s.jpg)", text)
        self.assertIn("never uncovered", text)
        self.assertIn("`00:12` First point.", text)
        # More than a minute after the paragraph began: a new paragraph.
        self.assertIn("`01:20` A minute later.", text)

    def test_markdown_without_slides_uses_time_headings(self) -> None:
        text = render_markdown("Talk", build_sections([Segment(0, 3, "Hi.")], []))
        self.assertIn("## Part 1 · 00:00–00:03", text)
        self.assertNotIn("slide", text.lower())


class WriteTests(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name) / "L01"
        self.folder.mkdir()

    def test_the_frames_folder_name_matches_the_keyframes_module(self) -> None:
        self.assertEqual(notes.FRAMES_DIRNAME, FRAMES_DIRNAME)

    def test_notes_are_written_beside_the_transcript(self) -> None:
        (self.folder / "L01.srt").write_text(srt((1, 3, "Hello.")), encoding="utf-8")
        frames_json(self.folder, [{"file": "01 a.jpg", "start": 0, "end": 10}])

        path = write_notes(self.folder, "L01")

        self.assertEqual(path, notes_path(self.folder, "L01"))
        self.assertEqual(path.name, "L01.notes.md")
        self.assertIn("Hello.", path.read_text(encoding="utf-8"))
        self.assertFalse(any(p.suffix == ".tmp" for p in self.folder.iterdir()))

    def test_no_subtitles_no_notes(self) -> None:
        self.assertIsNone(write_notes(self.folder, "L01"))
        self.assertFalse(notes_path(self.folder, "L01").exists())


class NotesEditedTests(TestCase):
    """Telling the user's work from what write_notes wrote, without the slides
    it was written with."""

    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.path = notes_path(self.folder, "L")

    def write(self, cues, slides) -> str:
        (self.folder / "L.srt").write_text(srt(*cues), encoding="utf-8")
        frames_json(self.folder, slides)
        write_notes(self.folder, "L")
        shutil.rmtree(self.folder / "frames")  # the slides are gone since
        return self.path.read_text(encoding="utf-8")

    def test_untouched_notes_are_recognised_whatever_the_slides_were(self) -> None:
        random = Random(0)
        for _ in range(300):
            time, cues = 0.0, []
            for number in range(random.randint(1, 40)):
                time += random.choice((0, 0, 0.4, 3, 30))
                length = random.uniform(0.5, 20)
                cues.append((time, time + length, random.choice(("Yes.", f"Point {number}.", "讲义"))))
                time += length
            slides, begin = [], random.uniform(0, 20)
            while begin < time and len(slides) < 12:
                end = begin + random.uniform(2, 60)
                slides.append({"file": f"{len(slides) + 1:02d} 00m01s-10m02s.jpg", "start": round(begin, 1),
                               "end": round(end, 1), "hidden_share": random.choice((0, 0.2)),
                               "shown_again": []})
                begin = end + random.choice((0, 0, 1, 5))
                if len(slides) > 2 and random.random() < 0.3:
                    slides[random.randrange(len(slides))]["shown_again"].append(
                        [round(begin, 1), round(begin + 5, 1)])
                    begin += 5
            written = self.write(cues, slides)
            self.assertFalse(notes.notes_edited(self.folder, "L"), written)

    def test_every_kind_of_edit_is_seen(self) -> None:
        original = self.write(
            [(1, 3, "One."), (4, 6, "Two."), (12, 14, "Three."), (15, 17, "Four."), (80, 82, "Five.")],
            [{"file": "01 00m00s-00m10s.jpg", "start": 0, "end": 10},
             {"file": "02 00m10s-01m30s.jpg", "start": 10, "end": 90},
             {"file": "03 01m30s-01m39s.jpg", "start": 90, "end": 99}])
        self.assertFalse(notes.notes_edited(self.folder, "L"))
        intro = next(line for line in original.splitlines() if line.startswith("> "))
        second = original[original.index("## Slide 2"):original.index("## Slide 3")]
        edits = {
            "summary in the intro": original.replace(intro, "> My summary."),
            "added to the intro": original.replace(intro, intro + " Mine."),
            "a paragraph split": original.replace("One. Two.", "One.\n\nTwo."),
            "a line broken": original.replace("One. Two.", "One.\nTwo."),
            "a sentence moved to another slide": original.replace("One. Two.", "One.").replace(
                "`00:12` Three.", "`00:04` Two. Three."),
            "a slide taken out": original.replace(second, ""),
            "only the picture taken out": original.replace(
                "![Slide 2](frames/02%2000m10s-01m30s.jpg)\n\n", ""),
            "paragraphs joined": original.replace("Four.\n\n`01:20` Five.", "Four. Five."),
            "another picture": original.replace("01%2000m00s-00m10s.jpg", "my-crop.png"),
            "a word corrected": original.replace("Three", "Tree"),
            "a heading": original.replace("## Slide 2", "## Limits: slide 2"),
            "a remark": original + "\nMine.\n",
            "emptied": "",
        }
        for what, text in edits.items():
            with self.subTest(what):
                self.assertNotEqual(text, original)
                self.path.write_text(text, encoding="utf-8")
                self.assertTrue(notes.notes_edited(self.folder, "L"))


class PipelineNotesTests(TestCase):
    """Notes in a real queue run, with Whisper and slide images stubbed out."""

    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.lecture = self.root / "Lecture.mp4"
        self.lecture.write_bytes(b"media")
        self.folder = self.root / "out" / "Lecture"

    def run_queue(self, save_slides=False, slides=None, save_pdf=False, during=lambda: None):
        def whisper(command, on_log):
            out = Path(command[command.index("--output_dir") + 1])
            (out / "Lecture.txt").write_text("Hello.", encoding="utf-8")
            (out / "Lecture.srt").write_text(srt((1, 3, "Hello.")), encoding="utf-8")

        def save(video, on_log, on_stage, frames_directory=None, presenter=False):
            during()
            frames_json(frames_directory.parent, slides or [])

        template = PipelineOptions(url="", filename="", save_directory=self.root / "out",
                                   save_slides=save_slides, save_pdf=save_pdf)
        with patch.object(PipelineRunner, "_run_command", side_effect=whisper), \
                patch.object(PipelineRunner, "_save_slides", side_effect=save):
            return PipelineRunner().run_batch(
                [BatchItem(file_url(self.lecture))], template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

    def notes_text(self) -> str:
        return notes_path(self.folder, "Lecture").read_text(encoding="utf-8")

    def test_a_transcribed_video_gets_notes_with_its_slides(self) -> None:
        self.run_queue(save_slides=True, slides=[{"file": "01 a.jpg", "start": 0, "end": 9}])
        self.assertIn("![Slide 1](frames/01%20a.jpg)", self.notes_text())

    def test_skipping_leaves_edited_notes_alone(self) -> None:
        self.run_queue()
        notes_path(self.folder, "Lecture").write_text("my edits", encoding="utf-8")

        report = self.run_queue()

        self.assertEqual(report.skipped, 1)
        self.assertEqual(self.notes_text(), "my edits")

    def test_a_skipped_video_without_notes_gets_them(self) -> None:
        self.run_queue()
        notes_path(self.folder, "Lecture").unlink()

        self.run_queue()

        self.assertIn("Hello.", self.notes_text())

    def test_new_slide_images_for_a_skipped_video_refresh_its_notes(self) -> None:
        self.run_queue()
        self.assertNotIn("Slide 1", self.notes_text())

        # Windows dates a file to the clock's tick (about 16 ms): within one, the
        # notes and frames.json would be the same age.
        self.later()
        self.run_queue(save_slides=True, slides=[{"file": "01 a.jpg", "start": 0, "end": 9}])

        self.assertIn("Slide 1", self.notes_text())

    SLIDES = [{"file": "01 00m00s-00m09s.jpg", "start": 0, "end": 9}]

    def later(self) -> None:
        """Images take a while: the notes are older than they are."""
        path = notes_path(self.folder, "Lecture")
        os.utime(path, (path.stat().st_atime, path.stat().st_mtime - 60))

    def test_edited_notes_are_left_alone_when_images_are_made(self) -> None:
        for subtitles in ("kept", "missing", "unreadable"):
            with self.subTest(subtitles):
                self.run_queue()
                if subtitles == "missing":
                    (self.folder / "Lecture.srt").unlink()
                elif subtitles == "unreadable":
                    (self.folder / "Lecture.srt").write_bytes("讲义".encode("gbk"))
                notes_path(self.folder, "Lecture").write_text("my edits", encoding="utf-8")
                self.later()
                report = self.run_queue(save_slides=True, slides=self.SLIDES)
                self.assertEqual(report.skipped, 1)
                self.assertEqual(self.notes_text(), "my edits")
            shutil.rmtree(self.folder)

    def test_notes_edited_while_the_images_are_made_are_left_alone(self) -> None:
        self.run_queue()

        def edit() -> None:
            path = notes_path(self.folder, "Lecture")
            path.write_text(path.read_text(encoding="utf-8") + "\nmine\n", encoding="utf-8")
            self.later()

        self.run_queue(save_slides=True, slides=self.SLIDES, during=edit)
        self.assertIn("mine", self.notes_text())

    def test_untouched_notes_follow_images_made_again(self) -> None:
        self.run_queue(save_slides=True, slides=self.SLIDES)
        shutil.rmtree(self.folder / "frames")
        self.later()
        self.run_queue(save_slides=True, slides=[{"file": "01 00m00s-00m08s.jpg", "start": 0, "end": 8}])
        self.assertIn("00m08s", self.notes_text())

    def test_notes_that_could_not_be_written_are_by_the_next_run(self) -> None:
        self.run_queue()
        self.later()
        with patch("slidelogue.pipeline.write_notes", side_effect=PermissionError("open in Word")):
            self.run_queue(save_slides=True, slides=self.SLIDES)
        self.assertNotIn("Slide 1", self.notes_text())
        self.run_queue(save_slides=True, slides=self.SLIDES)
        self.assertIn("Slide 1", self.notes_text())

    def test_a_pdf_older_than_the_slides_is_made_again(self) -> None:
        self.run_queue(save_slides=True, slides=[{"file": "01 a.jpg", "start": 0, "end": 9}])
        pdf = self.folder / "Lecture.notes.pdf"
        pdf.write_bytes(b"pdf")
        for age, expected in ((10, 0), (-10, 1)):
            made = (self.folder / "frames" / "frames.json").stat().st_mtime
            os.utime(pdf, (made + age, made + age))
            with patch.object(PipelineRunner, "_write_pdf") as write:
                self.run_queue(save_slides=True, save_pdf=True)
            self.assertEqual(write.call_count, expected, age)
