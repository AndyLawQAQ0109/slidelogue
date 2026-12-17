"""Find the slides of an ordinary lecture video: a slide deck or a screen
recording, perhaps with a webcam picture in a corner.

`keyframes` reads the frames and writes the images; this decides which frames
they are. (A teacher standing in front of the slides is the other kind of
video, handled in `keyframes` itself.)

A slide change and a moving picture both change the screen, and one pair of
samples cannot tell them apart. What comes after can: a new slide changes the
picture and then leaves it alone, while a video clip or a webcam goes on
changing the same place. So every sample waits a few seconds (`_LOOK` samples)
before it is judged:

1. Split the picture into cells and note which of them each sample stirred.
2. A cell that was stirred before, is stirred now and will be stirred again is
   restless; what happens in it is not a change of slide. The first and last
   stir of such a run are, so a clip starts a slide and so does what replaces
   it. A cross-fade is too short to be a run: each of its steps starts a slide
   of its own, too brief to keep, and the finished slide starts cleanly.
3. Changes too small to count by themselves are still another slide when they
   add up to lettering that is gone or replaced, beyond what a mouse pointer
   passing over it hides and uncovers.
   Where everything is restless (an animated background, a hand-held camera,
   leafing quickly with fades), the lettering decides: once a good part of
   what was steadily there is gone for good, it is another slide.
4. The image kept for a slide is simply one of its last frames, which has
   everything that was added to it, and is never patched from other frames.
5. A slide is folded into another when that one shows all it does: a slide
   that builds up, or that is shown again later, is kept once.
6. A picture in a corner that changes again and again on its own is a webcam,
   and lettering along the bottom that does is subtitles. They start slides of
   their own accord, which are folded together afterwards.
7. So are images between which only a crosshair moved over a chart, and the
   readings that go with it, or where those changed on their own.

In doubt a slide is kept: an extra image costs less than a lost one.

What is kept of each slide is compressed, so a long lecture fits in memory.
"""

from __future__ import annotations

import zlib
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import numpy as np

from .keyframes import (
    KeyframesCancelled,
    KeyframeSettings,
    StopCheck,
    _box_sum,
    _enlarge,
    analysis_factor,
    dilate,
    sample_frames,
    shrink,
    text_mask,
)

_LOOK = 3               # samples before and after that a change is judged with
_RESTLESS = 4           # stirred in this many of those 2 * _LOOK + 1 samples
_CELLS_ACROSS = 40
_PART_OF_PLACE = 0.2    # see _moving_places
_NEAR = 2               # cells round a stirred one that count as the same movement
# A fade or zoom between two slides, longer than _LOOK, is never at rest; a
# slide that never rests is kept only when it lasts longer than this.
_LONGEST_TRANSITION = 4.0
# A change over more of the picture than this is a new slide, however little
# of the earlier one it touches (a new background, say).
_MOST_OF_THE_PICTURE = 0.5
# An earlier slide, shown again with more on it, must have had at least this
# share of the text: a bare title or an empty template is found in any slide.
_SAME_SLIDE = 0.5
# Lettering that was steadily there, of which this share has gone.
_GONE = 0.3
# The largest mouse pointer, as a share of the picture's width. Changes that
# one pointer cannot explain are lettering that went or was replaced.
_POINTER = (0.035, 0.022)   # height, width
_SAME_COLOUR = 90           # summed RGB, after compression
_SLID = 0.98                # share of the pixels that must fit
_LETTER = 6                 # pixels of lettering that are more than speckle
_SHAKE = 4              # pixels a hand-held picture may wander between samples
# A colour step (summed RGB) that is the edge of something, not a gradient.
_EDGE = 30
# Two slides with a clip no larger than this in the same place (a webcam beside
# the slides) are compared by the rest; two larger ones may be different clips.
_SMALL_CLIP = 0.25
# A webcam: a picture in a corner box this large (rows, columns), of at least
# so many cells, that changed so many times on its own, never this many
# seconds apart. And it is live: in most samples some of it changed at least
# faintly, where a photo or figure stays exactly as it is until it is swapped.
_WEBCAM_BOX = (0.45, 0.4)
_WEBCAM_CELLS = 10
_WEBCAM_STIRS = 4
_WEBCAM_PAUSE = 30.0
_FAINT = 15             # summed RGB
_LIVE_AREA = 0.03
_LIVE_SAMPLES = 0.5
_INSET_SAMPLES = 0.8    # outside the corners: slow fades between slides do not
_ALONG = 0.7            # share of the changes
_SHIMMER = 0.25         # share of samples
_NOT_LIVE = 8           # samples after which it is off, not somebody sitting still
# Subtitles: lettering in this bottom share of the picture that changed so many
# times on its own while the slides above it changed too, or so many if not,
# and at the pace of speech: a line at the bottom that stays longer is a slide's.
_SUBTITLE_BAND = 0.25
_SUBTITLE_CELLS = 6
_SUBTITLES = 6
_SUBTITLES_ALONE = 15
_SUBTITLE_SECONDS = 4.5     # half of them are up no longer than this
_LONGEST_SUBTITLE = 9.0
# A crosshair over a chart: a thin line right across it and one right down it,
# that crossed at so many places or more. The readings that go with it are small,
# and all the rest stays.
_CROSSHAIR_LINE = 0.25      # share of the picture's width or height, at least
_CROSSHAIR_THICK = 3        # pixels
_CROSSHAIR_FAINT = 25       # summed RGB; the lines are thinner than a pixel
_CROSSHAIR_PLACES = 4
_READINGS = 0.012           # share of the picture
_READING_HEIGHT = 0.05      # share of the picture's width
_READING_LETTERS = 0.1      # share of the lettering
_TINY_CHANGE = 40           # summed RGB, at an eighth of the analysis size
_ALIKE = 0.08               # share of that picture; a webcam may be in it
_READING_MOVES = 3          # moves of the crosshair that changed something there
# Fold what a webcam split up once there are this many slides, and again each
# time they double, so a long lecture does not fill the memory.
_FOLD_EVERY = 40

if hasattr(np, "bitwise_count"):
    _set_bits = np.bitwise_count
else:  # numpy 1
    _set_bits = np.array([bin(value).count("1") for value in range(256)], np.uint8).__getitem__


# --------------------------------------------------------------------------- #
# Samples
# --------------------------------------------------------------------------- #

@dataclass
class _Sample:
    """One frame, and what it changed since the one before, per cell."""
    seconds: float
    frame: np.ndarray    # at output size
    small: np.ndarray    # at analysis size
    text: np.ndarray     # its lettering
    strokes: np.ndarray  # pixels of lettering that came or went
    moved: np.ndarray    # pixels that changed
    stirred: np.ndarray  # cells that changed at all
    near: np.ndarray     # those and the cells round them
    shading: np.ndarray  # cells where more than lettering changed
    faint: np.ndarray    # pixels that changed at all, per cell


def _difference(frame: np.ndarray, previous: np.ndarray) -> np.ndarray:
    return np.abs(frame.astype(np.int16) - previous.astype(np.int16)).sum(axis=2)


def _moved(frame: np.ndarray, previous: np.ndarray) -> np.ndarray:
    """Pixels that clearly changed between two pictures, ignoring compression
    speckle (a changed pixel needs changed neighbours)."""
    return _clear(_difference(frame, previous))


def _clear(difference: np.ndarray) -> np.ndarray:
    changed = difference > 60
    return changed & (_box_sum(changed, 1, 1) >= 3)



def _edges(small: np.ndarray) -> np.ndarray:
    """The edges of whatever stands out from what is beside it, even faintly: a
    pale panel counts, a gradient does not."""
    picture = small.astype(np.int16)
    edges = np.zeros(small.shape[:2], bool)
    edges[:, 1:-1] = np.abs(picture[:, 2:] - picture[:, :-2]).sum(axis=2) > _EDGE
    edges[1:-1] |= np.abs(picture[2:] - picture[:-2]).sum(axis=2) > _EDGE
    return edges


class _Cells:
    """The grid the picture is judged on."""

    def __init__(self, height: int, width: int) -> None:
        self.size = max(4, width // _CELLS_ACROSS)
        self.height, self.width = height, width
        self.rows = np.arange(0, height, self.size)
        self.columns = np.arange(0, width, self.size)
        self.shape = (len(self.rows), len(self.columns))

    def count(self, mask: np.ndarray) -> np.ndarray:
        """How many pixels of the mask are set in each cell."""
        by_row = np.add.reduceat(mask.astype(np.int32), self.rows, axis=0)
        return np.add.reduceat(by_row, self.columns, axis=1)

    def enlarge(self, cells: np.ndarray) -> np.ndarray:
        """Whole cells as a mask of pixels."""
        wide = np.repeat(np.repeat(cells, self.size, axis=0), self.size, axis=1)
        return wide[:self.height, :self.width]


def _read_samples(
    video: Path, settings: KeyframeSettings, should_stop: StopCheck | None
) -> Iterator[tuple[_Sample, _Cells]]:
    cells: _Cells | None = None
    previous_small = previous_text = None
    # Closed on the way out, so a cancel stops ffmpeg at once.
    with closing(sample_frames(video, settings)) as frames:
        for seconds, frame in frames:
            if should_stop and should_stop():
                raise KeyframesCancelled("Stopped while saving slide images.")
            small = shrink(frame, analysis_factor(frame.shape[1], settings))
            text = text_mask(small, settings)
            if cells is None:
                cells = _Cells(*text.shape)
            if previous_small is None:
                strokes = moved = faint = np.zeros(cells.shape, np.int32)
                shading = np.zeros(cells.shape, bool)
            else:
                # A one-pixel wobble at letter edges is compression, not new text.
                difference = _difference(small, previous_small)
                faint = cells.count(difference > _FAINT)
                pixels = _clear(difference)
                flips = (text ^ previous_text) & dilate(pixels, 1, 1)
                strokes = cells.count(flips & (_box_sum(flips, 1, 1) >= 3))
                moved = cells.count(pixels)
                beside = cells.count(pixels & ~dilate(text | previous_text, 1, 1))
                shading = (beside > 0.25 * moved) | (moved > 0.7 * cells.size ** 2)
            stirred = moved >= max(3, cells.size ** 2 // 32)
            yield _Sample(seconds, frame, small, text, strokes, moved, stirred,
                          dilate(stirred, _NEAR, _NEAR), shading, faint), cells
            previous_small, previous_text = small, text


# --------------------------------------------------------------------------- #
# The webcam
# --------------------------------------------------------------------------- #

@dataclass
class _Stir:
    """What one sample changed, kept for all of the video."""
    seconds: float
    strokes: np.ndarray
    moved: np.ndarray
    stirred: np.ndarray
    shading: np.ndarray


@dataclass
class _Aside:
    """A part of the picture that is not the slide, a webcam or subtitles."""
    begin: float
    end: float
    area: np.ndarray     # one bit per pixel

    def beside(self, slide: DeckSlide) -> bool:
        return any(begin < self.end and end > self.begin for begin, end in slide.spans)


class _AsideFinder:
    """Finds where, and from when to when, a picture in a corner kept changing
    on its own."""

    def __init__(self, cells: _Cells) -> None:
        self.cells = cells
        self._stirs: list[_Stir] = []
        self._faint: list[tuple[float, np.ndarray]] = []
        self._shimmer: list[np.ndarray] = []  # cells that changed, but only faintly
        rows, columns = cells.shape
        high, wide = round(rows * _WEBCAM_BOX[0]), round(columns * _WEBCAM_BOX[1])
        self._corners = []
        for down in (slice(0, high), slice(rows - high, rows)):
            for along in (slice(0, wide), slice(columns - wide, columns)):
                box = np.zeros(cells.shape, bool)
                box[down, along] = True
                self._corners.append(box)
        self._bottom = np.zeros(cells.shape, bool)
        self._bottom[rows - round(rows * _SUBTITLE_BAND):] = True

    def note(self, sample: _Sample) -> None:
        self._faint.append((sample.seconds, sample.faint.astype(np.uint16)))
        self._shimmer.append((sample.faint > 2) & ~sample.stirred)
        if sample.stirred.any():
            self._stirs.append(_Stir(
                sample.seconds, sample.strokes.astype(np.uint16), sample.moved.astype(np.uint16),
                sample.stirred, sample.shading & sample.stirred))

    @property
    def now(self) -> float:
        """The last sample so far."""
        return self._faint[-1][0] if self._faint else 0.0

    def find(self, settings: KeyframeSettings) -> list[_Aside]:
        found = []
        for box in self._corners:
            for run in self._runs(box, settings):
                found += self._webcam(run, box, settings)
        for run in self._runs(self._bottom, settings):
            found += self._subtitles(run, settings)
        return found + self._insets()

    def _insets(self) -> list[_Aside]:
        """A small picture that is live: a webcam that is not in a corner, or a
        clip on a slide."""
        window = 2 * _NOT_LIVE
        if len(self._shimmer) < window or not self._stirs:
            return []
        total = np.cumsum(self._shimmer, axis=0, dtype=np.int32)
        lasting = (total[window - 1:] >= np.concatenate(
            [np.zeros_like(total[:1]), total[:-window]]) + _LIVE_SAMPLES * window).any(axis=0)
        found = []
        for place in _places(dilate(lasting, 1, 1)):  # a gap in it or not
            core = place & lasting
            area = self._whole(core, self._stirs)
            if (not _WEBCAM_CELLS <= area.sum() <= _SMALL_CLIP * area.size
                    or core.sum() < 0.1 * area.sum()):
                continue
            shading = sum(int(stir.shading[area].sum()) for stir in self._stirs)
            if shading < 0.2 * sum(int(stir.stirred[area].sum()) for stir in self._stirs):
                continue  # lettering that fades
            wide = np.packbits(self.cells.enlarge(dilate(area, 1, 1)))
            found += [_Aside(since, until, wide) for since, until in self._live(
                area, 0.0, float("inf"), _INSET_SAMPLES)]
        return found

    @staticmethod
    def _whole(core: np.ndarray, stirs: list[_Stir]) -> np.ndarray:
        """The rectangle of the live picture that shimmers in `core`. The rest
        of it, a wall say, changes only along with that: when somebody moves, or
        a clip is cut. A figure beside it has changes of its own."""
        changed = np.array([stir.stirred for stir in stirs])
        along = np.array([(stir.stirred & core).sum() >= 0.5 * core.sum() for stir in stirs])
        times = changed.sum(axis=0)
        belongs = core | (times >= 2) & (changed[along].sum(axis=0) >= _ALONG * times)
        for place in _places(belongs):
            if (place & core).any():
                core = core | place
        return _box(core)

    def _runs(self, box: np.ndarray, settings: KeyframeSettings) -> Iterator[list[_Stir]]:
        """The changes that were in this part only, as long as one followed
        the other and what was there was not replaced."""
        run: list[_Stir] = []
        for stir in self._stirs:
            alone = not self._changes(stir, ~box, settings)
            if run and (stir.seconds - run[-1].seconds > _WEBCAM_PAUSE or not alone
                        and self._replaced(stir, run[-1].stirred & box)):
                yield run
                run = []
            if alone and (stir.stirred & box).any():
                run.append(stir)
        yield run

    def _subtitles(self, run: list[_Stir], settings: KeyframeSettings) -> list[_Aside]:
        """The stretches of it at the pace of speech. What changes more slowly
        before or after is a line of the slides in the same place."""
        run = [stir for stir in run if self._changes(stir, self._bottom, settings)]
        if len(run) < _SUBTITLES:
            return []
        # One that changed along with the slide keeps the pace too.
        seconds = np.array([stir.seconds for stir in self._stirs
                            if run[0].seconds <= stir.seconds <= run[-1].seconds
                            and self._changes(stir, self._bottom, settings)])
        pauses = np.diff(seconds)
        around = np.lib.stride_tricks.sliding_window_view(np.pad(pauses, 2, mode="symmetric"), 5)
        # Of so few, more may happen to be long ones.
        quick = ((np.median(around, axis=1) <= 1.5 * _SUBTITLE_SECONDS)
                 & (pauses <= _LONGEST_SUBTITLE))
        edges = np.flatnonzero(np.diff(quick, prepend=False, append=False)).tolist()
        changes = [stir.seconds for stir in self._stirs
                   if self._changes(stir, np.ones_like(self._bottom), settings)]
        stretches, spoken = [], []
        for first, last in zip(edges[::2], edges[1::2]):
            if np.median(pauses[first:last]) > _SUBTITLE_SECONDS:
                continue
            since, until = float(seconds[first]), float(seconds[last])
            spoken += [stir for stir in run if since <= stir.seconds <= until]
            # One was there before the first change and one after the last, if
            # that is not a line of a slide, which stays longer.
            if first == 0:
                before = max((at for at in changes if at < since), default=0.0)
                since = before if since - before <= _LONGEST_SUBTITLE else since
            if last == len(pauses):
                after = min((at for at in changes if at > until), default=self.now)
                until = after if after - until <= _LONGEST_SUBTITLE else until
            stretches.append((since, until))
        if len(spoken) < _SUBTITLES:
            return []
        often = np.sum([stir.stirred & self._bottom for stir in spoken], axis=0) >= 0.5 * len(spoken)
        if often.sum() < _SUBTITLE_CELLS:
            return []
        slides = sum(1 for stir in self._stirs
                     if any(since < stir.seconds < until for since, until in stretches)
                     and self._changes(stir, ~self._bottom, settings))
        if slides < 2 and len(spoken) < _SUBTITLES_ALONE:
            return []
        # Lines differ in length, so the whole width of the rows they are in.
        down = np.nonzero(often.any(axis=1))[0]
        area = np.zeros_like(often)
        area[max(0, down.min() - 1):down.max() + 2] = True
        area = np.packbits(self.cells.enlarge(area))
        return [_Aside(since, until, area) for since, until in stretches]

    def _webcam(self, run: list[_Stir], box: np.ndarray, settings: KeyframeSettings) -> list[_Aside]:
        if len(run) < _WEBCAM_STIRS:
            return []
        stirs = np.sum([stir.stirred & box for stir in run], axis=0)
        often = stirs >= _WEBCAM_STIRS
        shading = np.sum([stir.shading for stir in run], axis=0)
        if often.sum() < _WEBCAM_CELLS or shading[often].sum() < 0.3 * stirs[often].sum():
            return []  # too small, or lettering that changes
        # Webcam pictures are rectangles: the parts that hold still (a wall
        # behind the speaker) belong to it too.
        shimmering = self._shimmering(run[0].seconds, run[-1].seconds) & box
        if shimmering.sum() > 0.5 * box.sum():  # grain in all of the recording
            area = _box(often)
        elif (shimmering & often).sum() < max(1, 0.5 * shimmering.sum()):
            return []
        else:
            area = self._whole(shimmering, run) & box
        begin, end = self._presence(run, area, box, settings)
        live = self._live(area, begin, end)
        area = np.packbits(self.cells.enlarge(dilate(area, 1, 1) & box))
        return [_Aside(since, until, area) for since, until in live]

    def _presence(
        self, run: list[_Stir], area: np.ndarray, box: np.ndarray, settings: KeyframeSettings
    ) -> tuple[float, float]:
        """How long the picture was there: until a change of slide replaced it too."""
        begin, end = 0.0, float("inf")
        for stir in self._stirs:
            if self._replaced(stir, area) and self._changes(stir, ~box, settings):
                if stir.seconds <= run[0].seconds:
                    begin = stir.seconds
                elif stir.seconds > run[-1].seconds:
                    end = stir.seconds
                    break
        return begin, end

    def _replaced(self, stir: _Stir, area: np.ndarray) -> bool:
        return stir.moved[area].sum() > 0.5 * area.sum() * self.cells.size ** 2

    def _changes(self, stir: _Stir, where: np.ndarray, settings: KeyframeSettings) -> bool:
        return _is_change(stir, where, self.cells.height * self.cells.width, settings)

    def _shimmering(self, begin: float, end: float) -> np.ndarray:
        """The cells of a live picture, which is never quite still. A figure
        right beside a webcam is, however often it is put for another."""
        during = [shimmer for (seconds, _), shimmer in zip(self._faint, self._shimmer)
                  if begin <= seconds <= end]
        share = np.mean(during, axis=0)
        return share >= max(_SHIMMER, 0.4 * float(share.max()))

    def _live(
        self, area: np.ndarray, begin: float, end: float, share: float = _LIVE_SAMPLES
    ) -> list[tuple[float, float]]:
        """When within that time the picture was live. A figure or a photo,
        swapped for another now and then, never is, nor is the corner of a slide
        before the webcam comes on or once it is off."""
        least = _LIVE_AREA * area.sum() * self.cells.size ** 2
        there = [(seconds, faint[area].sum() > least) for seconds, faint in self._faint
                 if begin <= seconds <= end]
        stretches: list[list[int]] = []
        for index in (index for index, (_, live) in enumerate(there) if live):
            if stretches and index - stretches[-1][-1] <= _NOT_LIVE:
                stretches[-1].append(index)
            else:
                stretches.append([index])
        return [
            (begin if live[0] <= _NOT_LIVE else there[live[0]][0],
             end if len(there) - live[-1] <= _NOT_LIVE else there[live[-1]][0])
            for live in stretches
            if len(live) >= max(_NOT_LIVE, share * (live[-1] - live[0] + 1))]


def _is_change(
    stir: _Sample | _Stir, where: np.ndarray, pixels: int, settings: KeyframeSettings
) -> bool:
    """Whether a sample differs from the one before by more than a pointer or
    speckle, in these cells. Lettering counts for more than its area."""
    return bool(
        stir.strokes[where].sum() > settings.change_pixels * pixels
        or stir.moved[where].sum() > settings.change_share * pixels
    )


# --------------------------------------------------------------------------- #
# Slides
# --------------------------------------------------------------------------- #

class _Packed:
    """A picture kept compressed. Slides are mostly flat, so this is a small
    fraction of the half gigabyte a hundred full HD ones would take."""

    def __init__(self, picture: np.ndarray) -> None:
        self.shape = picture.shape
        # Differences between neighbours along a row compress far better.
        across = np.diff(picture, axis=1, prepend=np.uint8(0))
        self._data = zlib.compress(across.tobytes(), 1)

    def open(self) -> np.ndarray:
        across = np.frombuffer(zlib.decompress(self._data), np.uint8).reshape(self.shape)
        return np.cumsum(across, axis=1, dtype=np.uint8)


@dataclass
class DeckSlide:
    """A slide and every time it was on screen."""
    spans: list[tuple[float, float]]
    picture: _Packed
    small: _Packed
    # One bit per pixel, at analysis size.
    text: np.ndarray
    text_reach: np.ndarray   # text, spread by contained_reach
    content: np.ndarray      # where the slide has something: text, edges, a clip
    playing: np.ndarray      # where a clip was playing throughout
    letters: int             # pixels set in text, and in playing
    played: int
    hidden_share: float = field(default=0.0, init=False)  # nothing stands in front

    @property
    def start(self) -> float:
        return self.spans[0][0]

    @property
    def end(self) -> float:
        return self.spans[0][1]

    @property
    def shown_again(self) -> list[tuple[float, float]]:
        return self.spans[1:]

    @property
    def image(self) -> np.ndarray:
        return self.picture.open()


def _still_there(
    text: np.ndarray, later: np.ndarray, shaky: bool
) -> tuple[np.ndarray, bool]:
    """The lettering that is still in the later picture, and whether that one
    had to be shifted a little to find it, which is only tried if `shaky`."""
    spread = dilate(later, 1, 1)
    best, shifted = text & spread, False
    most = int(best.sum())
    if not shaky or most >= 0.7 * text.sum():
        return best, False
    for down in range(-_SHAKE, _SHAKE + 1):
        for along in range(-_SHAKE, _SHAKE + 1):
            there = text & np.roll(spread, (down, along), (0, 1))
            count = int(there.sum())
            if count > 1.2 * most:
                best, most, shifted = there, count, True
    return best, shifted


@dataclass
class _Patch:
    """One place where two pictures differ."""
    top: int
    left: int
    height: int
    width: int
    had: int   # pixels of lettering in it that went
    has: int   # and that came
    on_lettering: bool
    lighter: int   # pixels that changed either way
    darker: int
    closely: bool = False  # `look_closer` saw as much in the full pictures

    @property
    def is_replaced(self) -> bool:
        """Whether one letter stands where another did. They may have most
        of their strokes in common (an 8 and a 3), but some ink came and some
        went; lettering added beside other lettering only brings ink."""
        return self.on_lettering and (
            self.closely or min(self.lighter, self.darker) >= _LETTER // 3)

    def look_closer(self, before: np.ndarray, after: np.ndarray, factor: int) -> None:
        """Count again what changed either way in the full pictures. Of a small
        letter, what an 8 and a 3 do not share is gone once shrunk."""
        box = tuple(slice(max(0, start - 1) * factor, (start + size + 1) * factor)
                    for start, size in ((self.top, self.height), (self.left, self.width)))
        here, there = before[box], after[box]
        changed = _moved(there, here)
        lighter = there.sum(axis=2, dtype=np.int32) > here.sum(axis=2, dtype=np.int32)
        self.closely = min(int((changed & lighter).sum()),
                           int((changed & ~lighter).sum())) >= 2 * factor


def _slid(patch: _Patch, before: np.ndarray, after: np.ndarray, factor: int) -> bool:
    """Whether all that happened there is that one small thing on an empty
    background moved by about its own size at most, as a mouse pointer does: every
    pixel that changed shows it where it was or where it is now. One letter put
    for another is not like that."""
    margin = 3
    top, left = max(0, patch.top - margin) * factor, max(0, patch.left - margin) * factor
    box = np.s_[top:(patch.top + patch.height + margin) * factor,
                left:(patch.left + patch.width + margin) * factor]
    here, there = before[box].astype(np.int16), after[box].astype(np.int16)
    changed = np.abs(there - here).sum(axis=2) > _SAME_COLOUR
    down, along = np.nonzero(changed)
    if len(down) < _LETTER * factor:
        return False
    high, wide = int(np.ptp(down)) + 1, int(np.ptp(along)) + 1
    # A stroke of a letter has the rest of the letter beside it.
    ring = np.ones_like(changed)
    ring[max(0, down.min() - factor):down.max() + 1 + factor,
         max(0, along.min() - factor):along.max() + 1 + factor] = False
    around = np.concatenate([here[ring], there[ring]])
    if not len(around):
        return False
    ground = np.median(around, axis=0)
    if (np.abs(around - ground).sum(axis=1) >= _SAME_COLOUR).any():
        return False
    # No further than to where it just touches its old place: two letters side by
    # side that were put for each other are that far apart, or more.
    reach = int(0.52 * high), wide // 2
    shifts = np.array([(dy, dx) for dy in range(-reach[0], reach[0] + 1)
                       for dx in range(-reach[1], reach[1] + 1) if dy or dx])

    def shown(picture: np.ndarray, other: np.ndarray, pixels: np.ndarray,
              by: np.ndarray) -> np.ndarray:
        """For each shift and pixel, whether something is there that the other
        picture has too, moved by so much."""
        y, x = down[pixels] + by[:, :1], along[pixels] + by[:, 1:]
        inside = (y >= 0) & (y < changed.shape[0]) & (x >= 0) & (x < changed.shape[1])
        y, x = np.where(inside, y, 0), np.where(inside, x, 0)
        colour = picture[down[pixels], along[pixels]]
        something = np.abs(colour - ground).sum(axis=1) >= _SAME_COLOUR
        return inside & something & (
            np.abs(colour - other[y, x]).sum(axis=2) < _SAME_COLOUR)

    few = np.linspace(0, len(down) - 1, 32).astype(int)
    share = (shown(here, there, few, shifts) | shown(there, here, few, -shifts)).mean(axis=1)
    every = np.arange(len(down))
    return any(
        (shown(here, there, every, by) | shown(there, here, every, -by)).mean() >= _SLID
        for by in shifts[share >= _SLID - 0.1, None])


def _patches(
    changed: np.ndarray, before: np.ndarray, after: np.ndarray,
    small_before: np.ndarray, small_after: np.ndarray,
) -> list[_Patch]:
    """The separate places in `changed`, given the lettering and the picture
    before and after."""
    size = 4  # pixels this near to each other belong together
    down, along = np.nonzero(changed)
    lighter = (small_after[down, along].sum(axis=1, dtype=np.int32)
               > small_before[down, along].sum(axis=1, dtype=np.int32))
    blocks: dict[tuple[int, int], list[int]] = {}
    for index, block in enumerate(zip((down // size).tolist(), (along // size).tolist())):
        blocks.setdefault(block, []).append(index)
    found = []
    while blocks:
        block, members = blocks.popitem()
        reach = [block]
        while reach:
            y, x = reach.pop()
            for near in [(y + dy, x + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]:
                if near in blocks:
                    members += blocks.pop(near)
                    reach.append(near)
        ys, xs = down[members], along[members]
        found.append(_Patch(
            int(ys.min()), int(xs.min()),
            int(np.ptp(ys)) + 1, int(np.ptp(xs)) + 1,
            int((before[ys, xs] & ~after[ys, xs]).sum()),
            int((after[ys, xs] & ~before[ys, xs]).sum()),
            bool(before[ys, xs].any()),
            int(lighter[members].sum()), int((~lighter[members]).sum())))
    return found


def _pointer_sized(patch: _Patch, width: int, times: int = 1) -> bool:
    return (patch.height <= times * _POINTER[0] * width
            and patch.width <= times * _POINTER[1] * width)


class _Reference:
    """A slide as it was, to notice small changes adding up: lettering erased
    bit by bit, or a number replaced by another."""

    def __init__(self, sample: _Sample) -> None:
        self.small, self.text = sample.small.copy(), sample.text.copy()
        self.frame = sample.frame.copy()
        self.whole = sample       # the last with nothing gone
        self._letters = int(sample.text.sum())

    def follow(self, sample: _Sample, playing: np.ndarray, calm: bool) -> None:
        """Take in what was added, and whatever a clip shows."""
        self._take(sample, playing)
        changed = _moved(sample.small, self.small)
        patches = self._patches(changed, sample) if changed.any() else []
        if calm and not any(patch.had > _LETTER // 3 for patch in patches):
            # The least letter rubbed out may have been too small to take in.
            letters = int(sample.text.sum())
            if letters >= self._letters - _LETTER // 3:
                self.whole, self._letters = sample, letters
            # One small thing more may be the pointer, two are writing.
            if len(patches) > 1 or any(not self._pointer_sized(patch) for patch in patches):
                self._take(sample, changed)

    def _patches(self, changed: np.ndarray, sample: _Sample) -> list[_Patch]:
        return _patches(changed, self.text, sample.text, self.small, sample.small)

    def _take(self, sample: _Sample, where: np.ndarray) -> None:
        if where.any():
            self.small[where] = sample.small[where]
            self.text[where] = sample.text[where]
            wide = _enlarge(where, self._factor)
            self.frame[wide] = sample.frame[wide]

    @property
    def _factor(self) -> int:
        return self.frame.shape[1] // self.small.shape[1]

    def _pointer_sized(self, patch: _Patch) -> bool:
        return _pointer_sized(patch, self.small.shape[1])

    def has_lost(self, sample: _Sample, where: np.ndarray) -> bool:
        """Whether lettering went there that no mouse pointer accounts for."""
        changed = _moved(sample.small, self.small) & where
        if not changed.any():
            return False
        patches = self._patches(changed, sample)
        for patch in patches:
            if patch.on_lettering and not patch.is_replaced and self._pointer_sized(patch):
                patch.look_closer(self.frame, sample.frame, self._factor)
        # The pointer, where it was a moment ago.
        patches = [patch for patch in patches
                   if not (patch.is_replaced and _pointer_sized(patch, self.small.shape[1], 2)
                           and _slid(patch, self.frame, sample.frame, self._factor))]
        gone = [patch for patch in patches if patch.had >= _LETTER]
        replaced = [patch for patch in patches if patch.is_replaced]
        if any(not self._pointer_sized(patch) for patch in (*gone, *replaced)):
            return True
        # One was there before and is gone, one is here now: that is two places.
        if len(gone) > 2:
            return True
        # Is one letter put for another, or did the pointer stop on it? Then it
        # left another place; where it came to and left are elsewhere, or there
        # is no such place, it is the letter.
        others = [patch for patch in patches if not patch.is_replaced]
        left = any(patch.had > patch.has for patch in others)
        came = any(patch.has > patch.had for patch in others)
        return bool(replaced) and left == came


def _box(cells: np.ndarray) -> np.ndarray:
    """The rectangle round them."""
    down, along = np.nonzero(cells)
    box = np.zeros_like(cells)
    box[down.min():down.max() + 1, along.min():along.max() + 1] = True
    return box


def _places(left: np.ndarray) -> Iterator[np.ndarray]:
    """The cells that hang together, place by place."""
    left = left.copy()
    while left.any():
        place = np.zeros_like(left)
        place[np.unravel_index(int(left.argmax()), left.shape)] = True
        while True:
            grown = dilate(place, 1, 1) & left
            if (grown == place).all():
                break
            place = grown
        left &= ~place
        yield place


def _moving_places(earlier: list[np.ndarray], later: list[np.ndarray]) -> np.ndarray:
    """Places where something was moving before this sample and goes on after
    it, though perhaps not twice in the same cell: shapes crossing a clip."""
    others = [*earlier, *later]
    moving = np.zeros(others[0].shape, bool)
    for place in _places(np.any(others, axis=0)):
        # A slide change reaches over the webcam beside it, but does not make
        # the whole slide move: each time a good part of the place must stir.
        stirs = [(near & place).sum() >= _PART_OF_PLACE * place.sum() for near in others]
        if (sum(stirs) >= _RESTLESS - 1 and any(stirs[:len(earlier)])
                and any(stirs[len(earlier):])):
            moving |= place
    return moving


class _OnScreen:
    """The slide being watched, until the next one starts."""

    def __init__(self, sample: _Sample) -> None:
        self.start = sample.seconds
        self.opened = sample.stirred
        self.rested = False
        self.samples = 0
        self.stirs = np.zeros(sample.stirred.shape, np.int32)
        self.shades = np.zeros(sample.stirred.shape, np.int32)
        self.last = self.before = sample
        self.calm: _Sample | None = None
        self._last_is_calm = False
        self._steady: np.ndarray | None = None  # lettering seen to stay
        self.shaky = False  # a hand-held camera
        self.reference: _Reference | None = None
        self.worn = False    # it ended by small changes adding up
        self._clip = np.zeros(sample.stirred.shape, bool)
        self.add(sample, calm=False)

    def add(self, sample: _Sample, calm: bool, restless: np.ndarray | None = None) -> None:
        if self.samples:
            self._keep_steady(sample)
        if self._last_is_calm:
            self.calm, self._calm_at = self.last, self.samples
        self.before, self._before_is_calm = self.last, self._last_is_calm
        self.last, self._last_is_calm = sample, calm
        self.samples += 1
        self.stirs += sample.near
        shaded = dilate(sample.stirred & sample.shading, _NEAR, _NEAR)
        self.shades += shaded
        if restless is not None:
            self._clip |= restless & shaded
        if self.samples > 1 and (sample.stirred & self.opened).sum() <= 0.25 * self.opened.sum():
            self.rested = True

    def _keep_steady(self, sample: _Sample) -> None:
        stayed, moved = _still_there(self.last.text, sample.text, shaky=True)
        self.shaky |= moved
        if self._steady is None or not self._steady.any():
            self._steady = stayed
        elif not moved:
            self._steady |= stayed

    def is_gone(self, sample: _Sample, least: float) -> bool:
        """Whether a good part of the slide's lettering that was there to the
        last is there no longer. All at once: what a shape in a clip leaves
        behind as it moves on adds up to as much in time."""
        if self._steady is None:
            return False
        there = _still_there(self._steady, self.last.text, self.shaky)[0]
        had = int(there.sum())
        left = int(_still_there(there, sample.text, self.shaky)[0].sum())
        return had - left > max(least, _GONE * had)

    def playing(self) -> np.ndarray:
        """Cells where a clip is playing: they are stirred most of the time,
        for longer than a line takes to fade in, and by more than lettering
        being written."""
        return ((self.stirs >= 0.5 * self.samples) & (self.shades >= 0.25 * self.samples)
                & (self.samples > 2 * _LOOK))

    def clip(self) -> np.ndarray:
        """Cells something has moved through: what is gone there moved on."""
        return self._clip | self.playing()

    def _best(self) -> _Sample:
        """A late frame, so everything added to the slide is on it, but not one
        caught halfway through a line fading in. Not the very last if another
        will do: it may already carry the first trace of a fade."""
        if self.worn:
            return self.reference.whole
        if self._before_is_calm:
            return self.before
        if self._last_is_calm:
            return self.last
        if self.calm is not None and self.samples - self._calm_at <= _LOOK:
            return self.calm
        writing = not (self.before.text & ~dilate(self.last.text, 1, 1)).any()
        return self.last if writing or self.samples <= 2 else self.before

    def stands(self, settings: KeyframeSettings) -> bool:
        """Whether it was up long enough to be a slide by itself, rather than
        a step of a cross-fade, or one of many leafed through."""
        length = self.last.seconds + settings.interval - self.start
        return length >= settings.min_state_seconds and (
            self.rested or length > _LONGEST_TRANSITION)

    def finish(self, cells: _Cells, settings: KeyframeSettings) -> DeckSlide:
        end = self.last.seconds + settings.interval
        chosen = self._best()
        text = chosen.text
        playing = cells.enlarge(self.playing())
        reach = settings.contained_reach
        text_reach = dilate(text, reach, reach)
        return DeckSlide(
            [(self.start, end)], _Packed(chosen.frame), _Packed(chosen.small),
            text=np.packbits(text),
            text_reach=np.packbits(text_reach),
            content=np.packbits(text_reach | _edges(chosen.small) | playing),
            playing=np.packbits(playing),
            letters=int(text.sum()), played=int(playing.sum()),
        )


def deck_slides(
    video: Path, settings: KeyframeSettings, should_stop: StopCheck | None = None
) -> list[DeckSlide]:
    """One slide per image to save, in the order they were first shown."""
    waiting: deque[_Sample] = deque()  # the last to come are not judged yet
    earlier: deque[np.ndarray] = deque(maxlen=_LOOK)
    amounts: deque[int] = deque(maxlen=_LOOK)  # pixels the earlier ones moved
    current: _OnScreen | None = None
    deck: _Deck | None = None

    def judge() -> None:
        nonlocal current
        sample = waiting.popleft()
        restless = np.zeros(sample.near.shape, bool)
        if earlier:
            later = [other.near for other in waiting]
            stirs = np.sum([*earlier, sample.near, *later], axis=0)
            # What moves from the first second on was moving before it, and
            # what moves to the last goes on after it.
            before = len(earlier) == 1 or np.any(earlier, axis=0)
            after = not later or np.any(later, axis=0)
            restless = before & after & (stirs >= _RESTLESS)
            if sample.stirred.any():
                restless |= _moving_places([*earlier], later)
        earlier.append(sample.near)
        deck.webcams.note(sample)
        pixels = sample.text.size
        # A picture that zooms slowly moves everywhere; the next one at once.
        moved = int(sample.moved.sum())
        around = [*amounts, *(int(other.moved.sum()) for other in waiting)]
        replaced = (moved > _MOST_OF_THE_PICTURE * pixels
                    and moved > 1.5 * max(around, default=0))
        amounts.append(moved)
        if current is not None:
            changed = replaced or _is_change(sample, ~restless, pixels, settings)
            if not changed and _is_change(sample, restless, pixels, settings):
                least = settings.change_pixels * pixels
                changed = current.is_gone(sample, least) and (
                    not waiting or current.is_gone(waiting[0], least))
            if not changed and wears_away(
                    sample, deck.cells.enlarge(~(restless | current.clip()))):
                changed = current.worn = True
            if not changed:
                # Nothing but a pointer moved: the picture is at rest.
                calm = sample.moved[~current.clip()].sum() <= settings.change_pixels * pixels
                if current.reference is not None:
                    current.reference.follow(
                        sample, deck.cells.enlarge(current.clip()), calm)
                elif calm:
                    current.reference = _Reference(sample)
                current.add(sample, calm, restless)
                return
            deck.add(current)
        current = _OnScreen(sample)

    def wears_away(sample: _Sample, where: np.ndarray) -> bool:
        """Whether small changes have made it another slide by now, and it
        stays that way."""
        if current.reference is None or current.shaky:
            return False
        return all(current.reference.has_lost(other, where)
                   for other in (sample, *waiting))

    for sample, cells in _read_samples(video, settings, should_stop):
        deck = deck or _Deck(cells, settings)
        waiting.append(sample)
        if len(waiting) > _LOOK:
            judge()
    while waiting:
        judge()
    if deck is None or current is None:
        return []
    deck.add(current)
    return deck.finish()


class _Deck:
    """The slides kept so far."""

    def __init__(self, cells: _Cells, settings: KeyframeSettings) -> None:
        self.cells, self.settings = cells, settings
        self.webcams = _AsideFinder(cells)
        self.slides: list[DeckSlide] = []
        self._found: list[_Aside] = []
        self._webcam_pixels = 0
        self._showing: DeckSlide | None = None  # the one last on screen
        # What came since, each too short to be a slide: the last one, and all
        # before it with the picture of the latest.
        self._brief: DeckSlide | None = None
        self._passing: DeckSlide | None = None
        self._fold_at = _FOLD_EVERY

    def add(self, seen: _OnScreen) -> None:
        slide, stands = seen.finish(self.cells, self.settings), seen.stands(self.settings)
        brief, self._brief = self._brief, None
        if brief is not None:
            if self._shows_all_of(brief, slide):
                # Writing that never pauses: each step is brief, together they
                # are a slide, and the last one has it all.
                slide.spans = [(brief.start, slide.end)]
                stands = stands or slide.end - slide.start >= self.settings.min_state_seconds
            else:
                self._pass(brief, slide)
        if stands:
            self._settle()
            self._place(slide)
        else:
            self._brief = slide
        if len(self.slides) >= self._fold_at:
            self._fold()
            # What comes next is not judged by it: the webcam may go off.
            for aside in self._found:
                aside.end = min(aside.end, self.webcams.now)
            self._fold_at = 2 * len(self.slides) + _FOLD_EVERY

    def finish(self) -> list[DeckSlide]:
        if self._brief is not None:
            self._pass(self._brief, None)
        self._settle()
        self._fold()
        self.slides.sort(key=lambda slide: slide.start)
        self._fold_crosshair()
        for slide in self.slides:
            others = [begin for other in self.slides if other is not slide
                      for begin, _ in other.spans]
            slide.spans = _joined(slide.spans, others)
        self.slides.sort(key=lambda slide: slide.start)
        return self.slides

    def _pass(self, brief: DeckSlide, following: DeckSlide | None) -> None:
        """Something too short to be a slide, that is not on the next one."""
        showing = self._showing
        if (showing is not None and showing.spans[-1][1] == brief.start
                and self._shows_all_of(showing, brief)
                and not (following and self._shows_all_of(showing, following))):
            # A last line, just before the slide went. Were the slide still
            # there, it would be a line caught flying in.
            _extend(showing, brief)
        elif self._passing is None:
            self._passing = brief
        else:
            _extend(self._passing, brief)

    def _settle(self) -> None:
        """What passed was a transition, unless it went on for too long: then
        it was something busy, and is worth one image."""
        passed, self._passing = self._passing, None
        if passed is not None and passed.end - passed.start > _LONGEST_TRANSITION:
            self._place(passed)

    def _place(self, new: DeckSlide) -> None:
        """Keep a slide that was just on screen, or fold it into the one that
        is the same."""
        showing = self._showing
        if showing is not None:
            # One after the other: a build-up may start from very little.
            if self._shows_all_of(showing, new):
                _extend(showing, new)
                return
            if self._shows_all_of(new, showing):
                showing.spans[-1] = (showing.spans[-1][0], new.end)
                return
        self._showing = self._kept_as(new, self.slides)

    def _kept_as(self, new: DeckSlide, slides: list[DeckSlide]) -> DeckSlide:
        """Add a slide to the list, or its times to the one there that is the same."""
        for old in slides:
            if self._same_slide(old, new):
                old.spans = sorted(old.spans + new.spans)
                return old
        slides.append(new)
        return new

    def _fold(self) -> None:
        """Once more with what is known about webcams by now: what was taken
        for another slide because of one can be folded together."""
        self._found = self.webcams.find(self.settings)
        self._webcam_pixels = sum(_count(webcam.area) for webcam in self._found)
        folded: list[DeckSlide] = []
        showing = None
        for slide in self.slides:
            kept = self._kept_as(slide, folded)
            if slide is self._showing:
                showing = kept
        self.slides, self._showing = folded, showing

    def _fold_crosshair(self) -> None:
        """Pointing at a graph in a plotting or data tool moves a crosshair, and with
        it a dozen readings: that is one image, not one for each place."""
        tiny = {id(slide): shrink(slide.small.open(), 8).astype(np.int16)
                for slide in self.slides}

        def alike(one: DeckSlide, other: DeckSlide) -> bool:
            """Most pairs are not, which shows at a glance: looking properly at
            every pair of a long recording would take minutes."""
            changed = np.abs(tiny[id(one)] - tiny[id(other)]).sum(axis=2) > _TINY_CHANGE
            return changed.mean() <= _ALIKE

        groups: list[list[DeckSlide]] = []
        places: list[int] = []
        changed = np.zeros(self.cells.shape, np.int32)
        for slide in self.slides:
            for group in groups:
                if not alike(group[0], slide):
                    continue
                crossed, readings = self._crosshairs(group[0], slide) or ([], None)
                if crossed:
                    group.append(slide)
                    changed += self.cells.count(readings) > 0
                    places += [place for place in crossed
                               if all(abs(place - known) > _CROSSHAIR_THICK for known in places)]
                    break
            else:
                groups.append([slide])
        if len(places) < _CROSSHAIR_PLACES:
            return
        # Numbers and clocks go on changing while the crosshair is still. Only
        # in such a video, and only there: elsewhere a number is the slide's.
        ticking = self.cells.enlarge(dilate(changed >= _READING_MOVES, 1, 1))
        self.slides = []
        for group in groups:
            slide = max(group, key=lambda slide: slide.letters)
            slide.spans = sorted(span for slide in group for span in slide.spans)
            same = next((kept for kept in self.slides if alike(kept, slide)
                         and self._only_ticked(kept, slide, ticking)), None)
            if same is None:
                self.slides.append(slide)
                continue
            if slide.letters > same.letters:
                _take_picture(same, slide)
            same.spans = sorted(same.spans + slide.spans)

    def _only_ticked(self, one: DeckSlide, other: DeckSlide, ticking: np.ndarray) -> bool:
        """Whether two pictures differ only in readings, and by the pointer."""
        found = self._crosshairs(one, other)
        if found is None:
            return False
        elsewhere = found[1] & ~ticking
        if not elsewhere.any():
            return True
        patches = self._compare(one, other, elsewhere)
        return len(patches) <= 2 and not any(
            patch.is_replaced or not _pointer_sized(patch, ticking.shape[1]) for patch in patches)

    def _crosshairs(
        self, one: DeckSlide, other: DeckSlide
    ) -> tuple[list[int], np.ndarray] | None:
        """How far along the crosshairs are that only one of two pictures has,
        and the pixels of the readings that differ; None when the pictures
        differ by more than that."""
        # Their lettering first: it is quick, and most pairs differ there.
        missing = [(part.text & ~whole.text_reach, _READING_LETTERS * part.letters)
                   for part, whole in ((one, other), (other, one))]
        lines = 2 * _CROSSHAIR_THICK * sum(one.small.shape[:2])  # count as lettering too
        if any(_count(lost) > most + lines for lost, most in missing):
            return None
        pictures = one.small.open(), other.small.open()
        difference = _difference(*pictures)
        judged = np.unpackbits(~self._left_out(one, other), count=difference.size)
        difference[judged.reshape(difference.shape) == 0] = 0
        faint, rest = difference > _CROSSHAIR_FAINT, _clear(difference)
        down, along = _thin_lines(faint), _thin_lines(faint.T)
        beside = np.ones_like(rest)
        for line in down:
            beside[max(0, line.start - 1):line.stop + 1] = False
        for line in along:
            beside[:, max(0, line.start - 1):line.stop + 1] = False
        rest &= beside
        if (rest.sum() > _READINGS * rest.size
                or any(_count(lost & np.packbits(beside)) > most for lost, most in missing)):
            return None
        nothing = np.zeros_like(rest)
        if any(patch.height > _READING_HEIGHT * rest.shape[1]
               for patch in _patches(rest, nothing, nothing, *pictures)):
            return None
        if not 1 <= len(down) <= 2 or not 1 <= len(along) <= 2:
            return [], rest  # no line moved, or it is a table
        return [line.start for line in along if any(
            faint[row, :line.start].any() and faint[row, line.stop:].any()
            and faint[:row.start, line].any() and faint[row.stop:, line].any()
            for row in down)], rest

    def _same_slide(self, old: DeckSlide, new: DeckSlide) -> bool:
        """Whether a slide was shown before, perhaps with less on it: then
        `old` takes the fuller picture."""
        if self._shows_all_of(new, old):
            if new.letters > old.letters and self._shows_all_of(old, new):
                _take_picture(old, new)  # they only differ where it was left out
            return True
        if (old.letters >= _SAME_SLIDE * new.letters
                and self._shows_all_of(old, new)):
            _take_picture(old, new)
            return True
        return False

    def _shows_all_of(self, part: DeckSlide, whole: DeckSlide) -> bool:
        """Whether `whole` is `part`, or `part` with more added on its empty
        background, as a build-up adds lines and pictures."""
        settings = self.settings
        missing = part.text & ~whole.text_reach
        # Most pairs are plainly different, and this is asked of every pair: a
        # quick answer where no webcam or clip could change it.
        excusable = min(part.played, whole.played) + self._webcam_pixels
        if _count(missing) > _allowed(part.letters, settings) + excusable:
            return False
        judged = ~self._left_out(part, whole)
        if _count(missing & judged) > _allowed(_count(part.text & judged), settings):
            return False
        shape = part.small.shape[:2]
        moved = _moved(whole.small.open(), part.small.open())
        moved &= np.unpackbits(judged, count=moved.size).reshape(shape).astype(bool)
        if moved.sum() > _MOST_OF_THE_PICTURE * moved.size:
            return False
        content = part.content & judged
        if _count(np.packbits(moved) & content) > _allowed(_count(content), settings):
            return False
        # A few letters put for others are less than that.
        return not any(patch.is_replaced for patch in self._compare(part, whole, moved))

    @staticmethod
    def _compare(one: DeckSlide, other: DeckSlide, changed: np.ndarray) -> list[_Patch]:
        """The separate places in `changed`, looked at closely where it matters."""
        before, after = (np.unpackbits(slide.text, count=changed.size).reshape(changed.shape)
                         .astype(bool) for slide in (one, other))
        patches = _patches(changed, before, after, one.small.open(), other.small.open())
        if any(patch.is_replaced for patch in patches):
            return patches
        unsure = [patch for patch in patches
                  if patch.on_lettering and _pointer_sized(patch, changed.shape[1])]
        if unsure:
            pictures = one.image, other.image
            for patch in unsure:
                patch.look_closer(*pictures, pictures[0].shape[1] // changed.shape[1])
        return patches

    def _left_out(self, part: DeckSlide, whole: DeckSlide) -> np.ndarray:
        """Where a difference says nothing: in a webcam picture, also one that
        is only known by its playing on both."""
        left_out = part.playing & whole.playing
        if _count(left_out) > _SMALL_CLIP * 8 * left_out.size:
            left_out = np.zeros_like(left_out)
        for webcam in self._found:
            if webcam.beside(part) and webcam.beside(whole):
                left_out = left_out | webcam.area
        return left_out


# --------------------------------------------------------------------------- #
# Folding
# --------------------------------------------------------------------------- #

def _thin_lines(changed: np.ndarray) -> list[slice]:
    """The rows in which a thin line right across the picture changed."""
    rows = changed.mean(axis=1) >= _CROSSHAIR_LINE
    edges = np.flatnonzero(np.diff(rows, prepend=False, append=False)).tolist()
    return [slice(start, stop) for start, stop in zip(edges[::2], edges[1::2])
            if stop - start <= _CROSSHAIR_THICK]


def _count(bits: np.ndarray) -> int:
    return int(_set_bits(bits).sum())


def _allowed(pixels: int, settings: KeyframeSettings) -> float:
    """How many may differ between two pictures of the same thing."""
    return max(settings.contained_floor, settings.contained_tolerance * pixels)


def _extend(slide: DeckSlide, more: DeckSlide) -> None:
    """The slide on screen goes on, with what `more` shows."""
    _take_picture(slide, more)
    slide.spans[-1] = (slide.spans[-1][0], more.end)


def _take_picture(slide: DeckSlide, other: DeckSlide) -> None:
    for name in ("picture", "small", "text", "text_reach", "content", "playing",
                 "letters", "played"):
        setattr(slide, name, getattr(other, name))


def _joined(
    spans: list[tuple[float, float]], others: list[float]
) -> list[tuple[float, float]]:
    """The spans in order, made one where no other slide began in between."""
    joined: list[tuple[float, float]] = []
    for begin, end in sorted(spans):
        if joined and not any(joined[-1][0] <= other < begin for other in others):
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((begin, end))
    return joined
