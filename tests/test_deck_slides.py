"""Ordinary slide decks and screen recordings: which frames become slides."""

from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from test_keyframes import H, W, FakeFfmpeg, board, write_line
from slidelogue.deck_slides import DeckSlide, _joined, _Packed, deck_slides
from slidelogue.keyframes import SLIDES, KeyframesCancelled

WHITE = (250, 250, 250)
CORNER = (slice(120, 170), slice(250, 310))


def slide_frame(background: tuple[int, int, int], offset: int, size: tuple[int, int] = (H, W),
                rows: tuple[int, ...] = (20, 60, 100)) -> np.ndarray:
    """A slide of one template: lines of 'words' in the same places. Shifting
    the strokes by `offset` pixels makes the words different."""
    frame = np.zeros((*size, 3), np.uint8)
    frame[:] = background
    for row in rows:
        for x in range(10 + offset, 250, 12):  # letters, not a solid band
            frame[row:row + 10, x:x + 2] = (20, 20, 20) if sum(background) > 384 else (240, 240, 240)
    return frame


def words(seed: int) -> np.ndarray:
    """Like slide_frame, with strokes at irregular places: not the same words
    moved a little, which a shaking camera would give too."""
    frame = np.full((H, W, 3), 250, np.uint8)
    for row in (20, 60, 100):
        for x in np.random.default_rng([seed, row]).choice(np.arange(10, 300, 5), 25, replace=False):
            frame[row:row + 10, x:x + 2] = 20
    return frame


def gradient() -> np.ndarray:
    frame = np.zeros((H, W, 3), np.uint8)
    frame[..., 0] = 40
    frame[..., 1] = np.linspace(60, 200, W)
    frame[..., 2] = np.linspace(220, 90, H)[:, None]
    return frame


def noise(seed: int, height: int, width: int) -> np.ndarray:
    """A picture with something in every part of it, different for each seed."""
    return np.random.default_rng(seed).integers(0, 255, (height, width, 3), dtype=np.uint8)


def with_picture(frame: np.ndarray, where: tuple[slice, slice], seed: int) -> np.ndarray:
    frame = frame.copy()
    down, along = where
    frame[where] = noise(seed, down.stop - down.start, along.stop - along.start)
    return frame


def webcam(frame: np.ndarray, second: int, pose: int,
           where: tuple[slice, slice] = CORNER) -> np.ndarray:
    """Someone who moves when `pose` changes, and is never quite still."""
    frame = with_picture(frame, where, pose)
    shimmer = noise(1000 + second, *frame[where].shape[:2]).astype(np.int16) // 20 - 6
    frame[where] = np.clip(frame[where] + shimmer, 0, 255)
    return frame


def blend(before: np.ndarray, after: np.ndarray, share: float) -> np.ndarray:
    return (before * (1 - share) + after * share).astype(np.uint8)


class DeckSlidesTests(TestCase):
    def setUp(self) -> None:
        self.size = (W, H)
        probe = patch("slidelogue.keyframes._probe_video",
                      side_effect=lambda video: (*self.size, None))
        probe.start()
        self.addCleanup(probe.stop)

    def slides(self, frames: list[np.ndarray], **options) -> list[DeckSlide]:
        settings = replace(SLIDES, width=W)  # the fixtures are W wide
        with patch("slidelogue.keyframes.subprocess.Popen", FakeFfmpeg(frames)):
            return deck_slides(Path("lecture.mp4"), settings, **options)

    def assertShows(self, slide: DeckSlide, frame: np.ndarray) -> None:
        self.assertTrue(np.array_equal(slide.image, frame))

    # Telling slides apart

    def test_slides_of_one_template_with_different_words_stay_apart(self) -> None:
        kept = self.slides([slide_frame(WHITE, 0)] * 4 + [slide_frame(WHITE, 5)] * 4)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 4), (4, 8)])

    def test_a_warm_background_is_not_taken_for_a_teacher(self) -> None:
        dark_red, tan = (123, 44, 44), (210, 180, 140)
        frames = [slide_frame(dark_red, 0)] * 4 + [slide_frame(tan, 5)] * 4 + [slide_frame(dark_red, 8)] * 4
        self.assertEqual(len(self.slides(frames)), 3)

    def test_a_picture_replaced_by_another_is_a_new_slide(self) -> None:
        first = slide_frame(WHITE, 0)
        first[130:170, 20:120] = (30, 120, 200)
        second = first.copy()
        second[130:170, 20:120] = (200, 60, 30)
        self.assertEqual(len(self.slides([first] * 4 + [second] * 4)), 2)

    def test_a_pale_or_dark_picture_replaced_by_another_is_a_new_slide(self) -> None:
        for back, before, after in ((WHITE, (200, 220, 250), (250, 220, 200)),
                                    ((20, 20, 24), (20, 40, 60), (60, 40, 20))):
            first = slide_frame(back, 0, rows=(20,))
            first[60:160, 40:200] = before
            second = first.copy()
            second[60:160, 40:200] = after
            self.assertEqual(len(self.slides([first] * 6 + [second] * 6)), 2, back)

    def test_a_whole_picture_swapped_for_another_is_a_new_slide(self) -> None:
        dark, light = board(), board()
        light[:, :] = (180, 200, 220)  # a photo: no strokes, just a new picture
        self.assertEqual(len(self.slides([dark] * 4 + [light] * 4)), 2)

    def test_slides_shown_for_only_two_seconds_are_kept(self) -> None:
        frames = [frame for offset in range(5) for frame in [slide_frame(WHITE, 2 * offset)] * 2]
        self.assertEqual(len(self.slides(frames)), 5)

    def test_a_number_replaced_by_another_is_a_new_slide(self) -> None:
        def year(number: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0, rows=(20, 60))
            for x in np.random.default_rng(number).choice(np.arange(30, 60, 3), 5, replace=False):
                frame[100:108, x] = 20
            return frame

        years = [year(number) for number in range(3)]
        kept = self.slides([frame for frame in years for _ in range(8)])
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 8), (8, 16), (16, 24)])
        for slide, frame in zip(kept, years):
            self.assertShows(slide, frame)

    def test_a_moving_mouse_pointer_does_not_make_slides(self) -> None:
        rng = np.random.default_rng(1)
        slide = slide_frame(WHITE, 0)
        frames = []
        for _ in range(20):
            frame = slide.copy()
            y, x = int(rng.integers(5, 120)), int(rng.integers(10, 240))
            frame[y:y + 5, x:x + 3] = 130
            frames += [frame] * 3
        # A few more where it stops right on the lettering, not one for every move.
        self.assertLessEqual(len(self.slides(frames)), 5)

    def test_a_page_rubbed_out_and_written_over_bit_by_bit_is_kept(self) -> None:
        def page(marks: int, offset: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0, rows=(10,))
            for mark in range(marks):
                row, x = 40 + 30 * (mark // 20), 12 + offset + 12 * (mark % 20)
                frame[row:row + 8, x:x + 2] = 20
            return frame

        first = [page(marks, 0) for marks in range(60)] + [page(60, 0)] * 20
        rubbed = [page(marks, 0) for marks in range(59, 0, -1)]
        second = [page(marks, 5) for marks in range(60)] + [page(60, 5)] * 20
        kept = self.slides(first + rubbed + second)
        pages = [slide.image for slide in kept]
        for wanted in (page(60, 0), page(60, 5)):
            self.assertTrue(any(np.array_equal(image, wanted) for image in pages))
        self.assertLessEqual(len(kept), 3)

    # Fades

    def test_slides_joined_by_a_fade_are_all_kept_and_clean(self) -> None:
        deck = [slide_frame(WHITE, offset) for offset in (0, 3, 5, 7, 9)]
        for steps in ((0.5,), (0.2,), (0.3, 0.7), (0.25, 0.5, 0.75), (0.2, 0.4, 0.6, 0.8)):
            frames = [deck[0]] * 8
            for before, after in zip(deck, deck[1:]):
                frames += [blend(before, after, share) for share in steps] + [after] * 8
            kept = self.slides(frames)
            self.assertEqual(len(kept), 5, steps)
            for slide, frame in zip(kept, deck):
                self.assertShows(slide, frame)

    def test_slides_leafed_through_quickly_with_fades_are_all_kept(self) -> None:
        deck = [words(seed) for seed in range(6)]
        for steady in (2, 3):
            frames = [deck[0]] * 6
            for before, after in zip(deck, deck[1:]):
                frames += [blend(before, after, 0.5)] + [after] * steady
            kept = self.slides(frames + [deck[-1]] * 4)
            self.assertEqual(len(kept), 6, steady)
            for slide, frame in zip(kept, deck):
                self.assertShows(slide, frame)

    def test_a_line_caught_fading_in_is_not_what_is_saved(self) -> None:
        first = slide_frame(WHITE, 0, rows=(20,))
        second = slide_frame(WHITE, 0, rows=(20, 60, 100))
        other = slide_frame(WHITE, 5)
        faint = [blend(first, second, share) for share in (0.1, 0.2)]
        kept = self.slides([first] * 6 + faint + [other] * 6)
        self.assertEqual(len(kept), 2)
        self.assertShows(kept[0], first)

    # Build-ups

    def test_a_build_up_is_kept_once(self) -> None:
        first = board()
        write_line(first, 20)
        second = first.copy()
        write_line(second, 60)
        kept = self.slides([first] * 4 + [second] * 4)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 8)])
        self.assertShows(kept[0], second)

    def test_a_picture_added_on_empty_space_is_a_build_up(self) -> None:
        first = slide_frame(WHITE, 0)
        second = first.copy()
        second[130:170, 20:120] = (30, 120, 200)  # an illustration appears below the text
        kept = self.slides([first] * 4 + [second] * 4)
        self.assertEqual(len(kept), 1)
        self.assertShows(kept[0], second)

    def test_a_little_text_added_late_is_on_the_saved_image(self) -> None:
        first = slide_frame(WHITE, 0, rows=(20, 60))
        second = slide_frame(WHITE, 0)
        answer = second.copy()
        answer[150:156, 280:282] = 20  # too little to count as a change
        kept = self.slides([first] * 10 + [second] * 5 + [answer] * 60)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 75)])
        self.assertShows(kept[0], answer)

    def test_something_small_added_in_the_last_seconds_is_on_the_saved_image(self) -> None:
        first = slide_frame(WHITE, 0, rows=(20, 60))
        fuller = first.copy()
        fuller[130:150, 100:120] = (190, 215, 250)
        kept = self.slides([first] * 6 + [fuller] * 2 + [slide_frame(WHITE, 5)] * 6)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 8), (8, 14)])
        self.assertShows(kept[0], fuller)

    def test_a_line_caught_flying_in_is_not_what_is_saved(self) -> None:
        first = slide_frame(WHITE, 0, rows=(20,))
        flying, landed = (slide_frame(WHITE, 0, rows=(20, row)) for row in (75, 60))
        kept = self.slides([first] * 6 + [flying] + [landed] * 6)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 13)])
        self.assertShows(kept[0], landed)

    def test_lines_added_on_a_gradient_are_a_build_up(self) -> None:
        first = gradient()
        write_line_dark(first, 20, 30)
        second = first.copy()
        write_line_dark(second, 60, 30)
        self.assertEqual(len(self.slides([first] * 4 + [second] * 4)), 1)

    def test_a_bare_first_slide_is_not_replaced_by_a_later_one(self) -> None:
        bare = np.full((H, W, 3), 250, np.uint8)
        write_line_dark(bare[:, :80], 160, 10)  # a logo
        text = slide_frame(WHITE, 0)
        text[150:] = bare[150:]
        green = slide_frame((40, 120, 60), 3)
        kept = self.slides([bare] * 6 + [green] * 6 + [text] * 6)
        self.assertEqual([s.spans for s in kept], [[(0, 6)], [(6, 12)], [(12, 18)]])
        self.assertShows(kept[0], bare)

    def test_a_short_slide_in_between_keeps_its_place(self) -> None:
        first, short = slide_frame(WHITE, 0), slide_frame(WHITE, 5)
        frames = [webcam(short if 4 <= second < 6 else first, second, (second + 1) // 4)
                  for second in range(26)]
        kept = self.slides(frames)
        self.assertEqual([s.spans for s in kept], [[(0, 3), (7, 26)], [(4, 6)]])

    def test_a_slide_shown_again_is_kept_once_with_both_times(self) -> None:
        first, second = slide_frame(WHITE, 0), slide_frame(WHITE, 5)
        kept = self.slides([first] * 4 + [second] * 4 + [first] * 4)
        self.assertEqual([s.spans for s in kept], [[(0, 4), (8, 12)], [(4, 8)]])

    def test_a_slide_shown_again_with_more_on_it_is_saved_complete(self) -> None:
        first, fuller = slide_frame(WHITE, 0, rows=(20, 60)), slide_frame(WHITE, 0)
        kept = self.slides([first] * 4 + [slide_frame(WHITE, 5)] * 4 + [fuller] * 4)
        self.assertEqual([s.spans for s in kept], [[(0, 4), (8, 12)], [(4, 8)]])
        self.assertShows(kept[0], fuller)

    # Things that move

    def test_a_webcam_picture_does_not_start_new_slides(self) -> None:
        slide = slide_frame(WHITE, 0)
        kept = self.slides([with_picture(slide, CORNER, second) for second in range(10)])
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 10)])

    def test_a_webcam_that_moves_now_and_then_does_not_either(self) -> None:
        slide = slide_frame(WHITE, 0)
        for every in (2, 4, 5, 8):
            kept = self.slides([webcam(slide, second, second // every)
                                for second in range(6 * every)])
            self.assertEqual([s.spans for s in kept], [[(0, 6 * every)]], every)

    def test_a_clip_in_a_corner_does_not_hide_changes_there_later(self) -> None:
        left = slide_frame(WHITE, 0, rows=(20, 60))
        clip = [with_picture(left, CORNER, second) for second in range(10)]
        other = slide_frame(WHITE, 5)
        in_corner = []
        for offset in (0, 2, 4):
            frame = left.copy()
            for row in (125, 145):
                for x in range(252 + offset, 306, 6):
                    frame[row:row + 10, x:x + 2] = 20
            in_corner.append(frame)
        shown = [frame for frame in in_corner for _ in range(8)]
        self.assertEqual(len(self.slides(clip + [other] * 8 + shown)), 5)
        self.assertEqual(len(self.slides(shown + [other] * 8 + clip)), 5)

    def test_text_changing_in_a_corner_of_a_gradient_is_not_a_webcam(self) -> None:
        frames = []
        for offset in (0, 2, 4, 6, 8, 10, 1, 3):
            frame = gradient()
            write_line_dark(frame, 10, 30)
            for row in (110, 130, 150):
                for x in range(10 + offset, 120, 12):
                    frame[row:row + 10, x:x + 2] = 250
            frames += [frame] * 8
        self.assertEqual(len(self.slides(frames)), 8)

    def test_figures_swapped_in_a_corner_are_kept(self) -> None:
        frames = []
        for height in (10, 20, 30, 15, 25, 5):
            frame = slide_frame(WHITE, 0, rows=(20,))
            frame[160 - height:160, 260:270] = (60, 90, 200)
            frame[130 + height:160, 280:290] = (200, 90, 60)
            frames += [frame] * 6
        self.assertEqual(len(self.slides(frames)), 6)

    def test_photos_swapped_in_a_corner_are_kept(self) -> None:
        for every in (3, 8, 25):
            frames = [with_picture(slide_frame(WHITE, 0), CORNER, second // every)
                      for second in range(8 * every)]
            self.assertEqual(len(self.slides(frames)), 8, every)

    def test_example_sentences_at_the_bottom_are_not_subtitles(self) -> None:
        for headings in (1, 3):
            frames = []
            for number in range(18):
                frame = slide_frame(WHITE, 3 * (number * headings // 18), rows=(20, 60))
                for x in np.random.default_rng(number).choice(np.arange(40, 280, 4), 30, replace=False):
                    frame[160:170, x:x + 2] = 20
                frames += [frame] * 8
            self.assertEqual(len(self.slides(frames)), 18, headings)

    def test_one_letter_replaced_by_another_is_a_new_slide(self) -> None:
        def shown(letter: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0)
            frame[140:150, 60:62] = 20  # what the two letters have in common
            frame[140 + 4 * letter:142 + 4 * letter, 60:66] = 20
            return frame

        first, second, other = shown(0), shown(1), slide_frame(WHITE, 5)
        kept = self.slides([first] * 10 + [second] * 10 + [other] * 5 + [first] * 5)
        self.assertEqual([s.spans for s in kept], [[(0, 10), (25, 30)], [(10, 20)], [(20, 25)]])
        self.assertShows(kept[0], first)
        self.assertShows(kept[1], second)

    def test_a_letter_replaced_is_seen_past_other_slides_and_a_pointer(self) -> None:
        def shown(letter: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0)
            frame[140:150, 60:62] = 20
            frame[140 + 4 * letter:142 + 4 * letter, 60:66] = 20
            return frame

        def pointed(frame: np.ndarray, x: int) -> np.ndarray:
            frame = frame.copy()
            frame[160:165, x:x + 3] = 130
            return frame

        first, second, other = shown(0), shown(1), slide_frame(WHITE, 5)
        self.assertEqual(len(self.slides([first] * 5 + [other] * 5 + [second] * 5)), 3)
        moves = [pointed(first, x) for x in (20, 80, 140, 200) for _ in range(3)]
        kept = self.slides(moves + [pointed(second, 200)] * 10)
        self.assertEqual(len(kept), 2)

    def test_a_small_digit_that_lost_a_few_strokes_is_a_new_slide(self) -> None:
        """Shrunk to the size slides are judged at, an 8 only fades into a 3."""
        self.size = (2 * W, 2 * H)

        def shown(digit: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0, (2 * H, 2 * W))
            frame[[300, 301, 307, 308, 314, 315], 100:107] = 20
            frame[300:316, 106:108] = 20
            if digit == 8:
                frame[300:316, 99:101] = 20
            else:
                frame[303:305, 98:100] = 150  # where the strokes of a 3 end
                frame[311:313, 98:100] = 150
            return frame

        for first, second in ((8, 3), (3, 8)):
            kept = self.slides([shown(first)] * 8 + [shown(second)] * 8)
            self.assertEqual([s.spans for s in kept], [[(0, 8)], [(8, 16)]])

    def chart(self, across: int | None, down: int = 0, level: int = 0) -> np.ndarray:
        """A data plot: a busy screen, the crosshair and its reading."""
        frame = words(1)
        frame[110:114, 10:10 + 30 * level] = 20  # a line drawn on the chart
        if across is not None:
            frame[down, :] = frame[:, across] = 150
            for x in np.random.default_rng(across).choice(np.arange(10, 60, 5), 6, replace=False):
                frame[4:10, x:x + 2] = 20
        return frame

    def test_a_crosshair_moving_over_a_chart_is_one_slide(self) -> None:
        places = [(40, 50), (90, 90), (150, 45), (210, 130), (270, 85)]
        frames = [self.chart(*place) for place in places for _ in range(5)]
        other = slide_frame(WHITE, 5)
        kept = self.slides(frames + [other] * 5 + [self.chart(120, 150)] * 5)
        self.assertEqual([s.spans for s in kept], [[(0, 25), (30, 35)], [(25, 30)]])

    def test_what_is_drawn_under_a_crosshair_is_kept(self) -> None:
        places = [(40, 50), (90, 90), (150, 45), (210, 130), (270, 85)]
        frames = [self.chart(*place, level=level) for level in (0, 7)
                  for place in places for _ in range(5)]
        kept = self.slides(frames)
        self.assertEqual(len(kept), 2)
        self.assertLess(kept[1].image[112, 10:220].mean(), 40)

    def ticking(self, across: int, down: int, value: int) -> np.ndarray:
        """The chart, with a number that changes whenever it likes."""
        frame = self.chart(across, down)
        for x in np.random.default_rng([7, value]).choice(np.arange(250, 310, 5), 7, replace=False):
            frame[84:94, x:x + 2] = 20
        return frame

    def test_numbers_that_tick_by_themselves_are_one_slide(self) -> None:
        places = [(40, 50), (90, 30), (150, 45), (210, 130), (270, 72)]
        moves = [self.ticking(*place, value) for value, place in enumerate(places) for _ in range(5)]
        still = [self.ticking(*places[-1], value) for value in range(10, 16) for _ in range(5)]
        self.assertEqual([s.spans for s in self.slides(moves + still)], [[(0, 55)]])
        # Without a crosshair a number is the slide's own.
        self.assertEqual(len(self.slides(still)), 6)

    def test_a_pointer_that_moves_a_little_is_no_new_slide(self) -> None:
        def pointed(x: int, y: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0)
            frame[y:y + 5, x:x + 3] = 20
            return frame

        frames = [pointed(*at) for at in ((100, 130), (101, 132), (100, 134), (101, 131))
                  for _ in range(4)]
        self.assertEqual(len(self.slides(frames)), 1)

    def test_two_lines_that_move_once_or_twice_are_no_crosshair(self) -> None:
        frames = [self.chart(*place) for place in ((40, 50), (90, 90)) for _ in range(5)]
        self.assertEqual(len(self.slides(frames)), 2)

    def test_pictures_that_zoom_slowly_stay_apart(self) -> None:
        def photo(seed: int, zoom: int) -> np.ndarray:
            coarse = noise(seed, 18, 32)
            large = np.repeat(np.repeat(coarse, 12 + zoom, axis=0), 12 + zoom, axis=1)
            return large[:H, :W]

        frames = [photo(number, second // 2) for number in range(4) for second in range(8)]
        self.assertGreaterEqual(len(self.slides(frames)), 4)

    def test_slides_differ_where_a_webcam_is_no_longer_or_not_yet(self) -> None:
        base = slide_frame(WHITE, 0, rows=(20, 60))
        camera = [webcam(base, second, second // 3) for second in range(40)]
        written = []
        for number in range(3):
            frame = base.copy()
            for row in (125, 145, 160):
                for x in np.random.default_rng([number, row]).choice(
                        np.arange(252, 308, 4), 9, replace=False):
                    frame[row:row + 8, x:x + 2] = 20
            written += [frame] * 10
        for frames, begin in ((camera + written, 40), (written + camera, 0)):
            kept = [span for slide in self.slides(frames) for span in slide.spans]
            for number in range(3):
                self.assertIn((begin + 10 * number, begin + 10 * number + 10), kept)

    def test_figures_right_beside_a_webcam_are_kept(self) -> None:
        for down in (120, 60):  # in a corner, and halfway up the edge
            where = (slice(down, down + 50), slice(250, 310))
            beside = (slice(down, down + 50), slice(192, 244))
            frames = [webcam(with_picture(slide_frame(WHITE, 0, rows=(20,)), beside, 500 + number),
                             8 * number + second, (8 * number + second) // 3, where)
                      for number in range(6) for second in range(8)]
            kept = self.slides(frames)
            for number in range(6):
                shown = with_picture(board(), beside, 500 + number)[beside]
                self.assertTrue(any(np.array_equal(slide.image[beside], shown) for slide in kept),
                                (down, number))

    def test_a_webcam_that_is_not_in_a_corner(self) -> None:
        where = (slice(60, 110), slice(250, 310))
        frames = [webcam(slide_frame(WHITE, 5 * (second // 20), rows=(20, 140)),
                         second, second // 3, where) for second in range(60)]
        self.assertEqual(len(self.slides(frames)), 3)

    def test_a_still_slide_with_a_grainy_picture(self) -> None:
        where = (slice(60, 110), slice(250, 310))
        frames = [webcam(slide_frame(WHITE, 0, rows=(20, 140)), second, 1, where)
                  for second in range(40)]
        self.assertEqual(len(self.slides(frames)), 1)

    def test_slow_fades_between_slides_are_no_webcam(self) -> None:
        decks = [words(number) for number in range(6)]
        frames = []
        for before, after in zip(decks, [*decks[1:], decks[-1]]):
            frames += [before] * 5 + [blend(before, after, share) for share in (0.25, 0.5, 0.75)]
        self.assertEqual(len(self.slides(frames)), 6)

    def test_slides_that_differ_by_their_last_line_after_subtitles(self) -> None:
        def line(seed: int) -> np.ndarray:
            frame = slide_frame(WHITE, 0, rows=(20, 60))
            for x in np.random.default_rng(seed).choice(np.arange(40, 280, 4), 30, replace=False):
                frame[160:170, x:x + 2] = 20
            return frame

        spoken = [line(number) for number in range(40) for _ in range(3)]
        for hold in (8, 20):
            kept = self.slides(spoken + [line(100 + n) for n in range(6) for _ in range(hold)])
            self.assertEqual(len(kept), 7, hold)

    def test_lettering_as_bright_as_its_background_counts(self) -> None:
        for background, colour in (((20, 60, 140), (220, 40, 40)), ((140, 140, 140), (240, 150, 40))):
            frames = []
            for number in range(4):
                frame = np.full((H, W, 3), background, np.uint8)
                for x in range(10, 250, 12):
                    frame[20:30, x:x + 2] = frame[60:70, x:x + 2] = 250
                for x in np.random.default_rng(number).choice(np.arange(20, 280, 5), 25, replace=False):
                    frame[110:120, x:x + 2] = colour
                frames += [frame] * 8
            self.assertEqual(len(self.slides(frames)), 4, colour)

    def test_another_clip_later_is_another_slide(self) -> None:
        whole = (slice(0, H), slice(0, W))
        first = [with_picture(board(), whole, second) for second in range(12)]
        second = [with_picture(board(), whole, 100 + second) for second in range(12)]
        between, after = slide_frame(WHITE, 0), slide_frame(WHITE, 5)
        kept = self.slides(first + [between] * 8 + second + [after] * 8)
        self.assertEqual([s.spans for s in kept],
                         [[(0, 12)], [(12, 20)], [(20, 32)], [(32, 40)]])

    def test_slides_change_over_an_animated_background(self) -> None:
        frames = []
        for second in range(40):
            frame = slide_frame(WHITE, 3 * (second // 10))
            pale = np.zeros((H, W), bool)
            for x in range(second * 5 % 40, W, 40):
                pale[:, x:x + 12] = True
            frame[pale & (frame[..., 0] == 250)] = (225, 235, 225)
            frames.append(frame)
        self.assertEqual([(s.start, s.end) for s in self.slides(frames)],
                         [(0, 10), (10, 20), (20, 30), (30, 40)])

    def test_slides_change_before_a_camera_held_by_hand(self) -> None:
        rng = np.random.default_rng(0)
        frames = [np.roll(words(second // 10),
                          tuple(rng.integers(-2, 3, 2)), (0, 1)) for second in range(40)]
        self.assertEqual([s.end for s in self.slides(frames)], [10, 20, 30, 40])

    def test_burned_in_subtitles_do_not_make_slides(self) -> None:
        frames = []
        for number in range(40):
            frame = slide_frame(WHITE, 3 * (number // 10))
            for x in np.random.default_rng(number).choice(np.arange(40, 280, 4), 30, replace=False):
                frame[160:170, x:x + 2] = 20
            frames += [frame] * 3
        kept = self.slides(frames)
        self.assertEqual([s.spans for s in kept],
                         [[(0, 30)], [(30, 60)], [(60, 90)], [(90, 120)]])

    def test_slides_with_only_their_last_line_changing_are_kept(self) -> None:
        frames = []
        for number in range(8):
            frame = slide_frame(WHITE, 0, rows=(20, 60))
            for x in np.random.default_rng(number).choice(np.arange(40, 280, 4), 30, replace=False):
                frame[150:160, x:x + 2] = 20
            frames += [frame] * 8
        self.assertEqual(len(self.slides(frames)), 8)

    def test_a_busy_stretch_gets_an_image(self) -> None:
        busy = []
        for second in range(20):
            frame = board()
            row, column = 10 + 40 * (second % 4), 10 + 60 * (second * 2 % 5)
            frame[row:row + 30, column:column + 40] = (220, 120, 40)
            busy.append(frame)
        kept = self.slides([slide_frame(WHITE, 0)] * 8 + busy + [slide_frame(WHITE, 5)] * 8)
        self.assertEqual([(s.start, s.end) for s in (kept[0], kept[-1])], [(0, 8), (28, 36)])
        self.assertIn(len(kept), (3, 4))  # not none, and not twenty

    def test_shapes_moving_in_a_clip_do_not_make_slides(self) -> None:
        title = slide_frame(WHITE, 0, rows=(8,))
        for speed in (0.3, 1, 2):
            clip = []
            for second in range(60):
                frame = title.copy()
                frame[30:170, 20:300] = (225, 232, 240)
                for shape, colour in enumerate(((200, 60, 50), (50, 110, 200), (60, 160, 80))):
                    x = int(160 + 110 * np.sin(speed * second * (0.31 + 0.07 * shape) + shape))
                    y = int(100 + 45 * np.cos(speed * second * (0.23 + 0.05 * shape) + 2 * shape))
                    frame[y - 12:y + 12, x - 12:x + 12] = colour
                clip.append(frame)
            kept = self.slides([slide_frame(WHITE, 0)] * 8 + clip + [slide_frame(WHITE, 5)] * 8)
            self.assertEqual([(s.start, s.end) for s in (kept[0], kept[-1])], [(0, 8), (68, 76)])
            self.assertLessEqual(len(kept), 4, speed)  # one more at most, in a minute

    def test_slides_still_change_next_to_a_webcam(self) -> None:
        frames = [webcam(slide_frame(WHITE, 3 * (second // 10)), second, (second + 1) // 4)
                  for second in range(40)]
        kept = self.slides(frames)
        self.assertEqual(len(kept), 4)
        for number, slide in enumerate(kept):
            # Within a second, when the webcam moved right next to the change.
            self.assertAlmostEqual(slide.start, 10 * number, delta=1)
            self.assertEqual(slide.shown_again, [])

    def test_text_that_only_fills_a_corner_is_not_a_webcam(self) -> None:
        frames = []
        for offset in (0, 2, 4, 6, 8, 10):
            frame = np.full((H, W, 3), 250, np.uint8)
            for row in (10, 30, 50):
                for x in range(10 + offset, 110, 12):
                    frame[row:row + 10, x:x + 2] = 20
            frames += [frame] * 5
        self.assertEqual(len(self.slides(frames)), 6)

    def test_a_clip_is_a_slide_of_its_own_between_two_with_the_same_title(self) -> None:
        title = slide_frame(WHITE, 0, rows=(10,))
        body = (slice(30, 170), slice(20, 300))
        before, after = title.copy(), title.copy()
        for row in (50, 80, 110):
            write_line_dark(before, row, 30)
            write_line_dark(after, row, 35)
        clip = [with_picture(title, body, second) for second in range(20)]
        kept = self.slides([before] * 10 + clip + [after] * 10)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 10), (10, 30), (30, 40)])
        self.assertShows(kept[0], before)
        self.assertShows(kept[2], after)
        self.assertTrue(any(np.array_equal(kept[1].image, frame) for frame in clip))

    def test_writing_on_a_board_that_is_then_wiped_gives_both_boards(self) -> None:
        def written(words: int, offset: int) -> np.ndarray:
            frame = board()
            for word in range(words):
                write_line(frame, 10 + 25 * (word // 5), 10 + offset + 55 * (word % 5), 48)
            return frame

        first = [written(words, 0) for words in range(1, 26)]
        second = [written(words, 3) for words in range(1, 26)]
        kept = self.slides(first + second + [second[-1]] * 4)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 25), (25, 54)])
        self.assertShows(kept[0], first[-1])
        self.assertShows(kept[1], second[-1])

    def test_a_last_line_shown_just_before_the_slide_goes_is_kept(self) -> None:
        first, fuller = slide_frame(WHITE, 0, rows=(20, 60)), slide_frame(WHITE, 0)
        kept = self.slides([first] * 6 + [fuller] + [slide_frame(WHITE, 5)] * 6)
        self.assertEqual([(s.start, s.end) for s in kept], [(0, 7), (7, 13)])
        self.assertShows(kept[0], fuller)

    # Output

    def test_images_keep_the_videos_resolution(self) -> None:
        self.size = (2 * W, 2 * H)
        frame = slide_frame(WHITE, 0, (2 * H, 2 * W))
        self.assertShows(self.slides([frame] * 4)[0], frame)

    def test_a_video_shorter_than_the_look_ahead_still_gives_its_slide(self) -> None:
        self.assertEqual(len(self.slides([slide_frame(WHITE, 0)] * 2)), 1)

    def test_a_cancel_stops_at_once(self) -> None:
        with self.assertRaises(KeyframesCancelled):
            self.slides([slide_frame(WHITE, 0)] * 4, should_stop=lambda: True)

    def test_only_the_frames_still_being_judged_are_held_uncompressed(self) -> None:
        frames = [slide_frame(WHITE, 2 * (number % 6)) for number in range(60)]
        with patch("slidelogue.deck_slides._Packed", wraps=_Packed) as packed:
            self.slides([frame for frame in frames for _ in range(3)])
        self.assertEqual(packed.call_count, 2 * 60)
        kept = self.slides([frame for frame in frames for _ in range(3)])
        self.assertEqual(len(kept), 6)


def write_line_dark(frame: np.ndarray, row: int, start: int) -> None:
    for x in range(start, start + 180, 12):
        frame[row:row + 10, x:x + 2] = 20


class HelperTests(TestCase):
    def test_a_packed_picture_comes_back_the_same(self) -> None:
        picture = noise(1, 30, 40)
        self.assertTrue(np.array_equal(_Packed(picture).open(), picture))

    def test_spans_with_no_other_slide_in_between_are_joined(self) -> None:
        self.assertEqual(_joined([(20, 30), (0, 10), (11, 15)], [15]), [(0, 15), (20, 30)])
