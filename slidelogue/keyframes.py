"""Pull clean slide images out of a lecture video.

Two kinds of video are handled, chosen by `KeyframeSettings.presenter`:

- Ordinary slides (the default, `SLIDES`): a screen recording or slide deck,
  perhaps with a webcam picture in a corner and a mouse pointer. Which frames
  are its slides is worked out in `deck_slides`.
- A presenter standing in front of the slides (`PRESENTER`), described below.

Images are saved at the video's own resolution, up to `output_width`, while
everything is judged on a copy shrunk to `width`, which keeps it quick.

Presenter videos show a teacher keyed in front of slides that build up line by
line. A plain "save a frame when the picture changes" approach fails twice
over: the teacher moving is the biggest change on screen, and wherever they
stand or point, the text behind them is lost.

So the video is read as a series of slide states instead:

1. Sample a frame every `interval` seconds.
2. Mask the teacher in each frame without relying on their clothes, which change
   from lesson to lesson: find their face by skin colour, take a shoulder-wide
   column from above it to the bottom edge, and join any hand outside that
   column to their body (the pointing arm).
3. Start a new state whenever slide text appears or disappears in a part of
   the picture that no one covers, so their moving never counts as a change.
4. For each state, rebuild every pixel from the frames in which they were not in
   front of it (the median of those samples). Text they covered for part of the
   state comes back as long as they moved off it at some point.
5. Fold states of the same slide together: a slide that builds up line by line,
   or that they return to later, is kept once, as complete as any of its
   appearances allow, with the time it was on screen.

Only numpy and the ffmpeg already needed for Whisper are used.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import uuid
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Iterator

import numpy as np

LogCallback = Callable[[str], None]
StopCheck = Callable[[], bool]

FRAMES_DIRNAME = "frames"

_SIZE_PATTERN = re.compile(r"Video:.*?(\d{2,5})x(\d{2,5})")
_DURATION_PATTERN = re.compile(r"Duration: (\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


class KeyframesCancelled(RuntimeError):
    """Raised when the caller asks to stop mid-video."""


@dataclass(frozen=True)
class KeyframeSettings:
    interval: float = 1.0          # seconds between samples
    width: int = 640               # analysis width
    output_width: int = 1920       # saved images are at most this wide, never wider than the video
    presenter: bool = False        # a teacher stands in front of the slides: remove them
    text_contrast: int = 120       # summed RGB a stroke differs from its surroundings by
    change_pixels: float = 0.0006  # share of the picture that must change for a new state
    # Plain slides only: a slide that is a picture rather than text changes
    # this share of the picture, which text strokes alone would miss.
    change_share: float = 0.02
    max_samples: int = 8           # frames kept per state for the median
    min_state_seconds: float = 2.0
    # How strictly a slide must show everything an earlier one did to be taken
    # for its build-up: strokes may move by `contained_reach` pixels, and this
    # share of them (but at least `contained_floor`) may be missing. Two slides
    # of one template with different words miss 0.6% or more; a real build-up
    # misses next to nothing.
    contained_reach: int = 1
    contained_tolerance: float = 0.003
    contained_floor: int = 20


# Ordinary slides: the default.
SLIDES = KeyframeSettings()
# A teacher keyed in front of slides that build up line by line. The teacher
# hides text, so a slide is rebuilt from many samples and judged more loosely. Kept
# to 1280 wide: every sample of a state is held at that size for the median.
PRESENTER = replace(
    SLIDES,
    presenter=True,
    output_width=1280,
    max_samples=32,
    contained_reach=2,
    contained_tolerance=0.015,
    contained_floor=80,
)


@dataclass
class SlideState:
    start: float
    end: float
    frames: list[np.ndarray]   # at output size
    masks: list[np.ndarray]    # the rest at analysis size
    tight: list[np.ndarray]
    image: np.ndarray | None = None
    text: np.ndarray | None = None
    unseen: np.ndarray | None = None  # pixels the teacher never uncovered
    shown_again: list[tuple[float, float]] = field(default_factory=list)
    hidden_share: float = 0.0  # share of the picture they never uncovered
    # Worked out once per image by _refresh, for the comparisons.
    small: np.ndarray | None = None        # the image at analysis size
    text_reach: np.ndarray | None = None   # text, spread by contained_reach
    unseen_reach: np.ndarray | None = None


# --------------------------------------------------------------------------- #
# Reading frames
# --------------------------------------------------------------------------- #

def _probe_video(video: Path) -> tuple[int, int, float | None]:
    """Width and height of the first video stream, and the length in seconds
    if known, read from ffmpeg's banner.

    ffmpeg prints the stream line and exits with an error because no output was
    named; that is expected and only the banner is wanted.
    """
    probe = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(video)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        **_hidden_window(),
    )
    match = _SIZE_PATTERN.search(probe.stderr)
    if not match:
        raise RuntimeError(f"ffmpeg did not report a video size for {video}")
    length = _DURATION_PATTERN.search(probe.stderr)
    duration = None
    if length:
        hours, minutes, seconds = length.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return int(match.group(1)), int(match.group(2)), duration


def _hidden_window() -> dict:
    """Keep ffmpeg from flashing a console window when run from the Windows app."""
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": flag} if flag else {}


def frame_size(source_w: int, source_h: int, settings: KeyframeSettings) -> tuple[int, int]:
    """The size frames are read and saved at: the video's own, or `output_width`
    if that is less, give or take the few pixels that make it a whole multiple
    of the size it is analysed at, so shrinking is exact."""
    width = min(source_w, settings.output_width)
    while width % analysis_factor(width, settings):
        width -= 1
    factor = analysis_factor(width, settings)
    height = max(1, round(source_h * width / source_w / factor))
    return width, height * factor


def analysis_factor(width: int, settings: KeyframeSettings) -> int:
    """How many times smaller than a frame `width` wide it is analysed: what
    brings it nearest to `settings.width`."""
    return max(1, int(width / settings.width + 0.5))


def shrink(frame: np.ndarray, factor: int) -> np.ndarray:
    """The frame at 1/factor size, each pixel the average of the block it covers."""
    if factor == 1:
        return frame
    h, w = frame.shape[0] // factor, frame.shape[1] // factor
    # Adding strided slices is many times quicker than numpy's sum over a
    # reshaped block axis, and this runs on every sample.
    total = np.zeros((h, w) + frame.shape[2:], np.uint16)
    for dy in range(factor):
        for dx in range(factor):
            total += frame[dy:h * factor:factor, dx:w * factor:factor]
    return (total // (factor * factor)).astype(np.uint8)


def _enlarge(mask: np.ndarray, factor: int) -> np.ndarray:
    """A mask at analysis size blown up to output size (the last two axes)."""
    if factor == 1:
        return mask
    return np.repeat(np.repeat(mask, factor, axis=-2), factor, axis=-1)


def sample_frames(video: Path, settings: KeyframeSettings) -> Iterator[tuple[float, np.ndarray]]:
    """Yield (seconds, RGB frame at output size) every `settings.interval` seconds.

    Raises RuntimeError once the frames run out if ffmpeg failed, gave no frame
    at all, or stopped well short of the length the file claims, so a partial
    set is never taken for the whole video. The last matters most: on an mp4
    cut short by an interrupted download, ffmpeg reports "partial file" but
    still exits 0.
    """
    source_w, source_h, duration = _probe_video(video)
    width, height = frame_size(source_w, source_h, settings)
    command = [
        "ffmpeg", "-v", "error", "-i", str(video),
        "-vf", f"fps=1/{settings.interval},scale={width}:{height}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    frame_bytes = width * height * 3
    # Errors go to a file rather than a pipe: a pipe nobody reads until the end
    # could fill up and stall ffmpeg.
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=errors, **_hidden_window()
        )
        assert process.stdout is not None
        index = 0
        finished = False
        try:
            while True:
                chunk = process.stdout.read(frame_bytes)
                if len(chunk) < frame_bytes:
                    break
                frame = np.frombuffer(chunk, np.uint8).reshape(height, width, 3)
                yield index * settings.interval, frame
                index += 1
            finished = True
        finally:
            process.stdout.close()
            if not finished:
                process.kill()  # the caller stopped early, e.g. cancelled
            returncode = process.wait()
        reached = index * settings.interval
        if returncode != 0:
            problem = f"ffmpeg stopped with exit code {returncode} after {index} frames"
        elif index == 0:
            problem = "ffmpeg read no frames"
        elif duration and reached < duration - max(3 * settings.interval, 0.02 * duration):
            problem = f"ffmpeg stopped at {_timestamp(reached)} of {_timestamp(duration)}"
        else:
            return
        errors.seek(0)
        tail = _tail(errors.read())
        raise RuntimeError(f"{problem} in {video.name}" + (f": {tail}" if tail else ""))


def _tail(output: bytes, lines: int = 5) -> str:
    """The last few lines ffmpeg printed, on one line."""
    text = output.decode("utf-8", errors="replace").strip()
    return " | ".join(text.splitlines()[-lines:])


# --------------------------------------------------------------------------- #
# Masks
# --------------------------------------------------------------------------- #

def _box_sum(mask: np.ndarray, ry: int, rx: int) -> np.ndarray:
    """Count of set pixels in a (2ry+1) x (2rx+1) box around each pixel."""
    padded = np.pad(mask.astype(np.int64), ((ry + 1, ry), (rx + 1, rx)))
    integral = padded.cumsum(0).cumsum(1)
    h, w = mask.shape
    return (
        integral[2 * ry + 1:2 * ry + 1 + h, 2 * rx + 1:2 * rx + 1 + w]
        - integral[:h, 2 * rx + 1:2 * rx + 1 + w]
        - integral[2 * ry + 1:2 * ry + 1 + h, :w]
        + integral[:h, :w]
    )


def dilate(mask: np.ndarray, ry: int, rx: int) -> np.ndarray:
    return _box_sum(mask, ry, rx) > 0


def _skin(frame: np.ndarray) -> np.ndarray:
    """Face and hands, but not a bright orange or red top: skin keeps green well
    above blue and not far behind red."""
    r, g, b = (frame[..., i].astype(np.int16) for i in range(3))
    return (r > 90) & (r - g > 12) & (r - g < 80) & (g - b > -5) & (r - b > 25)


def teacher_masks(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(generous, tight) masks of the teacher, whatever they are wearing.

    Clothes change from lesson to lesson, so they are not looked for. The face
    is: the face-sized patch with the most skin. The body is taken to be a
    shoulder-wide column from just above the face to the bottom edge, and a
    hand outside that column is joined to it by everything between the two
    (the arm, whatever its sleeve). Warm pixels (a bright orange or red top)
    are added in case they are wearing one.

    The generous mask is what slides are normally rebuilt from: too large a
    mask only costs samples. The tight one covers just skin and warm clothing
    and fills in what they never moved far enough away from for the generous one.
    """
    h, w = frame.shape[:2]
    unit = max(1, w // 320)
    skin = _skin(frame)
    skin = _box_sum(skin, 2 * unit, 2 * unit) >= 10 * unit * unit
    warm = _warm(frame)
    warm = _box_sum(warm, 3 * unit, 3 * unit) >= 12 * unit * unit
    tight = dilate(skin | warm, 3 * unit, 3 * unit)

    generous = np.zeros((h, w), bool)
    face_h, face_w = int(0.075 * h), int(0.035 * w)
    density = _box_sum(skin, face_h, face_w)
    fy, fx = np.unravel_index(int(density.argmax()), density.shape)
    if density[fy, fx] >= 0.25 * (2 * face_h + 1) * (2 * face_w + 1):
        top = max(0, fy - int(0.2 * h))
        half = int(0.17 * w)
        left, right = max(0, fx - half), min(w, fx + half)
        generous[top:, left:right] = True
        shoulder = min(h, fy + int(0.3 * h))
        reach = int(0.07 * h)
        hands = dilate(skin, reach, reach // 2)
        hands[:, left:right] = False
        hands[shoulder:] = False
        if hands.any():
            # Everything between a hand and the body, from the hand down to the
            # shoulder: the arm, at any angle.
            cols = np.arange(w)[None, :]
            left_side = hands & (cols < left)
            right_side = hands & (cols >= right)
            arm = np.zeros_like(generous)
            if left_side.any():
                arm |= np.maximum.accumulate(left_side, axis=1) & (cols < left)
            if right_side.any():
                arm |= np.maximum.accumulate(right_side[:, ::-1], axis=1)[:, ::-1] & (cols >= right)
            arm = np.maximum.accumulate(arm, axis=0)
            arm[shoulder:] = False
            generous |= arm | hands
    # Anything warm, and a margin round it all.
    generous |= dilate(warm, 10 * unit, 10 * unit)
    generous = dilate(generous, 3 * unit, 3 * unit)
    generous |= tight
    return generous, tight


def _warm(frame: np.ndarray) -> np.ndarray:
    r, g, b = (frame[..., i].astype(np.int16) for i in range(3))
    return (r > 90) & (r - b > 40) & (r - g > 25)


def text_mask(frame: np.ndarray, settings: KeyframeSettings) -> np.ndarray:
    """Letter strokes: pixels that stand out from their surroundings.

    Contrast rather than brightness, so a filled box counts by its lettering and
    not by its area: two slides with boxes in the same place but different words
    must not look alike. With a presenter, warm pixels are taken for the teacher
    (skin, warm-coloured clothing); ordinary slides may well have
    red or orange lettering, so there they count, and so does a colour as bright
    as what it is on, such as red on navy.
    """
    if settings.presenter:
        gray = frame.astype(np.int32).sum(axis=2)
        return (_stands_out(gray) > settings.text_contrast) & ~_warm(frame)
    contrast = sum(_stands_out(frame[..., channel]) for channel in range(3))
    return contrast > settings.text_contrast


def _stands_out(values: np.ndarray) -> np.ndarray:
    """How much each pixel differs from the average of those around it.

    Beyond the edge of the picture it goes on as it is at the edge. Taken for
    black there, the border of a light picture stood out as lettering, the
    same in every slide, and two different slides looked alike by it.
    """
    radius = 4
    padded = np.pad(values, radius, mode="edge")
    average = _box_sum(padded, radius, radius)[radius:-radius, radius:-radius] / (2 * radius + 1) ** 2
    return np.abs(values - average)


# --------------------------------------------------------------------------- #
# States
# --------------------------------------------------------------------------- #

def split_states(
    video: Path, settings: KeyframeSettings, should_stop: StopCheck | None = None
) -> Iterator[SlideState]:
    """Cut the video into slide states, each already rebuilt by `compose`.

    A state is composed as soon as the next one starts, so only one state's
    samples are ever held in memory, however long the video. One too short to
    be a slide (a cross-fade between two) is left out.
    """
    current: SlideState | None = None
    previous_text = previous_mask = None

    def finished(state: SlideState) -> bool:
        if state.end - state.start < settings.min_state_seconds:
            return False
        compose(state, settings)
        return True

    # Closed on the way out, so a cancel stops ffmpeg at once.
    with closing(sample_frames(video, settings)) as frames:
        for seconds, frame in frames:
            if should_stop and should_stop():
                raise KeyframesCancelled("Stopped while saving slide images.")
            small = shrink(frame, analysis_factor(frame.shape[1], settings))
            mask, tight = teacher_masks(small)
            text = text_mask(small, settings)
            changed = False
            if previous_text is not None:
                visible = ~(mask | previous_mask)
                # A one-pixel wobble at letter edges is compression, not new text.
                flips = (text ^ previous_text) & visible
                flips &= _box_sum(flips, 1, 1) >= 3
                changed = flips.sum() > settings.change_pixels * flips.size
            if current is None or changed:
                if current is not None and finished(current):
                    yield current
                current = SlideState(seconds, seconds, [], [], [])
            current.end = seconds + settings.interval
            current.frames.append(frame)
            current.masks.append(mask)
            current.tight.append(tight)
            if len(current.frames) > settings.max_samples:
                # Keep an even spread across a long state rather than the start.
                current.frames = current.frames[::2]
                current.masks = current.masks[::2]
                current.tight = current.tight[::2]
            previous_text, previous_mask = text, mask
    if current is not None and finished(current):
        yield current


def compose(state: SlideState, settings: KeyframeSettings) -> None:
    """Rebuild the slide from the samples in which each pixel was uncovered."""
    frames = np.stack(state.frames)                              # n,H,W,3 uint8
    factor = frames.shape[2] // state.masks[0].shape[1]
    clean = np.zeros(frames.shape[1:], np.float32)
    unseen = np.ones(state.masks[0].shape, bool)                 # at analysis size
    # Generous mask first; the tight one only for what that left unseen.
    for masks in (state.masks, state.tight):
        covered = np.stack(masks)                                # n,h,w
        todo = unseen & ~covered.all(axis=0)
        if not todo.any():
            continue
        wide_todo = _enlarge(todo, factor)
        wide_covered = _enlarge(covered, factor)
        clean[wide_todo] = _median_where(frames[:, wide_todo], ~wide_covered[:, wide_todo])
        unseen &= ~todo
    if unseen.any():
        # Where they never moved away, show what was there rather than a hole.
        wide_unseen = _enlarge(unseen, factor)
        clean[wide_unseen] = np.median(frames[:, wide_unseen], axis=0)
    state.image = np.clip(clean, 0, 255).astype(np.uint8)
    # What the generous mask never let through is less certain: other states
    # of the same slide may fill it in better.
    state.unseen = np.stack(state.masks).all(axis=0)
    state.hidden_share = float(unseen.mean())
    _refresh(state, settings)
    state.frames, state.masks, state.tight = [], [], []  # free the samples


# Pixels taken through the median at a time, which bounds its memory at
# full HD: a whole frame at once would need several hundred megabytes.
_MEDIAN_CHUNK = 1 << 17


def _median_where(values: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Per-pixel median over the samples marked valid (each has at least one).

    values: n,p,3 uint8; valid: n,p. Invalid samples are sorted to the end and
    the middle of the valid ones is read off directly, which is far quicker
    than numpy's nanmedian on this shape.
    """
    result = np.empty(values.shape[1:], np.float32)
    for begin in range(0, values.shape[1], _MEDIAN_CHUNK):
        part = slice(begin, begin + _MEDIAN_CHUNK)
        ok = valid[:, part]
        ordered = np.sort(np.where(ok[..., None], values[:, part].astype(np.int16), 999), axis=0)
        count = ok.sum(axis=0)[None, :, None]
        low = np.take_along_axis(ordered, (count - 1) // 2, axis=0)[0]
        high = np.take_along_axis(ordered, count // 2, axis=0)[0]
        result[part] = (low + high) / 2
    return result


def _refresh(state: SlideState, settings: KeyframeSettings) -> None:
    """Work out again what the comparisons need, after the image changed.

    Kept on the state because every state is compared with many others:
    redone per comparison, this was most of the running time.
    """
    assert state.image is not None and state.unseen is not None
    state.small = shrink(state.image, analysis_factor(state.image.shape[1], settings))
    state.text = text_mask(state.small, settings) & ~state.unseen
    reach = settings.contained_reach
    state.text_reach = dilate(state.text, reach, reach)
    state.unseen_reach = dilate(state.unseen, reach, reach)


def _fill_from(state: SlideState, other: SlideState, settings: KeyframeSettings) -> None:
    """Borrow from `other` whatever `state` never got to see."""
    assert state.image is not None and other.image is not None
    assert state.unseen is not None and other.unseen is not None
    borrow = state.unseen & ~other.unseen
    if borrow.any():
        wide = _enlarge(borrow, analysis_factor(state.image.shape[1], settings))
        state.image[wide] = other.image[wide]
    state.unseen = state.unseen & other.unseen
    _refresh(state, settings)


def _contained(
    part: SlideState, whole: SlideState, settings: KeyframeSettings, grows: bool
) -> bool:
    """True when `whole` shows everything `part` did.

    Text `part` shows where `whole` never saw past the teacher is no evidence
    either way, so it is left out of the count. With no more of it than may go
    missing anyway, the text cannot tell. If `part` has text all the same, all
    of it where `whole` never saw, nothing says they are one slide, as with a
    webcam picture in one corner and then the other. Otherwise `part` is
    mostly blank or hidden, and the picture decides: wherever both saw,
    `whole` must look the same as `part`, or, where it `grows` from it in a
    build-up, like `part` with more added on its empty background. Anything
    more lenient would fold one blank-looking slide into any other.
    """
    assert part.text is not None and whole.text_reach is not None
    assert whole.unseen_reach is not None
    judged = part.text & ~whole.unseen_reach
    shown = judged.sum()
    if shown <= settings.contained_floor:
        if part.text.sum() - shown > settings.contained_floor:
            return False  # its text is all where `whole` never saw: nothing to know it by
        return _same_picture(part, whole, settings) and (
            grows or _same_picture(whole, part, settings))
    missing = judged & ~whole.text_reach
    return missing.sum() <= max(settings.contained_floor, settings.contained_tolerance * shown)


def _same_picture(part: SlideState, whole: SlideState, settings: KeyframeSettings) -> bool:
    """Whether, wherever both saw, `whole` is `part` or `part` with more added on
    its empty background, as a build-up adds lines, pictures and boxes: the
    test the deck mode makes of a build-up. Made both ways round, it says the
    two are the same.

    For a state whose text is all where `whole` never saw, such as behind a
    webcam picture in another corner: counted as contained without a look, it
    was folded into a different slide and lent it what it showed there. Where
    the teacher hid all that both could have shown, nothing says they differ.
    """
    from .deck_slides import _MOST_OF_THE_PICTURE, _edges, _moved  # it builds on this module

    assert part.small is not None and whole.small is not None
    assert part.unseen is not None and part.text_reach is not None
    assert whole.unseen_reach is not None
    compared = ~part.unseen & ~whole.unseen_reach
    moved = _moved(whole.small, part.small) & compared
    if moved.sum() > _MOST_OF_THE_PICTURE * compared.sum():
        return False  # another picture altogether, such as the room behind a speaker
    content = (part.text_reach | _edges(part.small)) & compared
    lost = (moved & content).sum()
    return lost <= max(settings.contained_floor, settings.contained_tolerance * content.sum())


def keep_final_states(states: Iterable[SlideState], settings: KeyframeSettings) -> list[SlideState]:
    """One image per slide, as complete as any of its appearances allow.

    Next to each other, a state that adds lines replaces the one before (a
    build-up), and one that adds nothing is the same slide with the teacher
    elsewhere. Further apart, the teacher going back to a slide to review it
    produces a repeat, which is folded into the first appearance and noted in
    `shown_again`. The survivor always borrows what it never saw from the
    state it absorbs.

    Only the slide the state before went into counts as next to it: after a
    repeat, the last slide kept is further back, and merged with it, a slide
    would span the one shown in between.
    """
    kept: list[SlideState] = []
    straight_after: list[bool] = []  # whether each kept slide came right after the one before
    last: SlideState | None = None  # the slide the state before went into
    for state in states:
        if state.end - state.start < settings.min_state_seconds:
            continue  # a cross-fade between two slides, not a slide
        nearby = bool(kept) and kept[-1] is last
        while nearby and _contained(kept[-1], state, settings, grows=True):
            earlier = kept.pop()
            nearby = straight_after.pop()
            _fill_from(state, earlier, settings)
            state.start = earlier.start
            state.shown_again = earlier.shown_again + state.shown_again
        if nearby and _contained(state, kept[-1], settings, grows=False):
            _fill_from(kept[-1], state, settings)
            kept[-1].end = state.end
            last = kept[-1]
            continue
        repeat = next((k for k in kept if _contained(state, k, settings, grows=False)), None)
        if repeat is not None:
            _fill_from(repeat, state, settings)
            repeat.shown_again.append((state.start, state.end))
            last = repeat
            continue
        superseded = next((k for k in kept if _contained(k, state, settings, grows=False)), None)
        if superseded is not None:
            # Back on an earlier slide that has since gained lines: keep its
            # place in the lesson but show it complete.
            _fill_from(state, superseded, settings)
            superseded.image, superseded.unseen = state.image, state.unseen
            superseded.hidden_share = state.hidden_share
            _refresh(superseded, settings)
            superseded.shown_again.append((state.start, state.end))
            last = superseded
            continue
        kept.append(state)
        straight_after.append(nearby)
        last = state
    return kept


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

def _timestamp(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60:02d}m{seconds % 60:02d}s"


def _save_jpeg(image: np.ndarray, path: Path) -> None:
    h, w, _ = image.shape
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-i", "-", "-q:v", "2", str(path)],
        input=image.tobytes(), check=True, **_hidden_window(),
    )


def extract_keyframes(
    video: Path,
    output_directory: Path | None = None,
    settings: KeyframeSettings | None = None,
    on_log: LogCallback | None = None,
    should_stop: StopCheck | None = None,
) -> list[Path]:
    """Write one image per slide state into `<video folder>/frames/`.

    Each file is named after when the slide was on screen, e.g.
    `07 10m40s-11m42s.jpg`, and `frames.json` lists them with every time the
    slide was on screen and how much of the picture the teacher never uncovered,
    so a summary can say where a slide may be incomplete. It also says which of
    the two ways the images were made. Earlier images in the folder are
    replaced; nothing else in it is touched.

    The new set is written beside the folder and only moved into it once it is
    complete, so if ffmpeg fails, the disk fills up or the run is cancelled,
    the earlier images and frames.json are left as they were. frames.json is
    what marks the folder done, so it is moved last, and the folder is tried
    again next time if it did not get that far.
    """
    settings = settings or KeyframeSettings()
    target = output_directory or video.parent / FRAMES_DIRNAME
    log = on_log or (lambda _message: None)
    clean_up(target)

    if settings.presenter:
        states = keep_final_states(split_states(video, settings, should_stop), settings)
    else:
        from .deck_slides import deck_slides  # it builds on this module

        states = deck_slides(video, settings, should_stop)
    target.parent.mkdir(parents=True, exist_ok=True)
    # A plain folder, not tempfile's: on Windows that one is private to this
    # account, and files moved out of it stay so.
    scratch = target.with_name(f".{target.name}-{uuid.uuid4().hex[:8]}")  # see clean_up
    scratch.mkdir()
    try:
        names = _write_set(scratch, video, states, settings)
        _swap_in(scratch, names, target)
    except BaseException:  # Ctrl+C too
        if not any(scratch.glob(f"{_REPLACED_DIRNAME}/*")):
            shutil.rmtree(scratch, ignore_errors=True)
        raise  # otherwise old images could not be put back: do not delete them
    shutil.rmtree(scratch, ignore_errors=True)
    log(f"Saved {len(names)} slide images to {target}")
    return [target / name for name in names]


def clean_up(target: Path) -> None:
    """Remove what runs that were killed halfway left beside the folder; one
    killed while it put its set in place has the earlier images back first."""
    try:
        left = [folder for folder in target.parent.iterdir() if folder.is_dir()
                and re.fullmatch(re.escape(f".{target.name}-") + "[0-9a-f]{8}", folder.name)]
    except OSError:
        return  # no folder yet
    for scratch in left:
        try:
            # The index goes in last, so with it there the set is complete, but
            # for an old image that could not be moved back at the time.
            if not (target / _INDEX_NAME).exists():
                _put_back(scratch, target)
            elif (scratch / _REPLACED_DIRNAME).is_dir():
                index = json.loads((target / _INDEX_NAME).read_text(encoding="utf-8"))
                for name in (entry["file"] for entry in index.get("frames", [])):
                    if not (target / name).exists() and (
                            scratch / _REPLACED_DIRNAME / name).exists():
                        (scratch / _REPLACED_DIRNAME / name).replace(target / name)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue  # the only copy of those images may be in there
        shutil.rmtree(scratch, ignore_errors=True)


def _put_back(scratch: Path, target: Path) -> None:
    """Undo what _swap_in had done when the program was killed."""
    put_aside = scratch / _REPLACED_DIRNAME
    if not put_aside.is_dir():
        return
    old = sorted(put_aside.iterdir(), key=lambda path: path.name == _INDEX_NAME)
    if not old:
        return
    target.mkdir(exist_ok=True)
    index = json.loads((scratch / _INDEX_NAME).read_text(encoding="utf-8"))
    for name in (entry["file"] for entry in index["frames"]):
        # New ones first: an old one may have the same name.
        if (target / name).exists() and not (scratch / name).exists():
            (target / name).replace(scratch / name)
    for path in old:
        path.replace(target / path.name)


def _swap_in(scratch: Path, names: list[str], target: Path) -> None:
    """Put the finished set in place of the one in `target`, all of it or none:
    when a file cannot be moved (open in a viewer, say) or the user stops it
    here, the rest goes back."""
    made = not target.exists()
    put_aside = scratch / _REPLACED_DIRNAME
    moves = []
    if (target / _INDEX_NAME).exists():
        # First out and last in: without it the set does not count as done.
        moves.append((target / _INDEX_NAME, put_aside / _INDEX_NAME))
    moves += [(old, put_aside / old.name) for old in sorted(target.glob("*.jpg"))]
    moves += [(scratch / name, target / name) for name in (*names, _INDEX_NAME)]
    put_aside.mkdir()
    target.mkdir(exist_ok=True)
    try:
        for source, goes_to in moves:
            source.replace(goes_to)
    except BaseException:  # Ctrl+C too
        for source, went_to in reversed(moves):
            try:
                if went_to.exists() and not source.exists():
                    went_to.replace(source)
            except OSError:
                pass  # the drive is gone; extract_keyframes leaves the rest
        if made:
            try:
                target.rmdir()  # only if empty
            except OSError:
                pass
        raise


_INDEX_NAME = "frames.json"
_REPLACED_DIRNAME = "replaced"


def _write_set(folder: Path, video: Path, states: list, settings: KeyframeSettings) -> list[str]:
    """Save the images and frames.json, and return the images' names."""
    index = []
    for number, state in enumerate(states, 1):
        name = f"{number:02d} {_timestamp(state.start)}-{_timestamp(state.end)}.jpg"
        _save_jpeg(state.image, folder / name)
        index.append({
            "file": name,
            "start": round(state.start, 1),
            "end": round(state.end, 1),
            "shown_again": [[round(a, 1), round(b, 1)] for a, b in state.shown_again],
            "hidden_share": round(state.hidden_share, 3),
        })
    (folder / _INDEX_NAME).write_text(
        json.dumps({"video": video.name, "presenter": settings.presenter, "frames": index},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return [entry["file"] for entry in index]
