"""Transcribes one recording with faster-whisper, in a process of its own.

The pipeline starts it as `python app.py --transcribe <media> ...`. A process per
recording, rather than a call inside the window, means Cancel can stop it at any
moment, the graphics card's memory is given back for certain, and a crash in the
engine cannot take the window with it.

It writes `<media name>.txt`, one subtitle line per line, and `<media name>.srt`,
the same lines with their times. Progress goes to stdout as PROGRESS_PREFIX
lines, and the reason for a failure as a line starting with ERROR_PREFIX.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import types
from collections.abc import Callable, Collection, Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from .downloads import GPU_LIBRARIES, hold_downloads, installed_models

TRANSCRIBE_FLAG = "--transcribe"
PROGRESS_PREFIX = "WHISPER_PROGRESS:"
ERROR_PREFIX = "ERROR:"

SAMPLE_RATE = 16_000

# A subtitle line ends where a sentence does, however short...
_SENTENCE_ENDS = tuple("。？！.?!")
# ...but not at a full stop after "U.S." or "Dr.", anywhere...
_ABBREVIATION = re.compile(
    r"[^\W\d_]\.[^\W\d_]|^(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|Mt|vs|Inc|Ltd|Co|Corp|Fig|Eq)\.$")
# ...nor after the "F." of "John F. Kennedy", known from the name before it
# ("The answer is B." does end)...
_INITIAL = re.compile(r"[A-Z]\.")
# ...nor where the speaker trails off ("and then... we"), which is no end of a
# sentence, only a pause in one...
_TRAILING = ("..", "…")
# ...at any punctuation once it has lasted this long...
_LINE_SECONDS = 2.0
# ...and at the next word once it has lasted this long, punctuation or not.
# Whisper's own lines run to 30 seconds in Chinese, which would put the words
# under the wrong slide.
_LONGEST_LINE_SECONDS = 8.0
# ...and wherever nothing is said for this long, so that no line spans a
# silence in which the slide may change. Whisper stretches words over the
# short pauses of speech: in a real lecture no gap between words reached one
# second.
_PAUSE_SECONDS = 2.0
_LINE_ENDS = tuple("。？！，；：、.?!,;:…")
# What may follow the punctuation that ends a sentence: 他说：“不行。” ends at ”.
_CLOSING = "\"'”’」』）)]】》"
# Punctuation in a segment that ends a phrase, which the full stops of 3.5倍
# and U.S. do not.
_PHRASE_END = re.compile(r"[。？！，；：、?!,;:…]|(?<![^\W\d_]\.[^\W\d_])\.(?!\w)")

# What a token that is only part of a character turns into.
_BROKEN = "\ufffd"
# From here on, writing has no spaces between words, and a line may end anywhere.
_FIRST_CJK = "\u2e80"
_PIECES = re.compile(r"\s*[^\W\u2e80-\U0010ffff]+[^\w\s]*|\s*\S")

# Whisper takes the prompt for text that came just before, so this sets the style:
# Simplified characters, punctuation, and English words left in English.
CHINESE_PROMPT = (
    "以下是普通话的句子，可能夹杂英文的专有名词和技术术语，请保留英文原文，不要翻译。"
)

# Where to listen for the language: this many half minutes, spread over the file.
# Whisper alone would go by the first, which may be music or another language.
_LANGUAGE_SAMPLES = 5


class TranscriberError(RuntimeError):
    """Something the user can act on, shown to them as it is."""


class Word(NamedTuple):
    start: float
    end: float
    text: str  # with the space before it, where the language has one


class Line(NamedTuple):
    start: float
    end: float
    text: str


# ---------------------------------------------------------------- lines


def split_lines(words: Sequence[Word], cuts: Collection[int] = ()) -> list[Line]:
    """Cut what was said into subtitle lines, at punctuation where there is some.

    Give it every word of the recording at once: Whisper's own segments often
    end in the middle of a sentence, and a line cut there puts half the
    sentence under the next slide. `cuts` are the indexes of the words a line
    must start at all the same: see join_segments.
    """
    lines: list[Line] = []
    current: list[Word] = []
    for index, word in enumerate(words):
        current.append(word)
        following = words[index + 1] if index + 1 < len(words) else None
        lasted = word.end - current[0].start
        # A closing quote on its own ends a line if what it closes does.
        at = index - 1 if index and _closes(word.text) else index
        said = words[at].text.strip().rstrip(_CLOSING)
        before = words[at - 1].text.strip() if at else ""
        ends = not said.endswith(".") or not (
            _ABBREVIATION.search(said) or _INITIAL.fullmatch(said) and before[:1].isupper())
        if following is None or index + 1 in cuts or (
            not _one_token(word.text, following.text)
            and not _closes(following.text)
            and (
                ends and said.endswith(_SENTENCE_ENDS) and not said.endswith(_TRAILING)
                or lasted >= _LONGEST_LINE_SECONDS
                or ends and lasted >= _LINE_SECONDS and said.endswith(_LINE_ENDS)
                or following.start - word.end >= _PAUSE_SECONDS
            )
        ):
            text = "".join(part.text for part in current).replace(_BROKEN, "").strip()
            if text:
                lines.append(Line(current[0].start, word.end, text))
            current = []
    return lines


def _one_token(before: str, after: str) -> bool:
    """Whether two pieces are written together, such as "3." and "5" or "DN" and
    "A", so that a line must not end between them."""
    return (
        bool(before) and bool(after)
        and before[-1] < _FIRST_CJK and not before[-1].isspace()
        and after[0] < _FIRST_CJK and after[0].isalnum()
    )


def _closes(text: str) -> bool:
    """Whether a piece is only a closing quote or bracket, which stays on the
    line of what it closes."""
    return bool(text.strip()) and not text.strip().strip(_CLOSING)


def timed_words(text: str, start: float, end: float, words: Sequence[Word]) -> list[Word]:
    """The words of one segment, with their times.

    faster-whisper stops timing a segment at a broken character. Nothing said may
    go missing for that, so the words are then spread evenly over the segment.
    """
    if "".join(word.text for word in words).strip() == text.strip():
        return list(words)
    pieces = _PIECES.findall(text.replace(_BROKEN, " "))
    each = (end - start) / max(1, len(pieces))
    return [Word(start + number * each, start + (number + 1) * each, piece)
            for number, piece in enumerate(pieces)]


class Segment(NamedTuple):
    start: float
    end: float
    text: str
    words: list[Word]  # from timed_words


def join_segments(segments: Iterable[Segment]) -> tuple[list[Word], set[int]]:
    """The words of all of Whisper's segments in one run, for split_lines, and
    the indexes of those a line must start at.

    An edge between segments is no reason to end a line, with two exceptions.
    Where Chinese lost its punctuation, the edge is the only place a phrase is
    known to end: that is, between two segments without punctuation, or next
    to one that runs on without it for as long as a line may last. One short
    segment without punctuation amid punctuated text is only half a sentence.
    And where Whisper heard a silence between two segments, the word times may
    not show it: they are stretched over pauses, or spread evenly.

    Across an edge, two Latin words or numbers get the space that Chinese text
    leaves out, so that they neither read nor count as one.
    """
    said: list[Word] = []
    cuts: set[int] = set()
    previous: Segment | None = None
    for segment in segments:
        words = list(segment.words)
        if not words:
            continue
        if previous is not None:
            before, after = said[-1].text, words[0].text
            if (before and before[-1] < _FIRST_CJK and before[-1].isalnum()
                    and after and after[0] < _FIRST_CJK and after[0].isalnum()):
                words[0] = words[0]._replace(text=" " + after)
            if (segment.start - previous.end >= _PAUSE_SECONDS
                    or _bare(previous) and _bare(segment)
                    or _bare(previous, long=True) or _bare(segment, long=True)):
                cuts.add(len(said))
        said += words
        previous = segment
    return said, cuts


def _bare(segment: Segment, long: bool = False) -> bool:
    """Whether a segment is without punctuation (and, if `long`, lasts as long
    as a line may)."""
    return (not _PHRASE_END.search(segment.text)
            and (not long or segment.end - segment.start >= _LONGEST_LINE_SECONDS))


def in_order(lines: Iterable[Line]) -> list[Line]:
    """The lines with no two on screen at once. Whisper's times can overlap where
    it was unsure, and then the later line is the one to believe."""
    ordered: list[Line] = []
    for line in lines:
        if ordered:
            before = ordered[-1]
            line = line._replace(start=max(line.start, before.start))
            ordered[-1] = before._replace(end=min(before.end, line.start))
        ordered.append(line._replace(end=max(line.end, line.start)))
    return ordered


def to_srt(lines: Iterable[Line]) -> str:
    return "".join(
        f"{number}\n{_timestamp(line.start)} --> {_timestamp(line.end)}\n{line.text}\n\n"
        for number, line in enumerate(lines, start=1)
    )


def _timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    minutes, milliseconds = divmod(milliseconds, 60_000)
    hours, minutes = divmod(minutes, 60)
    whole, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole:02d},{milliseconds:03d}"


# ---------------------------------------------------------------- engine


def carry_prompt(
    prompt: Sequence[int],
    previous: Sequence[int],
    limit: int,
    decode: Callable[[list[int]], str],
) -> list[int]:
    """The prompt, then as much of what was just said as still fits in `limit`."""
    prompt = list(prompt)[-limit:]
    room = limit - len(prompt)
    recent = list(previous)[-room:] if room else []
    # One Chinese character can be several tokens: do not start in the middle.
    while recent and decode(recent[:4]).startswith(_BROKEN):
        recent = recent[1:]
    if went_wrong(decode(recent[-100:]).lstrip(_BROKEN)):
        recent = []
    return prompt + recent


def went_wrong(text: str) -> bool:
    """Whether what was just said should not be shown to Whisper.

    Whisper writes on in the style of what it is shown. Once a stretch comes out
    as one long run without punctuation, or with broken characters for it, so
    does the rest of the recording. Without that stretch, the prompt sets the
    style again.
    """
    return _BROKEN in text or (
        len(text) >= 40 and not any(mark in text for mark in _LINE_ENDS))


def import_engine():
    """faster-whisper's model class.

    It loads PyAV on the way, to read files with, which the app does with ffmpeg
    instead. The installed app leaves PyAV out: its 80 MB hold x264 and x265,
    whose GPL would then cover the whole app. An empty stand-in satisfies it.
    """
    if "av" not in sys.modules and importlib.util.find_spec("av") is None:
        sys.modules["av"] = types.ModuleType("av")
    from faster_whisper import WhisperModel

    return WhisperModel


def _load_model(path: Path, device: str, compute_type: str, prompt: str | None):
    WhisperModel = import_engine()

    class Engine(WhisperModel):
        """faster-whisper, made to listen the way OpenAI's own program does."""

        prompt: str | None = None

        def get_prompt(self, tokenizer, previous_tokens, *args, **kwargs):
            """Show Whisper the prompt before every half minute, not just the first.

            faster-whisper has no setting for this that works. Its `initial_prompt`
            is soon pushed out by what was said since, after which Chinese comes
            out without punctuation; its `hotwords` leave a long prompt's text too
            little room, so sentences go missing and others repeat endlessly.
            """
            if self.prompt:
                # 223 of Whisper's 448 tokens, as OpenAI's own program does it.
                previous_tokens = carry_prompt(
                    tokenizer.encode(" " + self.prompt.strip()), previous_tokens,
                    self.max_length // 2 - 1, tokenizer.decode)
            return super().get_prompt(tokenizer, previous_tokens, *args, **kwargs)

        def add_word_timestamps(self, segments, *args, **kwargs):
            """Time the words without letting that change what is heard.

            Given words, faster-whisper listens on from the end of the last one
            rather than from where Whisper stopped. On real lectures that cost a
            50-minute recording its punctuation from the 15th minute on, so the
            words are kept aside, for split_lines, and it goes on without them.
            """
            timed = copy.deepcopy(segments)
            last = super().add_word_timestamps(timed, *args, **kwargs)
            self.words_at = {
                segment["start"]: words["words"]
                for group, timed_group in zip(segments, timed)
                for segment, words in zip(group, timed_group)
            }
            for group in segments:
                for segment in group:
                    segment["words"] = []
            return last

    engine = Engine(
        str(path), device=device, compute_type=compute_type,
        # One thread per core: a second one on the same core only gets in the way.
        cpu_threads=max(2, (os.cpu_count() or 4) // 2),
    )
    engine.prompt = prompt
    return engine


def _use_gpu_libraries(directory: Path) -> bool:
    """Let the engine find cuBLAS. False when it is not on this computer."""
    if all((directory / name).is_file() for name in GPU_LIBRARIES):
        os.environ["PATH"] = f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(directory))
        return True
    return all(shutil.which(name) for name in GPU_LIBRARIES)


def _ways_to_run(device: str, libraries: Path) -> list[tuple[str, str]]:
    """Device and number format to try, fastest first. The processor always works."""
    ways = []
    if device != "cpu" and _use_gpu_libraries(libraries):
        import ctranslate2

        try:
            if ctranslate2.get_cuda_device_count():
                able = ctranslate2.get_supported_compute_types("cuda")
                # The second takes about half the memory, for a small card.
                ways = [("cuda", kind) for kind in ("float16", "int8_float16", "int8")
                        if kind in able][:2]
        except (RuntimeError, ValueError):
            pass  # no usable card after all
    return [*ways, ("cpu", "int8")]


def read_audio(media: Path):
    """The sound of a file as Whisper wants it: 16 kHz, one channel.

    Read with the ffmpeg the app needs anyway. faster-whisper would use a
    library of its own, whose current version it does not work with.

    Where the sound track has a gap, as after a break in a recording, there is silence
    for as long. Left out, all that is said after it would get too early a time, and go
    to the wrong slide.
    """
    import numpy as np

    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(media),
         "-vn", "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(SAMPLE_RATE),
         "-f", "s16le", "-"],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    # FFmpeg can fail after emitting audio. Accepting that prefix would leave
    # a transcript that later runs mistake for a completed recording.
    if result.returncode or not result.stdout:
        said = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise TranscriberError(
            (f"Could not finish reading audio from {media.name}" if result.stdout
             else f"No sound could be read from {media.name}")
            + (f": {said[-1].strip()}" if said else ".")
        )
    return np.frombuffer(result.stdout, np.int16).astype(np.float32) / 32768.0


def transcribe(
    media: Path, model: str, language: str | None, prompt: str | None, device: str = "auto"
) -> list[Line]:
    with hold_downloads(model) as place:
        path = place / "models" / model
        if path not in [found.path for found in installed_models(place / "models")]:
            raise TranscriberError(
                f"The speech model {model} is not on this computer. Download it in the "
                "window, under Whisper model."
            )
        return _transcribe_file(media, path, place / "gpu", language, prompt, device)


def _transcribe_file(
    media: Path, path: Path, libraries: Path, language: str | None, prompt: str | None, device: str
) -> list[Line]:
    audio = read_audio(media)
    ways = _ways_to_run(device, libraries)
    for position, (device, compute_type) in enumerate(ways):
        where = "graphics card" if device == "cuda" else "processor"
        _say(f"Running on the {where} ({compute_type}).")
        try:
            # A call of its own, so that a model that failed is gone, with the memory
            # it held, before the next one is loaded.
            return _transcribe_on(device, compute_type, path, audio, language, prompt)
        except (RuntimeError, ValueError) as error:
            # Too little graphics memory, most often, and that can show up part
            # of the way through. Starting again is slower than failing is useful.
            if position + 1 == len(ways):
                raise
            _say(f"That did not work ({error}). Trying another way.")
    raise AssertionError("unreachable: the processor is always tried")


def _transcribe_on(
    device: str, compute_type: str, path: Path, audio, language: str | None, prompt: str | None
) -> list[Line]:
    model = _load_model(path, device, compute_type, prompt)
    if language is None:
        language, share = find_language(model, audio)
        _say(f"Language detected: {language} ({share:.0%} sure).")
        if language == "zh" and not prompt:
            model.prompt = CHINESE_PROMPT
    return _transcribe_with(model, audio, language)


def find_language(model, audio) -> tuple[str, float]:
    """The language most of a recording is in, and how sure that is."""
    window = 30 * SAMPLE_RATE
    last = max(0, len(audio) - window)
    # In the middle of each fifth, so neither an intro nor the credits count for more.
    starts = sorted({int(last * (2 * number + 1) / (2 * _LANGUAGE_SAMPLES))
                     for number in range(_LANGUAGE_SAMPLES)}) if last else [0]
    votes: dict[str, float] = {}
    for start in starts:
        _, _, probabilities = model.detect_language(audio=audio[start:start + window])
        for language, probability in probabilities:
            votes[language] = votes.get(language, 0.0) + probability / len(starts)
    return max(votes.items(), key=lambda vote: vote[1])


def _transcribe_with(model, audio, language: str) -> list[Line]:
    segments, info = model.transcribe(
        audio, language=language, beam_size=5, word_timestamps=True)
    heard: list[Segment] = []
    reported = -1
    for segment in segments:
        words = [Word(word["start"], word["end"], word["word"])
                 for word in model.words_at.get(segment.start, ())]
        heard.append(Segment(segment.start, segment.end, segment.text,
                             timed_words(segment.text, segment.start, segment.end, words)))
        percent = min(100, int(segment.end / max(info.duration, 0.1) * 100))
        if percent > reported:
            reported = percent
            _say(f"{PROGRESS_PREFIX} {percent}%")
    # Whole, not segment by segment: see split_lines.
    return in_order(split_lines(*join_segments(heard)))


def _say(message: str) -> None:
    print(message, flush=True)


def worker_command() -> list[str]:
    """How to start this module: the app's own .exe, or app.py from the source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, TRANSCRIBE_FLAG]
    return [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), TRANSCRIBE_FLAG]


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog=f"app.py {TRANSCRIBE_FLAG}")
    parser.add_argument("media", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output_dir", type=Path, required=True)
    parser.add_argument("--language")
    parser.add_argument("--initial_prompt")
    parser.add_argument("--device", choices=("auto", "cpu"), default="auto")
    options = parser.parse_args(arguments)
    if hasattr(sys.stdout, "reconfigure"):
        # The pipeline reads UTF-8. The installed app is deaf to PYTHONIOENCODING,
        # and a file name this Windows' code page lacks would even crash it.
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        lines = transcribe(options.media, options.model, options.language,
                           options.initial_prompt, options.device)
        stem = options.output_dir / options.media.stem
        # Not with_suffix: a name such as "Lecture 1.5" would lose its end.
        Path(f"{stem}.srt").write_text(to_srt(lines), encoding="utf-8")
        Path(f"{stem}.txt").write_text(
            "".join(f"{line.text}\n" for line in lines), encoding="utf-8")
    except Exception as error:  # noqa: BLE001 - the window shows this line, not a traceback
        _say(f"{ERROR_PREFIX} {error or type(error).__name__}")
        return 1
    return 0
