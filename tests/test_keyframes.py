import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np

from slidelogue.keyframes import (
    PRESENTER,
    SLIDES,
    KeyframeSettings,
    KeyframesCancelled,
    SlideState,
    clean_up,
    analysis_factor,
    compose,
    extract_keyframes,
    frame_size,
    keep_final_states,
    sample_frames,
    shrink,
    split_states,
    teacher_masks,
    text_mask,
)
from slidelogue.pipeline import (
    BatchItem,
    PipelineOptions,
    PipelineRunner,
    describe_transcription,
    find_video,
    presenter_for,
    slides_missing,
)

from slidelogue.settings import PresenterFolders, same_folder

H, W = 180, 320
BOARD = (45, 48, 46)
SKIN = (205, 160, 135)
SHIRT = (235, 235, 235)  # a white top: nothing about it says "teacher"
SETTINGS = PRESENTER  # most fixtures have a teacher in them


def board() -> np.ndarray:
    frame = np.zeros((H, W, 3), np.uint8)
    frame[:] = BOARD
    return frame


def write_line(frame: np.ndarray, row: int, start: int = 10, length: int = 120) -> None:
    """A line of 'letters': thin bright strokes with gaps, like text."""
    for x in range(start, start + length, 6):
        frame[row:row + 10, x:x + 2] = (230, 230, 255)


def add_teacher(frame: np.ndarray, x: int) -> None:
    """A face and a white top standing on the bottom edge around column x."""
    frame[40:65, x - 9:x + 9] = SKIN
    frame[65:, x - 30:x + 30] = SHIRT


def state(frames: list[np.ndarray], start: float, end: float) -> SlideState:
    masks = [teacher_masks(frame) for frame in frames]
    result = SlideState(start, end, list(frames), [m[0] for m in masks], [m[1] for m in masks])
    compose(result, SETTINGS)
    return result


class TextMaskTests(TestCase):
    def test_strokes_count_but_a_filled_box_counts_only_by_its_edges(self) -> None:
        frame = board()
        write_line(frame, 20)
        frame[100:150, 100:250] = (20, 90, 220)  # a solid blue box, no words
        found = text_mask(frame, SETTINGS)
        self.assertGreater(found[20:30, 10:130].sum(), 100)
        self.assertEqual(found[110:140, 110:240].sum(), 0)

    def test_the_border_of_a_light_picture_is_no_lettering(self) -> None:
        light = np.full((H, W, 3), 245, np.uint8)
        for settings in (SETTINGS, SLIDES):
            self.assertEqual(text_mask(light, settings).sum(), 0)


class TeacherMaskTests(TestCase):
    def test_covers_a_teacher_in_white_from_the_face_down(self) -> None:
        frame = board()
        add_teacher(frame, 240)
        generous, _ = teacher_masks(frame)
        self.assertTrue(generous[70:, 215:265].all())   # the white top
        self.assertTrue(generous[30:40, 235:245].all())  # above the face: hair
        self.assertFalse(generous[:, :120].any())        # the slide to their left


class ComposeTests(TestCase):
    def test_text_the_teacher_stood_in_front_of_comes_back(self) -> None:
        frames = []
        for x in (90, 90, 250, 250):  # in front of the line, then out of the way
            frame = board()
            write_line(frame, 120, start=60, length=60)
            add_teacher(frame, x)
            frames.append(frame)
        rebuilt = state(frames, 0, 4)
        expected = board()
        write_line(expected, 120, start=60, length=60)
        self.assertTrue(np.array_equal(rebuilt.image[115:135, 55:125],
                                       expected[115:135, 55:125]))


class KeepFinalStatesTests(TestCase):
    def slide(self, lines: int) -> np.ndarray:
        frame = board()
        for number in range(lines):
            write_line(frame, 20 + 25 * number)
        return frame

    def test_a_build_up_is_kept_once_complete(self) -> None:
        kept = keep_final_states(
            [state([self.slide(1)] * 3, 0, 3), state([self.slide(2)] * 3, 3, 6)], SETTINGS
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0].start, kept[0].end), (0, 6))

    def test_returning_to_a_slide_is_folded_into_its_first_appearance(self) -> None:
        other = board()
        write_line(other, 140, start=150)
        kept = keep_final_states(
            [
                state([self.slide(2)] * 3, 0, 3),
                state([other] * 3, 3, 6),
                state([self.slide(2)] * 3, 6, 9),
            ],
            SETTINGS,
        )
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0].shown_again, [(6, 9)])

    def behind(self, teacher: int, row: int, start: int, background=BOARD) -> np.ndarray:
        """A slide with one line, and the teacher standing at `teacher`."""
        frame = board()
        frame[:] = background
        write_line(frame, row, start=start, length=60)
        add_teacher(frame, teacher)
        return frame

    def test_text_only_where_another_slide_was_hidden_is_no_repeat_of_it(self) -> None:
        # As with a webcam picture in one corner, then in the other: the second
        # slide's only line is where the first one never showed anything.
        first = self.behind(teacher=60, row=30, start=200)
        between = self.slide(3)
        second = self.behind(teacher=260, row=100, start=20)
        kept = keep_final_states(
            [state([first] * 3, 0, 3), state([between] * 3, 3, 6), state([second] * 3, 6, 9)],
            SETTINGS,
        )
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept[0].shown_again, [])

    def test_next_to_each_other_a_different_picture_is_a_different_slide(self) -> None:
        first = self.behind(teacher=60, row=30, start=200)
        second = self.behind(teacher=260, row=100, start=20, background=(200, 200, 200))
        kept = keep_final_states(
            [state([first] * 3, 0, 3), state([second] * 3, 3, 6)], SETTINGS)
        self.assertEqual(len(kept), 2)

    def test_a_blank_slide_that_lines_are_added_to_is_kept_once(self) -> None:
        kept = keep_final_states(
            [state([board()] * 3, 0, 3), state([self.slide(2)] * 3, 3, 6)], SETTINGS)
        self.assertEqual(len(kept), 1)
        self.assertEqual((kept[0].start, kept[0].end), (0, 6))

    def test_a_box_added_to_a_blank_slide_is_a_build_up(self) -> None:
        boxed = board()
        boxed[60:130, 40:200] = (20, 90, 220)  # a picture or a filled box: no lettering
        kept = keep_final_states(
            [state([board()] * 3, 0, 3), state([boxed] * 3, 3, 6)], SETTINGS)
        self.assertEqual(len(kept), 1)

    def test_a_slide_the_teacher_hid_in_both_states_is_still_one_slide(self) -> None:
        # The teacher standing in a different place each time leaves little to compare.
        first, second = self.slide(1), self.slide(2)
        add_teacher(first, 70)   # in front of almost all of the first line
        add_teacher(second, 250)
        kept = keep_final_states(
            [state([first] * 3, 0, 3), state([second] * 3, 3, 6)], SETTINGS)
        self.assertEqual(len(kept), 1)

    def line_at(self, start: int, teacher: int) -> np.ndarray:
        frame = board()
        write_line(frame, 30, start=start)
        add_teacher(frame, teacher)
        return frame

    def test_going_back_to_a_slide_the_teacher_hides_is_no_part_of_the_one_before(self) -> None:
        first = state([self.line_at(10, teacher=260)] * 3, 0, 3)
        other = state([self.line_at(180, teacher=60)] * 3, 3, 6)
        again = state([self.line_at(10, teacher=70)] * 3, 6, 9)  # little of it shows
        kept = keep_final_states([first, other, again], SETTINGS)
        self.assertEqual([(k.start, k.end) for k in kept], [(0, 3), (3, 6)])
        self.assertEqual(kept[0].shown_again, [(6, 9)])
        self.assertFalse(kept[1].text[:, :40].any())  # lent none of the first slide

    def test_going_back_after_another_picture_is_still_a_repeat(self) -> None:
        room = np.random.default_rng(0).integers(0, 255, (H // 8 + 1, W // 8 + 1, 3))
        room = np.repeat(np.repeat(room.astype(np.uint8), 8, 0), 8, 1)[:H, :W].copy()
        add_teacher(room, 160)  # the room behind them, filling the picture
        kept = keep_final_states([
            state([self.line_at(10, teacher=260)] * 3, 0, 3),
            state([room] * 3, 3, 6),
            state([self.line_at(10, teacher=70)] * 3, 6, 9),
        ], SETTINGS)
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0].shown_again, [(6, 9)])

    def test_a_slide_spans_no_other_slide_shown_in_between(self) -> None:
        boxed = board()
        boxed[100:140, 200:260] = (20, 90, 220)
        kept = keep_final_states([
            state([self.slide(1)] * 3, 0, 3),
            state([boxed] * 3, 3, 6),
            state([self.slide(1)] * 3, 6, 9),
            state([board()] * 3, 9, 12),
        ], SETTINGS)
        self.assertEqual(kept[0].shown_again, [(6, 9)])
        self.assertTrue(all(k.end <= 6 or k.start >= 9 for k in kept[1:]))

    def test_a_build_up_after_going_back_keeps_its_place(self) -> None:
        kept = keep_final_states([
            state([self.slide(1)] * 3, 0, 3),
            state([self.line_at(180, teacher=300)] * 3, 3, 6),
            state([self.slide(1)] * 3, 6, 9),
            state([self.slide(2)] * 3, 9, 12),
        ], SETTINGS)
        self.assertEqual([(k.start, k.end) for k in kept], [(0, 3), (3, 6)])
        self.assertEqual(kept[0].shown_again, [(6, 9), (9, 12)])

    def test_a_cross_fade_is_not_a_slide(self) -> None:
        kept = keep_final_states(
            [state([self.slide(1)] * 3, 0, 3), state([board()], 3, 4)], SETTINGS
        )
        self.assertEqual(len(kept), 1)


class FakeFfmpeg:
    """Stands in for the ffmpeg process that streams raw frames."""

    def __init__(self, frames: list[np.ndarray], returncode: int = 0, errors: bytes = b"") -> None:
        self.data = b"".join(frame.tobytes() for frame in frames)
        self.returncode = returncode
        self.errors = errors
        self.killed = False

    def __call__(self, command, stdout=None, stderr=None, **kwargs) -> "FakeFfmpeg":
        self.stdout = io.BytesIO(self.data)
        if stderr is not None and self.errors:
            stderr.write(self.errors)
        return self

    def kill(self) -> None:
        self.killed = True

    def wait(self) -> int:
        return self.returncode


class FrameReadingTests(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        self.video = self.folder / "lesson.mp4"
        self.video.write_bytes(b"")
        self.settings = KeyframeSettings(width=W)
        self.length: float | None = None  # what the file's header claims
        probe = patch("slidelogue.keyframes._probe_video",
                      side_effect=lambda video: (W, H, self.length))
        probe.start()
        self.addCleanup(probe.stop)

    def claimed_length(self, seconds: float) -> None:
        self.length = seconds

    def slides(self, count: int) -> list[np.ndarray]:
        frame = board()
        write_line(frame, 20)
        return [frame] * count

    def run_ffmpeg(self, fake: FakeFfmpeg):
        return patch("slidelogue.keyframes.subprocess.Popen", fake)

    def test_ffmpeg_failing_partway_is_an_error_not_a_short_video(self) -> None:
        fake = FakeFfmpeg(self.slides(2), returncode=1, errors=b"moov atom not found\nbroken\n")
        read = []
        with self.run_ffmpeg(fake), self.assertRaises(RuntimeError) as caught:
            for seconds, _frame in sample_frames(self.video, self.settings):
                read.append(seconds)
        self.assertEqual(read, [0.0, 1.0])
        self.assertIn("exit code 1", str(caught.exception))
        self.assertIn("broken", str(caught.exception))

    def test_a_cut_short_file_is_an_error_even_when_ffmpeg_exits_cleanly(self) -> None:
        # A truncated mp4 whose header still says 20 minutes: ffmpeg logs
        # "partial file" and exits 0 after the part that is there.
        self.claimed_length(1200)
        fake = FakeFfmpeg(self.slides(10), errors=b"stream 0, offset 0xeaa9: partial file\n")
        with self.run_ffmpeg(fake), self.assertRaises(RuntimeError) as caught:
            list(sample_frames(self.video, self.settings))
        self.assertIn("00m10s of 20m00s", str(caught.exception))
        self.assertIn("partial file", str(caught.exception))

    def test_ending_close_to_the_claimed_length_is_fine(self) -> None:
        self.claimed_length(11.6)
        with self.run_ffmpeg(FakeFfmpeg(self.slides(10))):
            self.assertEqual(len(list(sample_frames(self.video, self.settings))), 10)

    def test_no_frames_at_all_is_an_error(self) -> None:
        with self.run_ffmpeg(FakeFfmpeg([])), self.assertRaises(RuntimeError) as caught:
            list(sample_frames(self.video, self.settings))
        self.assertIn("no frames", str(caught.exception))

    def existing_set(self) -> Path:
        target = self.folder / "frames"
        target.mkdir()
        (target / "01 00m00s-00m10s.jpg").write_bytes(b"old image")
        (target / "frames.json").write_text('{"old": true}', encoding="utf-8")
        return target

    def test_a_failed_run_leaves_the_earlier_set_alone(self) -> None:
        target = self.existing_set()
        with self.run_ffmpeg(FakeFfmpeg(self.slides(2), returncode=1)), \
                self.assertRaises(RuntimeError):
            extract_keyframes(self.video, settings=self.settings)
        self.assertEqual((target / "01 00m00s-00m10s.jpg").read_bytes(), b"old image")
        self.assertEqual((target / "frames.json").read_text(encoding="utf-8"), '{"old": true}')

    def test_images_that_cannot_be_saved_leave_the_earlier_set_alone(self) -> None:
        target = self.existing_set()
        saved = []

        def disk_full_on_the_second(image: np.ndarray, path: Path) -> None:
            if saved:
                raise OSError("disk full")
            path.write_bytes(b"new image")
            saved.append(path)

        other = self.slides(1)[0].copy()
        write_line(other, 60, start=13)
        other[20:30] = BOARD
        with self.run_ffmpeg(FakeFfmpeg(self.slides(4) + [other] * 4)), \
                patch("slidelogue.keyframes._save_jpeg", side_effect=disk_full_on_the_second), \
                self.assertRaises(OSError):
            extract_keyframes(self.video, settings=self.settings)
        self.assertEqual(len(saved), 1)
        self.assertEqual((target / "01 00m00s-00m10s.jpg").read_bytes(), b"old image")
        self.assertEqual((target / "frames.json").read_text(encoding="utf-8"), '{"old": true}')
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["frames", "lesson.mp4"])

    def save_new(self):
        return patch("slidelogue.keyframes._save_jpeg",
                     side_effect=lambda image, path: path.write_bytes(b"new"))

    def test_an_old_image_that_cannot_be_moved_leaves_the_whole_set_alone(self) -> None:
        target = self.existing_set()
        (target / "02 00m10s-00m20s.jpg").write_bytes(b"old two")
        before = {path.name: path.read_bytes() for path in target.iterdir()}
        replace = Path.replace

        def locked(path: Path, goes_to: Path) -> Path:
            if path.name.startswith("02"):
                raise PermissionError(32, "open in another program")
            return replace(path, goes_to)

        with self.run_ffmpeg(FakeFfmpeg(self.slides(4))), self.save_new(), \
                patch.object(Path, "replace", locked), self.assertRaises(PermissionError):
            extract_keyframes(self.video, settings=self.settings)
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, before)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["frames", "lesson.mp4"])

    def test_stopping_while_the_set_is_replaced_puts_it_back(self) -> None:
        target = self.existing_set()
        (target / "02 00m10s-00m20s.jpg").write_bytes(b"old two")
        before = {path.name: path.read_bytes() for path in target.iterdir()}
        replace = Path.replace
        calls = []

        def stopped(path: Path, goes_to: Path) -> Path:
            calls.append(path)
            if len(calls) == 3:
                raise KeyboardInterrupt
            return replace(path, goes_to)

        with self.run_ffmpeg(FakeFfmpeg(self.slides(4))), self.save_new(), \
                patch.object(Path, "replace", stopped), self.assertRaises(KeyboardInterrupt):
            extract_keyframes(self.video, settings=self.settings)
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, before)

    def test_old_images_that_cannot_be_put_back_are_not_deleted(self) -> None:
        self.existing_set()
        replace = Path.replace
        calls = []

        def drive_gone(path: Path, goes_to: Path) -> Path:
            calls.append(path)
            if len(calls) > 2:
                raise OSError("drive gone")
            return replace(path, goes_to)

        with self.run_ffmpeg(FakeFfmpeg(self.slides(4))), self.save_new(), \
                patch.object(Path, "replace", drive_gone), self.assertRaises(OSError):
            extract_keyframes(self.video, settings=self.settings)
        self.assertEqual([p.read_bytes() for p in self.folder.rglob("01 00m00s-00m10s.jpg")],
                         [b"old image"])

    def killed_after(self, moves: int) -> None:
        """As when the window is closed or the computer goes off: nothing after
        that many files were moved, not even the tidying up."""
        replace, calls = Path.replace, []

        def move(path: Path, goes_to: Path) -> Path:
            if len(calls) >= moves:
                raise KeyboardInterrupt
            calls.append(path)
            return replace(path, goes_to)

        with self.run_ffmpeg(FakeFfmpeg(self.slides(10))), self.save_new(), \
                patch.object(Path, "replace", move), \
                patch("slidelogue.keyframes.shutil.rmtree"), \
                self.assertRaises(KeyboardInterrupt):
            extract_keyframes(self.video, settings=self.settings)

    def test_a_run_killed_halfway_leaves_nothing_behind_for_the_next(self) -> None:
        # Two old files go out, then the new image and its index come in.
        for moves in range(4):
            target = self.existing_set()
            before = {path.name: path.read_bytes() for path in target.iterdir()}
            self.killed_after(moves)
            self.assertEqual(len(list(self.folder.glob(".frames-*"))), 1)
            clean_up(target)
            self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, before)
            self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                             ["frames", "lesson.mp4"])
            shutil.rmtree(target)

    def test_an_old_image_that_could_not_go_back_goes_back_later(self) -> None:
        target = self.existing_set()
        (target / "frames.json").write_text(
            '{"frames": [{"file": "01 00m00s-00m10s.jpg"}]}', encoding="utf-8")
        aside = self.folder / ".frames-0123abcd" / "replaced"
        aside.mkdir(parents=True)
        (target / "01 00m00s-00m10s.jpg").replace(aside / "01 00m00s-00m10s.jpg")
        clean_up(target)
        self.assertEqual((target / "01 00m00s-00m10s.jpg").read_bytes(), b"old image")
        self.assertFalse(aside.parent.exists())

    def test_the_next_run_cleans_up_first(self) -> None:
        (self.folder / ".frames-0123abcd").mkdir()
        (self.folder / ".frames-0123abcd" / "01 00m00s-00m04s.jpg").write_bytes(b"half")
        (self.folder / ".frames-mine").mkdir()
        with self.run_ffmpeg(FakeFfmpeg(self.slides(4))), self.save_new():
            extract_keyframes(self.video, settings=self.settings)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         [".frames-mine", "frames", "lesson.mp4"])

    @skipUnless(sys.platform == "win32", "Windows permissions")
    def test_images_have_the_permissions_of_the_folder(self) -> None:
        def permissions(path: Path) -> str:
            shown = subprocess.run(["icacls", str(path)], capture_output=True, check=True).stdout
            return shown.decode(errors="replace").replace(str(path), "").split("\n\n")[0]

        with self.run_ffmpeg(FakeFfmpeg(self.slides(4))), self.save_new():
            written = extract_keyframes(self.video, settings=self.settings)
        plain = self.folder / "frames" / "plain.txt"
        plain.write_bytes(b"")
        self.assertEqual(permissions(written[0]).split(), permissions(plain).split())
        self.assertEqual(permissions(self.folder / "frames" / "frames.json").split(),
                         permissions(plain).split())

    def test_a_failed_first_run_is_not_marked_done(self) -> None:
        with self.run_ffmpeg(FakeFfmpeg(self.slides(2), returncode=1)), \
                self.assertRaises(RuntimeError):
            extract_keyframes(self.video, settings=self.settings)
        self.assertTrue(slides_missing(self.folder))

    def test_a_cancelled_run_stops_ffmpeg_and_is_not_marked_done(self) -> None:
        target = self.existing_set()
        (target / "frames.json").unlink()
        fake = FakeFfmpeg(self.slides(4))
        with self.run_ffmpeg(fake), self.assertRaises(KeyframesCancelled):
            extract_keyframes(self.video, settings=self.settings, should_stop=lambda: True)
        self.assertTrue(fake.killed)
        self.assertTrue(slides_missing(self.folder))
        self.assertTrue((target / "01 00m00s-00m10s.jpg").is_file())

    def test_a_full_run_replaces_the_set_and_marks_it_done(self) -> None:
        target = self.existing_set()

        def save(image: np.ndarray, path: Path) -> None:
            path.write_bytes(b"new image")

        with self.run_ffmpeg(FakeFfmpeg(self.slides(4))), \
                patch("slidelogue.keyframes._save_jpeg", side_effect=save):
            written = extract_keyframes(self.video, settings=self.settings)
        self.assertEqual([path.name for path in written], ["01 00m00s-00m04s.jpg"])
        self.assertEqual(sorted(path.name for path in target.iterdir()),
                         ["01 00m00s-00m04s.jpg", "frames.json"])
        index = json.loads((target / "frames.json").read_text(encoding="utf-8"))
        self.assertEqual(index["frames"][0]["file"], "01 00m00s-00m04s.jpg")
        self.assertIs(index["presenter"], False)


    def test_a_presenter_state_too_short_to_keep_is_never_rebuilt(self) -> None:
        settings = KeyframeSettings(width=W, presenter=True)
        slide = self.slides(1)[0]
        with self.run_ffmpeg(FakeFfmpeg([slide] * 3 + [board()] + [slide] * 3)), \
                patch("slidelogue.keyframes.compose", wraps=compose) as rebuilt:
            states = list(split_states(self.video, settings))
        self.assertEqual([(s.start, s.end) for s in states], [(0, 3), (4, 7)])
        self.assertEqual(rebuilt.call_count, 2)


class PipelineSlideTests(TestCase):
    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def finished_folder(self, name: str) -> Path:
        folder = self.root / name
        folder.mkdir()
        (folder / f"{name}.txt").write_text("text", encoding="utf-8")
        (folder / f"{name}.mp4").write_bytes(b"")
        return folder

    def test_slides_missing_until_frames_json_is_written(self) -> None:
        folder = self.finished_folder("a")
        self.assertTrue(slides_missing(folder))
        (folder / "frames").mkdir()
        (folder / "frames" / "01 00m00s-00m10s.jpg").write_bytes(b"")
        self.assertTrue(slides_missing(folder))  # images alone: a run cut short
        (folder / "frames" / "frames.json").write_text("{}", encoding="utf-8")
        self.assertFalse(slides_missing(folder))

    def test_find_video_prefers_the_folder_name(self) -> None:
        folder = self.finished_folder("a")
        (folder / "other.webm").write_bytes(b"")
        self.assertEqual(find_video(folder, "a"), folder / "a.mp4")
        self.assertEqual(find_video(folder, "missing"), folder / "a.mp4")

    def test_skipped_videos_get_slides_when_they_have_none(self) -> None:
        self.finished_folder("a")
        template = PipelineOptions(url="", filename="", save_directory=self.root,
                                   save_slides=True)
        with patch.object(PipelineRunner, "_save_slides") as save:
            report = PipelineRunner().run_batch(
                [BatchItem(url="https://youtu.be/a", name="a")], template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        self.assertEqual(report.skipped, 1)
        save.assert_called_once()
        self.assertEqual(save.call_args.args[0], self.root / "a" / "a.mp4")

    def test_skipped_videos_are_left_alone_when_slides_are_off(self) -> None:
        self.finished_folder("a")
        template = PipelineOptions(url="", filename="", save_directory=self.root)
        with patch.object(PipelineRunner, "_save_slides") as save:
            PipelineRunner().run_batch(
                [BatchItem(url="https://youtu.be/a", name="a")], template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        save.assert_not_called()

    def test_the_presenter_choice_picks_the_settings(self) -> None:
        for presenter, expected in ((False, SLIDES), (True, PRESENTER)):
            with patch("slidelogue.keyframes.extract_keyframes") as extract:
                PipelineRunner()._save_slides(
                    self.root / "a.mp4", lambda line: None, lambda stage, percent: None,
                    self.root / "frames", presenter=presenter,
                )
            self.assertIs(extract.call_args.kwargs["settings"], expected)

    def test_skipped_videos_get_slides_the_chosen_way(self) -> None:
        self.finished_folder("a")
        template = PipelineOptions(url="", filename="", save_directory=self.root,
                                   save_slides=True, slides_presenter=True)
        with patch.object(PipelineRunner, "_save_slides") as save:
            PipelineRunner().run_batch(
                [BatchItem(url="https://youtu.be/a", name="a")], template,
                on_log=lambda line: None, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        self.assertTrue(save.call_args.kwargs["presenter"])

    def rerun(self, made: object, **options) -> tuple[bool, list[str]]:
        """Run again over a finished folder whose frames.json says `made`."""
        folder = self.finished_folder("a")
        (folder / "frames").mkdir()
        index = {"frames": []} | ({} if made is None else {"presenter": made})
        (folder / "frames" / "frames.json").write_text(json.dumps(index), encoding="utf-8")
        template = PipelineOptions(url="", filename="", save_directory=self.root,
                                   save_slides=True, **options)
        log: list[str] = []
        with patch.object(PipelineRunner, "_save_slides") as save:
            PipelineRunner().run_batch(
                [BatchItem(url="https://youtu.be/a", name="a")], template,
                on_log=log.append, on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )
        return save.called, log

    def test_finished_images_are_kept_and_the_other_way_is_pointed_out(self) -> None:
        for made, chosen, said in ((False, True, True), (True, False, True),
                                   (True, True, False), (None, False, False)):
            with self.subTest(made=made, chosen=chosen):
                saved, log = self.rerun(made, slides_presenter=chosen)
                self.assertFalse(saved)
                self.assertEqual(any("delete the frames folder" in line for line in log), said)
            shutil.rmtree(self.root / "a")

    def test_log_line_names_language_and_prompt(self) -> None:
        options = PipelineOptions(url="", filename="", save_directory=self.root,
                                  model="turbo", language="Chinese",
                                  initial_prompt="Keep the terms.")
        line = describe_transcription(options)
        self.assertIn("turbo", line)
        self.assertIn("Chinese", line)
        self.assertIn("Keep the terms.", line)


class FrameSizeTests(TestCase):
    def test_images_are_saved_as_large_as_the_video_up_to_the_cap(self) -> None:
        self.assertEqual(frame_size(1920, 1080, SLIDES), (1920, 1080))
        self.assertEqual(frame_size(1280, 720, SLIDES), (1280, 720))
        self.assertEqual(frame_size(3840, 2160, SLIDES), (1920, 1080))
        self.assertEqual(frame_size(1920, 1080, PRESENTER), (1280, 720))

    def test_small_videos_are_read_as_they_are(self) -> None:
        self.assertEqual(frame_size(640, 360, PRESENTER), (640, 360))
        self.assertEqual(frame_size(480, 270, SLIDES), (480, 270))

    def test_sizes_between_the_usual_ones_keep_their_resolution(self) -> None:
        for size in ((1278, 720), (960, 540), (854, 480), (1024, 768), (1440, 1080),
                     (1080, 1920), (1600, 900)):
            width, height = frame_size(*size, SLIDES)
            self.assertLessEqual(width, size[0])
            self.assertGreaterEqual(width, size[0] - 4, size)
            self.assertAlmostEqual(height / width, size[1] / size[0], delta=0.005)

    def test_every_width_shrinks_exactly(self) -> None:
        for width in range(200, 4000, 7):
            out, high = frame_size(width, width * 9 // 16, SLIDES)
            factor = analysis_factor(out, SLIDES)
            self.assertEqual((out % factor, high % factor), (0, 0), width)
            self.assertLess(out / factor, 1000)

    def test_shrinking_averages_each_block(self) -> None:
        frame = np.zeros((4, 4, 3), np.uint8)
        frame[0, 0] = 200
        frame[0, 1] = 100
        small = shrink(frame, 2)
        self.assertEqual(small.shape, (2, 2, 3))
        self.assertEqual(small[0, 0, 0], 75)
        self.assertEqual(small[1, 1, 0], 0)


def _tk_available() -> bool:
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


@skipUnless(_tk_available(), "needs a display for Tk")
class PresenterSwitchTests(TestCase):
    """The window's "presenter stands in front" choice reaches the run and is kept."""

    def setUp(self) -> None:
        import tkinter as tk
        from slidelogue import ui
        self.ui = ui
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        # Away from the real settings of whoever runs the tests.
        home = patch.dict("os.environ", {"APPDATA": self.folder.name})
        home.start()
        self.addCleanup(home.stop)
        PresenterFolders({}).choose(self.folder.name, True)
        self.app = self.window({"save_slides_folder": self.folder.name})

    def window(self, settings: dict[str, str]):
        with patch.object(self.ui, "load_settings", return_value=settings), \
                patch.object(self.ui, "save_settings"):
            return self.ui.SlidelogueApp(self.root)

    def saved(self) -> dict[str, str]:
        with patch.object(self.ui, "save_settings") as save:
            self.app._save_settings()
        return save.call_args.args[0]

    def cancel_timers(self) -> None:
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)

    def test_the_saved_choice_is_restored_and_used(self) -> None:
        self.app.directory_var.set(self.folder.name)
        self.assertTrue(self.app.slides_presenter_var.get())
        video = Path(self.folder.name) / "lesson.mp4"
        video.write_bytes(b"")
        self.app.links_text.insert("1.0", str(video))
        self.app.model_var.set("turbo (1.5 GB)")
        with patch.object(self.app, "_selected_model_name", return_value="turbo"):
            _items, template = self.app._validated_batch()
        self.assertTrue(template.slides_presenter)

    def chosen(self, folder: object) -> bool | None:
        return PresenterFolders({}).chosen(str(folder))

    def choose(self, presenter: bool) -> None:
        with patch.object(self.ui, "save_settings"):
            if self.app.slides_presenter_var.get() != presenter:
                self.app.slides_presenter_check.invoke()

    def batch(self):
        video = Path(self.folder.name) / "lesson.mp4"
        video.write_bytes(b"")
        self.app.links_text.delete("1.0", "end")
        self.app.links_text.insert("1.0", str(video))
        with patch.object(self.app, "_selected_model_name", return_value="turbo"):
            return self.app._validated_batch()[1]

    def test_turning_it_off_is_saved(self) -> None:
        self.app.directory_var.set(self.folder.name)
        self.choose(False)
        self.assertIs(self.chosen(self.folder.name), False)

    def test_each_folder_keeps_its_own_choice(self) -> None:
        other = str(Path(self.folder.name) / "other course")
        self.app.directory_var.set(other)
        self.assertFalse(self.app.slides_presenter_var.get())
        # Slide images as well.
        self.assertFalse(self.app.save_slides_var.get())
        with patch.object(self.ui, "save_settings"):
            self.app.save_slides_check.invoke()
        self.app.directory_var.set(self.folder.name)
        with patch.object(self.ui, "save_settings"):
            self.app.save_slides_check.invoke()
        self.assertFalse(self.app.save_slides_var.get())
        self.assertTrue(self.app.slides_presenter_var.get())
        self.app.directory_var.set(other)
        self.assertTrue(self.app.save_slides_var.get())

    def forget(self) -> None:
        (Path(self.folder.name) / "Slidelogue" / "presenter_folders.json").unlink()

    def test_the_slides_folder_in_the_settings_keeps_its_presenter_out_until_chosen(self) -> None:
        self.forget()
        self.app = self.window({"save_slides_folder": self.folder.name})
        self.app.directory_var.set(self.folder.name)
        self.assertTrue(self.app.slides_presenter_var.get())
        self.assertIsNone(self.chosen(self.folder.name))  # a guess, not a choice

    def test_the_choice_is_kept_out_of_the_settings_every_window_rewrites(self) -> None:
        self.assertFalse(any("presenter" in key for key in self.saved()))

    def test_it_is_off_for_a_new_user(self) -> None:
        self.forget()
        self.app = self.window({})
        self.assertFalse(self.app.slides_presenter_var.get())
        self.assertIsNone(self.chosen(self.folder.name))


class PresenterFoldersTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "presenter_folders.json"

    def test_the_slides_folder_in_the_settings_is_kept_once_another_is_chosen(self) -> None:
        folders = PresenterFolders({"save_slides_folder": "course"}, self.path)
        folders.choose("decks", False)
        again = PresenterFolders({}, self.path)
        self.assertEqual((again.default("course"), again.default("decks")), (True, False))
        self.assertIsNone(again.chosen("course"))

    def test_switching_slides_on_does_not_switch_the_presenter_on_next_time(self) -> None:
        PresenterFolders({}, self.path).start()
        later = PresenterFolders({"save_slides_folder": "deck"}, self.path)
        later.start()
        self.assertFalse(later.default("deck"))

    def test_a_file_that_cannot_be_read_is_not_written_over(self) -> None:
        folders = PresenterFolders({}, self.path)
        folders.choose("a", True)
        with patch.object(Path, "read_text", side_effect=PermissionError("locked")):
            folders.choose("b", False)
        self.assertTrue(folders.chosen("a"))

    def test_two_windows_do_not_undo_each_other(self) -> None:
        first, second = PresenterFolders({}, self.path), PresenterFolders({}, self.path)
        first.choose("x", True)
        second.choose("y", False)
        self.assertEqual((first.chosen("x"), first.chosen("y")), (True, False))

    def test_a_folder_is_found_by_another_path_to_it(self) -> None:
        course = self.path.parent / "course"
        course.mkdir()
        PresenterFolders({}, self.path).choose(str(course), True)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(course)
        self.assertTrue(PresenterFolders({}, self.path).chosen(Path(".")))
        os.chdir(here)

    @skipUnless(sys.platform == "win32", "drive letters")
    def test_a_mapped_drive_is_the_share_behind_it_without_asking_the_disk(self) -> None:
        shares = {"Z:": "\\\\nas\\lectures\\", "Y:": "\\\\nas\\lectures\\course\\"}
        with patch("slidelogue.settings._share_behind", side_effect=shares.get), \
                patch("os.path.samefile") as samefile, patch("os.stat") as stat:
            for path in (r"Z:\Course", "Y:\\", "Y:", r"\\NAS\lectures\course"):
                self.assertTrue(same_folder(r"\\nas\lectures\course", path), path)
            for path in (r"Z:\cours", r"D:\course", "Z:\\", r"\\nas\other\course"):
                self.assertFalse(same_folder(r"\\nas\lectures\course", path), path)
            samefile.assert_not_called()
            stat.assert_not_called()

    def test_a_damaged_file_is_ignored(self) -> None:
        for saved in ("{", "[1]", '{"a": "yes"}'):
            self.path.write_text(saved, encoding="utf-8")
            self.assertIsNone(PresenterFolders({"save_slides_folder": "a"}, self.path).chosen("a"))


class PresenterForToolsTests(TestCase):
    """What the command-line tools do when not told."""

    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        home = patch.dict("os.environ", {"APPDATA": str(self.root / "settings")})
        home.start()
        self.addCleanup(home.stop)
        self.course = self.root / "course"
        (self.course / "L1" / "frames").mkdir(parents=True)

    def test_in_order_asked_chosen_done_before_and_off(self) -> None:
        self.assertFalse(presenter_for(self.course, None)[0])
        index = self.course / "L1" / "frames" / "frames.json"
        for saved, expected in (("{}", True), ('{"presenter": true}', True),
                                ('{"presenter": false}', False)):
            index.write_text(saved, encoding="utf-8")
            self.assertEqual(presenter_for(self.course, None)[0], expected, saved)
        PresenterFolders({}).choose(str(self.course), True)
        self.assertTrue(presenter_for(self.course, None)[0])
        self.assertFalse(presenter_for(self.course, False)[0])
        # One lecture that was done its own way is done that way again.
        index.write_text('{"presenter": false}', encoding="utf-8")
        self.assertFalse(presenter_for(self.course, None, self.course / "L1")[0])
