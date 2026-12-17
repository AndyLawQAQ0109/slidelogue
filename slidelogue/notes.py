"""Slide notes: each slide image followed by what was said while it was shown.

Built from two files the pipeline already writes into a video's folder:
`<name>.srt` (Whisper's timed transcript) and `frames/frames.json` (the slide
images and when each was on screen). The result, `<name>.notes.md`, reads like
a handout, and is meant to be handed to an AI model or a notes app as it is.

`<name>.notes.pdf` is the same handout as a PDF, for dragging into a chat with
an AI model. It is printed from HTML by Edge or Chrome running headless, which
Windows always has, so every script and the slide images come out right
without a PDF library or fonts of our own.

Nothing here needs numpy, Whisper or ffmpeg, so notes can be rebuilt anywhere.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from bisect import bisect_right
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

FRAMES_DIRNAME = "frames"  # keyframes.FRAMES_DIRNAME, kept equal by the tests
NOTES_SUFFIX = ".notes.md"
PDF_SUFFIX = ".notes.pdf"
# A long handout with many slides prints in a few seconds; this only stops a
# browser that hangs.
PRINT_TIMEOUT_SECONDS = 180
# How long a browser that started itself anew may take to show that it is running.
_RELAUNCH_SECONDS = 15
# Before each try to delete what the browser needed for the print.
_CLEANUP_PAUSES = (0, 0.2, 0.5, 1, 2)
# Slide images larger than this are printed from a copy this wide.
PRINT_IMAGE_BYTES = 100_000
PRINT_IMAGE_WIDTH = 1280

# A paragraph is cut once it covers this much speech, so a long slide does not
# become one wall of text, and each paragraph gets its own timestamp.
PARAGRAPH_SECONDS = 60.0
# Without slides, a heading every so often keeps a long recording navigable.
SECTION_SECONDS_WITHOUT_SLIDES = 300.0
# Above this share of the picture never uncovered, the slide is flagged.
HIDDEN_SHARE_WORTH_NOTING = 0.05

_SRT_TIME = re.compile(
    r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})"
)
# Scripts written without spaces between words: Chinese, Japanese, Korean
# punctuation and the like. Joining two such pieces must not add a space.
_NO_SPACE_SCRIPT = re.compile(
    r"[　-〿぀-ヿ㐀-䶿一-鿿豈-﫿＀-￯]"
)


class NotesError(RuntimeError):
    """Raised when the PDF could not be printed."""


class NoBrowserError(NotesError):
    """Raised when there is no Edge or Chrome to print with."""


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    text: str

    @property
    def middle(self) -> float:
        return (self.start + self.end) / 2


@dataclass(frozen=True)
class Slide:
    number: int
    file: str
    intervals: tuple[tuple[float, float], ...]  # first appearance, then repeats
    hidden_share: float = 0.0


@dataclass
class Section:
    """A stretch of the lecture: one slide on screen, or none."""

    slide: Slide | None
    start: float
    end: float
    repeat: bool = False  # the slide was shown before this
    segments: list[Segment] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #

def _seconds(hours: str, minutes: str, seconds: str, fraction: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")) / 1000


def parse_srt(text: str) -> list[Segment]:
    """The cues of an SRT file, in order. Cues without text are dropped."""
    segments: list[Segment] = []
    for block in re.split(r"\n\s*\n", text.lstrip("﻿").replace("\r\n", "\n")):
        lines = [line.strip() for line in block.strip().split("\n")]
        for position, line in enumerate(lines):
            match = _SRT_TIME.search(line)
            if match:
                words = " ".join(part for part in lines[position + 1:] if part)
                if words:
                    groups = match.groups()
                    segments.append(Segment(_seconds(*groups[:4]), _seconds(*groups[4:]), words))
                break
    segments.sort(key=lambda segment: segment.start)
    return segments


def read_slides(frames_directory: Path) -> list[Slide]:
    """The slides in frames.json, numbered in the order they first appeared.

    A missing or unreadable index means no slides, not an error: notes are
    still worth having for a talk without any.
    """
    try:
        index = json.loads((frames_directory / "frames.json").read_text(encoding="utf-8"))
        entries = index["frames"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    slides = []
    for entry in entries:
        try:
            intervals = [(float(entry["start"]), float(entry["end"]))]
            intervals += [(float(a), float(b)) for a, b in entry.get("shown_again", [])]
            hidden = float(entry.get("hidden_share", 0.0))
            slides.append((str(entry["file"]), tuple(intervals), hidden))
        except (KeyError, TypeError, ValueError):
            continue  # one damaged entry should not cost the rest
    slides.sort(key=lambda slide: slide[1][0][0])
    return [Slide(number, file, intervals, hidden)
            for number, (file, intervals, hidden) in enumerate(slides, start=1)]


# --------------------------------------------------------------------------- #
# Lining up words and slides
# --------------------------------------------------------------------------- #

def build_sections(segments: list[Segment], slides: list[Slide]) -> list[Section]:
    """Split the lecture into stretches, each with the slide that was on screen.

    Every time a slide appears starts a stretch, which lasts until the next one
    appears. A sentence belongs to the stretch its middle falls in, so a
    sentence spoken while a slide was still up after its recorded end stays
    with it; one spoken before any slide goes into an opening stretch without
    a slide. A slide on screen while nothing was said is kept with no text.
    """
    if not slides:
        return _sections_without_slides(segments)

    appearances = sorted(
        (start, end, slide, position > 0)
        for slide in slides
        for position, (start, end) in enumerate(slide.intervals)
    )
    sections = [Section(None, 0.0, 0.0)] + [
        Section(slide, start, end, repeat) for start, end, slide, repeat in appearances
    ]
    starts = [start for start, _end, _slide, _repeat in appearances]
    for segment in segments:
        sections[bisect_right(starts, segment.middle)].segments.append(segment)

    merged: list[Section] = []
    for section in sections:
        if section.slide is None and not section.segments:
            continue  # no opening talk before the first slide
        if merged and merged[-1].slide is not None and merged[-1].slide is section.slide:
            # The same slide twice in a row: one stretch, not two headings.
            merged[-1].end = max(merged[-1].end, section.end)
            merged[-1].segments.extend(section.segments)
            continue
        merged.append(section)

    for section in merged:
        if section.segments:
            section.start = min(section.start, section.segments[0].start) \
                if section.slide else section.segments[0].start
            section.end = max(section.end, section.segments[-1].end)
    return merged


def _sections_without_slides(segments: list[Segment]) -> list[Section]:
    sections: list[Section] = []
    for segment in segments:
        if not sections or segment.start - sections[-1].start >= SECTION_SECONDS_WITHOUT_SLIDES:
            sections.append(Section(None, segment.start, segment.end))
        sections[-1].segments.append(segment)
        sections[-1].end = segment.end
    return sections


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #

def format_time(seconds: float) -> str:
    """`04:05`, or `1:02:03` past the hour."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def join_text(pieces: list[str]) -> str:
    """Join transcript pieces, with a space only where the script uses them."""
    text = ""
    for piece in (piece.strip() for piece in pieces):
        if not piece:
            continue
        if text and not (_NO_SPACE_SCRIPT.match(text[-1]) and _NO_SPACE_SCRIPT.match(piece[0])):
            text += " "
        text += piece
    return text


def _paragraphs(segments: list[Segment]) -> list[tuple[float, str]]:
    paragraphs: list[tuple[float, list[str]]] = []
    for segment in segments:
        if not paragraphs or segment.start - paragraphs[-1][0] >= PARAGRAPH_SECONDS:
            paragraphs.append((segment.start, []))
        paragraphs[-1][1].append(segment.text)
    return [(start, join_text(pieces)) for start, pieces in paragraphs]


_WITH_SLIDES = "Each slide is followed by what was said while it was on screen. "
_MISHEARD = "Transcribed with Whisper: names and technical terms may be misheard."


def introduction(sections: list[Section]) -> str:
    if any(section.slide for section in sections):
        return _WITH_SLIDES + _MISHEARD
    return _MISHEARD


def _heading(section: Section, has_slides: bool, number: int) -> str:
    span = f"{format_time(section.start)}–{format_time(section.end)}"
    if section.slide is None:
        return f"Before the first slide · {span}" if has_slides else f"Part {number} · {span}"
    again = " (again)" if section.repeat else ""
    return f"Slide {section.slide.number}{again} · {span}"


def _incomplete_warning(section: Section) -> str | None:
    slide = section.slide
    if slide is None or section.repeat or slide.hidden_share < HIDDEN_SHARE_WORTH_NOTING:
        return None
    return (f"About {slide.hidden_share:.0%} of this slide was never uncovered, "
            "so it may be incomplete.")


def _image_link(slide: Slide) -> str:
    # Spaces and other characters are encoded, so every viewer finds the file.
    return quote(f"{FRAMES_DIRNAME}/{slide.file}")


def render_markdown(title: str, sections: list[Section]) -> str:
    has_slides = any(section.slide for section in sections)
    lines = [f"# {title}", "", f"> {introduction(sections)}", ""]
    for number, section in enumerate(sections, start=1):
        lines += [f"## {_heading(section, has_slides, number)}", ""]
        if section.slide is not None:
            lines += [f"![Slide {section.slide.number}]({_image_link(section.slide)})", ""]
        warning = _incomplete_warning(section)
        if warning:
            lines += [f"*{warning}*", ""]
        for start, text in _paragraphs(section.segments):
            lines += [f"`{format_time(start)}` {text}", ""]
    return "\n".join(lines).rstrip() + "\n"


_PRINT_STYLE = """
@page { margin: 16mm 18mm; }
body { font-family: "Segoe UI", "Microsoft YaHei", "Yu Gothic", "Malgun Gothic",
       sans-serif; font-size: 11pt; line-height: 1.5; color: #1c1c1c; }
h1 { font-size: 20pt; margin: 0 0 4pt; }
.intro { color: #5f5f5f; font-size: 9.5pt; margin: 0 0 14pt; }
section { margin: 0 0 14pt; }
h2 { font-size: 13pt; margin: 14pt 0 6pt; break-after: avoid; }
img { display: block; max-width: 100%; max-height: 120mm; margin: 0 0 8pt;
      border: 1px solid #d6d6d6; break-inside: avoid; }
.warning { font-style: italic; color: #8a5a00; font-size: 9.5pt; }
p { margin: 0 0 6pt; }
time { color: #5f5f5f; font-family: Consolas, monospace; font-size: 9pt;
       margin-right: 6pt; }
"""


def sections_html(
    sections: list[Section], folder: str = "", lazy: bool = False, video: str | None = None
) -> list[str]:
    """The sections as HTML, with slide links made relative to `folder`'s parent
    when the page lives one level up (the course page does).

    `lazy` defers images until they are scrolled to, for a page of many
    lectures; never for printing, which would catch them unloaded. `video` turns
    each time into a link: it is the video's address, up to the second.
    """
    has_slides = any(section.slide for section in sections)
    escape = html.escape
    prefix = quote(folder) + "/" if folder else ""
    parts = []
    for number, section in enumerate(sections, start=1):
        parts.append(f"<section><h2>{escape(_heading(section, has_slides, number))}</h2>")
        if section.slide is not None:
            parts.append(f'<img src="{escape(prefix + _image_link(section.slide))}" '
                         f'alt="Slide {section.slide.number}"'
                         + (' loading="lazy">' if lazy else ">"))
        warning = _incomplete_warning(section)
        if warning:
            parts.append(f'<p class="warning">{escape(warning)}</p>')
        for start, text in _paragraphs(section.segments):
            time = f"<time>{format_time(start)}</time>"
            if video:
                time = f'<a href="{escape(video)}{int(start)}" target="_blank">{time}</a>'
            parts.append(f"<p>{time}{escape(text)}</p>")
        parts.append("</section>")
    return parts


def render_html(title: str, sections: list[Section]) -> str:
    """The handout as a page to print, with images linked like the Markdown's."""
    escape = html.escape
    parts = [
        "<!doctype html>",
        '<html><head><meta charset="utf-8">',
        f"<title>{escape(title)}</title>",
        f"<style>{_PRINT_STYLE}</style></head><body>",
        f"<h1>{escape(title)}</h1>",
        f'<p class="intro">{escape(introduction(sections))}</p>',
        *sections_html(sections),
        "</body></html>",
    ]
    return "\n".join(parts) + "\n"


def notes_path(directory: Path, name: str) -> Path:
    return directory / f"{name}{NOTES_SUFFIX}"


def pdf_path(directory: Path, name: str) -> Path:
    return directory / f"{name}{PDF_SUFFIX}"


def load_sections(directory: Path, name: str) -> list[Section] | None:
    """The folder's lecture as sections, or None when it has no subtitles
    (<name>.srt)."""
    try:
        subtitles = (directory / f"{name}.srt").read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    return build_sections(parse_srt(subtitles), read_slides(directory / FRAMES_DIRNAME))


def write_notes(directory: Path, name: str) -> Path | None:
    """Write `<name>.notes.md` from the folder's subtitles and slides.

    Returns None when there are no subtitles. Written whole or not at all.
    """
    sections = load_sections(directory, name)
    if sections is None:
        return None
    target = notes_path(directory, name)
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(render_markdown(name, sections), encoding="utf-8")
    partial.replace(target)
    return target


# The lines render_markdown writes, see there.
_NOTES_HEADING = re.compile(
    r"## (?:(?P<before>Before the first slide · |Part \d+ · )|Slide (?P<slide>\d+)(?P<again> \(again\))? · )?"
    r"(?P<start>[\d:]+)–(?P<end>[\d:]+)")
_NOTES_IMAGE = re.compile(
    r"!\[Slide (\d+)\]\(" + FRAMES_DIRNAME + r"/\d+%20\d+m\d\ds-\d+m\d\ds\.jpg\)")
_NOTES_WARNING = re.compile(
    r"\*About \d+% of this slide was never uncovered, so it may be incomplete\.\*")
_NOTES_PARAGRAPH = re.compile(r"`([\d:]+)` (.*)")


def older_than_slides(path: Path, directory: Path) -> bool:
    """Whether something made from the slide images is older than they are."""
    try:
        made = (directory / FRAMES_DIRNAME / "frames.json").stat().st_mtime_ns
        return path.stat().st_mtime_ns < made
    except OSError:
        return False


def notes_edited(directory: Path, name: str) -> bool:
    """Whether the notes are anything but what `write_notes` wrote, so that
    writing them again would lose someone's work.

    They are compared with what would be written now. When the slides have
    been deleted or made again since, they are read line by line instead: every
    sentence of the transcript must be there, in its place and laid out as
    `render_markdown` does. Without subtitles the notes are the user's own.
    """
    try:
        written = notes_path(directory, name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except ValueError:  # saved by some editor in another encoding
        return True
    sections = load_sections(directory, name)
    if sections is None:
        return True
    if written == render_markdown(name, sections):
        return False
    if (directory / FRAMES_DIRNAME / "frames.json").is_file() and not older_than_slides(
            notes_path(directory, name), directory):
        return True
    segments = [segment for section in sections for segment in section.segments]
    return not _is_generated(written, name, sorted(segments, key=lambda segment: segment.start))


def _is_generated(written: str, name: str, segments: list[Segment]) -> bool:
    """Whether the notes could be render_markdown's for some set of slides."""
    blocks = written.removesuffix("\n").split("\n\n")
    if len(blocks) < 2 or blocks[0] != f"# {name}" or any("\n" in block for block in blocks):
        return False
    left = list(segments)
    newest = 0            # the highest slide number so far
    heading = paragraph = None
    image_due = False
    for block in blocks[2:]:
        if image_due:
            image = _NOTES_IMAGE.fullmatch(block)
            if image is None or image[1] != heading["slide"]:
                return False
            image_due = False
        elif match := _NOTES_HEADING.fullmatch(block):
            heading, paragraph = match, None
            if heading["slide"]:
                image_due = True
                number = int(heading["slide"])
                if bool(heading["again"]) != (number <= newest) or number > newest + 1:
                    return False
                newest = max(newest, number)
        elif _NOTES_WARNING.fullmatch(block):
            if heading is None or not heading["slide"] or heading["again"] or paragraph:
                return False
        elif (match := _NOTES_PARAGRAPH.fullmatch(block)) and heading:
            first = left[0] if left else None
            if first is None or match[1] != format_time(first.start) or (
                    paragraph and first.start - paragraph.start < PARAGRAPH_SECONDS):
                return False
            said: list[str] = []
            while left and join_text(said) != match[2]:
                if (left[0].start - first.start >= PARAGRAPH_SECONDS
                        or not _within(left[0], heading)):
                    return False
                said.append(left.pop(0).text)
            if join_text(said) != match[2]:
                return False
            paragraph = first
        else:
            return False
    intro = _WITH_SLIDES + _MISHEARD if newest else _MISHEARD
    return not left and not image_due and blocks[1] == f"> {intro}"


def _within(segment: Segment, heading: re.Match[str]) -> bool:
    """Whether a sentence was said in the stretch its heading names."""
    def seconds(text: str) -> int:
        total = 0
        for part in text.split(":"):
            total = total * 60 + int(part)
        return total

    return (seconds(heading["start"]) <= int(segment.start)
            and int(segment.end) <= seconds(heading["end"]))


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #

_BROWSERS = ("msedge.exe", "chrome.exe")
# For the user, as they know them.
BROWSER_NAMES = "Edge or Chrome" if os.name == "nt" else "Chrome, Edge or Chromium"
# The names Linux packages give them, the vendors' own first.
_LINUX_BROWSERS = ("google-chrome", "google-chrome-stable", "microsoft-edge",
                   "microsoft-edge-stable", "chromium", "chromium-browser")


def _registered_browser(executable: str) -> Path | None:
    """Where Windows says a browser is installed (its App Paths entry)."""
    try:
        import winreg
    except ImportError:  # not Windows
        return None
    key_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{executable}"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, key_path) as key:
                value = winreg.QueryValueEx(key, "")[0]
        except OSError:
            continue
        path = Path(str(value).strip('"'))
        if path.is_file():
            return path
    return None


def find_browser() -> Path | None:
    """Edge, which every Windows 10 and 11 has, else Chrome. Elsewhere Chrome, Edge
    or Chromium, whichever is on PATH."""
    if os.name != "nt":
        for executable in _LINUX_BROWSERS:
            on_path = shutil.which(executable)
            if on_path:
                return Path(on_path)
        return None
    for executable in _BROWSERS:
        found = _registered_browser(executable)
        if found:
            return found
        for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            root = os.environ.get(base)
            if not root:
                continue
            vendor = "Microsoft/Edge" if executable == "msedge.exe" else "Google/Chrome"
            candidate = Path(root) / vendor / "Application" / executable
            if candidate.is_file():
                return candidate
        on_path = shutil.which(executable.removesuffix(".exe"))
        if on_path:
            return Path(on_path)
    return None


def print_command(browser: Path, page: Path, target: Path, profile: Path) -> list[str]:
    return [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        # A profile of its own, so a browser the user has open is not disturbed
        # and cannot hold a lock that makes this one exit at once.
        f"--user-data-dir={profile}",
        "--no-pdf-header-footer",
        f"--print-to-pdf={target}",
        page.as_uri(),
    ]


def _smaller_copy(image: Path, folder: Path) -> Path | None:
    """The image small enough for a PDF of a whole lecture to go into a chat
    (services take 20 to 30 MB), or None where the image itself will do."""
    try:
        if image.stat().st_size <= PRINT_IMAGE_BYTES:
            return None
        copy = folder / f"{len(list(folder.glob('*.jpg')))}.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(image),
             "-vf", f"scale='min({PRINT_IMAGE_WIDTH},iw)':-2", "-q:v", "5", str(copy)],
            capture_output=True, timeout=60, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return copy


def _browser_environment() -> dict[str, str]:
    """Ours, without what Explorer adds for a program started from the desktop. Edge
    would take that for a compatibility setting, start itself anew without it, and end
    at once, before anything is printed."""
    return {name: value for name, value in os.environ.items()
            if name.upper() != "__COMPAT_LAYER"}


def _wait_for_print(pdf: Path, profile: Path, deadline: float) -> bool:
    """Wait for a browser that started itself anew, whose end says nothing. False if it
    is still running at the deadline (of time.monotonic)."""
    lock = profile / "lockfile"  # there for as long as a browser uses the profile
    started = False
    give_up = time.monotonic() + _RELAUNCH_SECONDS
    while True:
        running = lock.exists()
        if not running and (started or pdf.exists() or time.monotonic() > give_up):
            return True
        if time.monotonic() > deadline:
            return False
        started = started or running
        time.sleep(0.05)


def _sandboxed(browser: Path) -> bool:
    """Whether the browser is a Snap package, as Ubuntu's Chromium is, also when found
    as /usr/bin/chromium-browser, a script that starts it. It has a /tmp of its own
    and would not see the images put in ours."""
    if browser.parts[:3] == ("/", "snap", "bin") or os.path.realpath(browser) == "/usr/bin/snap":
        return True
    try:
        with browser.open("rb") as file:
            start = file.read(4096)
    except OSError:
        return False
    return start.startswith(b"#!") and b"/snap/bin/" in start


@contextmanager
def _scratch_folder(beside: Path | None = None) -> Iterator[Path]:
    """A folder for the length of the print, in `beside` if given, else with the
    system's temporary files.

    A helper of the browser can outlive it for a moment and hold a file in there. That
    is waited for a little, and never a reason to fail: the PDF is made by then.
    """
    folder = Path(tempfile.mkdtemp(prefix=".notes-pdf-" if beside else "notes-pdf-",
                                   dir=beside))
    try:
        yield folder
    finally:
        for pause in _CLEANUP_PAUSES:
            time.sleep(pause)
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break


def write_pdf(directory: Path, name: str, browser: Path | None = None) -> Path | None:
    """Print `<name>.notes.pdf`. None when the folder has no subtitles.

    The page is written into the video's folder for the length of the print,
    so its image links resolve exactly as the Markdown's do, then removed.
    Raises NotesError when no browser is found or printing fails; any earlier
    PDF is left as it was.
    """
    sections = load_sections(directory, name)
    if sections is None:
        return None
    browser = browser or find_browser()
    if browser is None:
        raise NoBrowserError(f"No {BROWSER_NAMES} was found, so no PDF was made.")
    sandboxed = _sandboxed(browser)
    if sandboxed and not directory.resolve().is_relative_to(Path.home().resolve()):
        raise NotesError(
            f"{browser.name} is a Snap package, which cannot open files outside your home "
            "folder, so no PDF was made. Keep the videos in your home folder, or install "
            "Chrome or Edge from their makers.")

    target = pdf_path(directory, name)
    partial = target.with_name(target.name + ".tmp.pdf")
    page = directory / f".{name}.print.html"
    try:
        with _scratch_folder(directory if sandboxed else None) as scratch:
            profile = scratch / "profile"
            html_page = render_html(name, sections)
            for slide in {section.slide for section in sections if section.slide}:
                smaller = _smaller_copy(directory / FRAMES_DIRNAME / slide.file, scratch)
                if smaller is not None:
                    html_page = html_page.replace(
                        f'src="{html.escape(_image_link(slide))}"', f'src="{smaller.as_uri()}"')
            page.write_text(html_page, encoding="utf-8")
            deadline = time.monotonic() + PRINT_TIMEOUT_SECONDS
            try:
                completed = subprocess.run(
                    print_command(browser, page, partial, profile),
                    capture_output=True,
                    timeout=PRINT_TIMEOUT_SECONDS,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=_browser_environment(),
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                raise NotesError(f"{browser.name} did not finish printing the PDF.") from error
            except OSError as error:
                raise NotesError(f"Could not start {browser.name}: {error}") from error
            # Before the folder goes, which it may still be using.
            if completed.returncode == 0 and not _wait_for_print(partial, profile, deadline):
                raise NotesError(f"{browser.name} did not finish printing the PDF.")
        if not partial.is_file() or partial.stat().st_size == 0:
            detail = completed.stderr.decode("utf-8", "replace").strip().splitlines()[-1:]
            raise NotesError(
                f"{browser.name} made no PDF (exit code {completed.returncode}). "
                + " ".join(detail)
            )
        partial.replace(target)
    finally:
        page.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
    return target
