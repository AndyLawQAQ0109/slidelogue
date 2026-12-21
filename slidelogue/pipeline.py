from __future__ import annotations

import functools
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Callable, Collection, Iterable, Iterator, Sequence
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import url2pathname

from .course_site import natural_key, write_site
from .notes import (
    NoBrowserError,
    NotesError,
    notes_edited,
    notes_path,
    older_than_slides,
    pdf_path,
    write_notes,
    write_pdf,
)
from .downloads import hold_link_programs
from .programs import (
    own_yt_dlp,
    packaged,
    use_own_programs,
    yt_dlp_update_due,
    yt_dlp_updated,
)
from .settings import PresenterFolders
from .transcriber import CHINESE_PROMPT, ERROR_PREFIX, PROGRESS_PREFIX, worker_command


LogCallback = Callable[[str], None]
StageCallback = Callable[[str, int | None], None]
ItemCallback = Callable[[int, int, "BatchItem"], None]
OutcomeCallback = Callable[[int, "ItemOutcome"], None]
QueueCallback = Callable[[list["BatchItem"]], None]

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
    # Windows also reserves these, though they are easy to forget.
    *(f"COM{digit}" for digit in "¹²³"),
    *(f"LPT{digit}" for digit in "¹²³"),
    "CONIN$",
    "CONOUT$",
}
_KNOWN_VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi"}
# What can be queued from disk: anything ffmpeg decodes that people commonly keep
# lectures, recordings and podcasts in. Whisper reads the audio track either way.
_AUDIO_EXTENSIONS = frozenset({
    ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".oga", ".opus", ".aac", ".wma",
})
MEDIA_EXTENSIONS = frozenset({
    *_KNOWN_VIDEO_EXTENSIONS,
    ".wmv", ".flv", ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".3gp",
    *_AUDIO_EXTENSIONS,
})
_PROGRESS_PATTERN = re.compile(r"YT_PROGRESS:\s*([\d.]+)%")

# A video title becomes a folder name and then a file name inside it, so it has to
# leave room for the rest of the path.
_MAX_TITLE_LENGTH = 90


class PipelineError(RuntimeError):
    """Raised when a download or transcription step fails."""


class PipelineCancelled(PipelineError):
    """Raised when the user cancels the active pipeline."""


@dataclass(frozen=True)
class Scenario:
    """A ready-made Whisper configuration chosen by describing the audio."""

    label: str
    language: str | None
    initial_prompt: str | None = None


# Whisper applies one language to the whole file. The transcriber listens in several
# places to find it, but naming it is still surer when the user knows the answer.
# Adding a language means adding one row here.
# The languages most lectures are in; Whisper's codes for the rest need no name here,
# because detection finds them too.
SCENARIOS: tuple[Scenario, ...] = (
    Scenario("Detect the language", None),
    Scenario("English", "en"),
    Scenario("Chinese (中文)", "zh", CHINESE_PROMPT),
    Scenario("Spanish (Español)", "es"),
    Scenario("French (Français)", "fr"),
    Scenario("German (Deutsch)", "de"),
    Scenario("Portuguese (Português)", "pt"),
    Scenario("Italian (Italiano)", "it"),
    Scenario("Japanese (日本語)", "ja"),
    Scenario("Korean (한국어)", "ko"),
    Scenario("Russian (Русский)", "ru"),
    Scenario("Hindi (हिन्दी)", "hi"),
    Scenario("Arabic (العربية)", "ar"),
    Scenario("Turkish (Türkçe)", "tr"),
    Scenario("Polish (Polski)", "pl"),
    Scenario("Dutch (Nederlands)", "nl"),
    Scenario("Vietnamese (Tiếng Việt)", "vi"),
    Scenario("Indonesian (Bahasa Indonesia)", "id"),
)


def scenario_for_label(label: str) -> Scenario:
    for scenario in SCENARIOS:
        if scenario.label == label:
            return scenario
    raise ValueError(f"Unknown scenario: {label}")


# Browsers yt-dlp can read cookies from, most dependable on Windows first. Recent
# Chrome and Edge encrypt their cookies so that only the browser itself can read
# them, so they are listed for completeness rather than recommended.
COOKIE_BROWSERS: tuple[str, ...] = (
    "firefox",
    "chrome",
    "edge",
    "brave",
    "opera",
    "vivaldi",
    "chromium",
)

# yt-dlp needs both to treat a session as signed in (see its _has_auth_cookies).
_LOGIN_COOKIE = "LOGIN_INFO"
_SESSION_COOKIES = {"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"}


@dataclass(frozen=True)
class SignIn:
    """Which YouTube account yt-dlp acts as.

    Members-only videos are only served to an account that has joined the
    channel, so yt-dlp has to present that account's cookies. They come either
    from a browser profile directly or from an exported cookies.txt file.
    """

    browser: str | None = None
    cookie_file: Path | None = None

    def __post_init__(self) -> None:
        if self.browser and self.cookie_file:
            raise ValueError("Sign in with a browser or a cookies file, not both.")
        if self.browser and self.browser not in COOKIE_BROWSERS:
            raise ValueError(f"yt-dlp cannot read cookies from {self.browser!r}.")

    @property
    def active(self) -> bool:
        return bool(self.browser or self.cookie_file)

    @property
    def description(self) -> str:
        if self.cookie_file:
            return f"cookies file {self.cookie_file.name}"
        if self.browser:
            return f"{self.browser.capitalize()} profile"
        return "not signed in"

    def arguments(self) -> list[str]:
        if self.cookie_file:
            return ["--cookies", str(self.cookie_file)]
        if self.browser:
            return ["--cookies-from-browser", self.browser]
        return []


def cookie_file_problem(
    path: Path, now: float | None = None, youtube: bool = True
) -> str | None:
    """Why a cookies.txt file cannot sign anyone in, or None if it looks usable.

    Checked before the run because yt-dlp does not complain about a file with no
    YouTube session in it: it just downloads as a guest, and the user sees a
    members-only error that points at the wrong cause. With `youtube` off, for links
    to other sites only, any cookies will do.
    """
    if not path.is_file():
        return f"The cookies file was not found: {path}"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return f"The cookies file cannot be read: {error}"
    return cookie_text_problem(text, now, youtube)


def cookie_text_problem(
    text: str, now: float | None = None, youtube: bool = True
) -> str | None:
    """cookie_file_problem for text that is not on disk yet."""
    now = time.time() if now is None else now
    rows = 0
    found: dict[str, bool] = {}  # cookie name -> still valid
    for raw in text.splitlines():
        # Netscape format marks HttpOnly cookies with a prefix on an otherwise
        # commented-out line, and they are the ones that matter here.
        line = raw.removeprefix("#HttpOnly_")
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            continue
        rows += 1
        domain, _, _, _, expires, name, _ = fields
        if not domain.lstrip(".").endswith("youtube.com"):
            continue
        try:
            expiry = int(float(expires))
        except ValueError:
            expiry = 0
        valid = expiry == 0 or expiry > now  # 0 marks a session cookie
        found[name] = found.get(name, False) or valid

    if not rows:
        return (
            "The cookies file is not in Netscape cookies.txt format. Click Paste "
            "cookies… and paste the cookie copied from Chrome instead."
        )
    if not youtube:
        return None
    has_login = _LOGIN_COOKIE in found
    has_session = any(name in found for name in _SESSION_COOKIES)
    if not (has_login and has_session):
        return (
            "These cookies hold no signed-in YouTube session. Sign in to "
            "youtube.com first, then copy the cookies again."
        )
    if not found[_LOGIN_COOKIE] or not any(found.get(n) for n in _SESSION_COOKIES):
        return "These YouTube cookies have expired. Copy fresh ones from Chrome."
    return None


# A Cookie header carries names and values only, not expiry dates. YouTube decides
# when the session really ends; this just keeps tools from discarding the rows.
_ASSUMED_COOKIE_LIFETIME_SECONDS = 180 * 86_400


def header_to_netscape(header: str, now: float | None = None) -> str:
    """Turn the `cookie` request header copied from Chrome DevTools into cookies.txt.

    The header is the one place Chrome exposes every cookie, HttpOnly ones such
    as LOGIN_INFO included, without an export extension that would need
    permission to read every site's cookies.
    """
    # A paste can arrive wrapped over lines, even mid-value, and cookie values
    # never contain whitespace, so the pieces are rejoined with nothing between.
    text = "".join(line.strip() for line in header.splitlines())
    if text.lower().startswith("cookie:"):
        text = text[len("cookie:"):]
    expires = int((time.time() if now is None else now) + _ASSUMED_COOKIE_LIFETIME_SECONDS)

    rows = ["# Netscape HTTP Cookie File"]
    for part in text.split(";"):
        name, separator, value = part.strip().partition("=")
        if not separator or not name:
            continue
        # __Host- cookies are bound to the exact host and may not name a domain.
        if name.startswith("__Host-"):
            domain, subdomains = "www.youtube.com", "FALSE"
        else:
            domain, subdomains = ".youtube.com", "TRUE"
        rows.append("\t".join((domain, subdomains, "/", "TRUE", str(expires), name, value)))

    if len(rows) == 1:
        raise ValueError("No cookies found. Copy the value of the `cookie` request header.")
    return "\n".join(rows) + "\n"


def pasted_cookies_to_netscape(pasted: str) -> str:
    """Accept either a copied `cookie` header or a whole cookies.txt, as cookies.txt.

    Checked here rather than at download time, so a paste from the wrong request
    (one without the sign-in cookies) is caught while the user is still in DevTools.
    """
    text = pasted.strip()
    if not text:
        raise ValueError("Paste the cookie value first.")
    netscape = text + "\n" if "\t" in text else header_to_netscape(text)
    problem = cookie_text_problem(netscape)
    if problem:
        raise ValueError(
            f"{problem}\n\nCopy the `cookie` header from the log_event?alt=json "
            "request, whose :authority is www.youtube.com."
        )
    return netscape


_WAIT_FOR_UPDATE = (
    "YouTube has probably changed something. The app updates yt-dlp by itself once a "
    "day, and a fix usually takes a few days: try this video again later."
)
_UPDATE_YT_DLP = '-U "yt-dlp[default]"'
# Where the commands the app gives are to be typed.
TERMINAL = "PowerShell" if os.name == "nt" else "a terminal"
_INSTALL_DENO = ("Install Deno (winget install DenoLand.Deno)" if os.name == "nt"
                 else "Install Deno (see deno.com)")


def pip_command(arguments: str) -> str:
    """What to type in TERMINAL to install packages for this app: with the Python
    it runs on, which need not be the one that plain `pip` belongs to."""
    if packaged():
        return f"pip install {arguments}"
    if os.name != "nt":
        return f"{shlex.quote(sys.executable)} -m pip install {arguments}"
    # pythonw, which may be what started the window, would say nothing.
    python = re.sub(r"pythonw(?=\.exe$)", "python", sys.executable, flags=re.IGNORECASE)
    if not re.fullmatch(r"[\w:\\/.-]+", python):
        python = "& '" + python.replace("'", "''") + "'"
    return f"{python} -m pip install {arguments}"


def explain_yt_dlp_failure(lines: Iterable[str], sign_in: SignIn) -> str | None:
    """Turn yt-dlp's wording into what the user should do about it.

    yt-dlp reports the symptom ("Join this channel…", a cookie database it cannot
    copy); the fix depends on how this app was told to sign in, which yt-dlp
    does not know.
    """
    text = "\n".join(lines).lower()
    if "--no-plugin-dirs" in text and ("no such option" in text or "unrecognized" in text):
        if packaged():
            return "Reinstall Support for links in Download… to get a compatible yt-dlp."
        return ("This yt-dlp is too old for isolated downloads. Update the copy in your "
                "virtual environment or on PATH, then restart Slidelogue.")
    if "could not copy chrome cookie database" in text:
        # Closing the browser only gets past the lock; Chrome 127+ and Edge then
        # fail on their app-bound encryption anyway, so lead with what works.
        return (
            "The browser keeps its cookies locked while it runs, and recent Chrome "
            "and Edge versions encrypt them so that other programs cannot read them "
            "even once it is closed. Click Paste cookies… and paste the cookie "
            "copied from Chrome instead."
        )
    if "failed to decrypt with dpapi" in text or "app-bound" in text:
        return (
            "This browser encrypts its cookies so that other programs cannot read "
            "them. Click Paste cookies… and paste the cookie copied from Chrome."
        )
    if "members-only" in text or "channel's members" in text or "join this channel" in text:
        if not sign_in.active:
            return (
                "This is a members-only video. Click Paste cookies… under "
                "“Videos that need signing in” and paste the cookie of an account that has "
                "joined this channel."
            )
        return (
            f"This is a members-only video, and the account signed in through the "
            f"{sign_in.description} cannot watch it. Check that the account has "
            "joined this channel; if it has, the cookies have probably expired: "
            "click Paste cookies… and paste fresh ones."
        )
    if "n challenge solving failed" in text or "only images are available" in text:
        seen = ("yt-dlp could not solve YouTube's JavaScript challenge, so it only saw "
                "thumbnails. ")
        if own_yt_dlp():
            return seen + (_WAIT_FOR_UPDATE if js_runtime() else
                           "It needs Deno for that. Press Download… and get Support for links.")
        return seen + (
            f"{_INSTALL_DENO} or Node.js 22 or newer, "
            f"update yt-dlp, in {TERMINAL}: {pip_command(_UPDATE_YT_DLP)} Then restart the app."
        )
    if "the page needs to be reloaded" in text:
        return "yt-dlp is probably out of date. " + (
            _WAIT_FOR_UPDATE if own_yt_dlp()
            else f"Update it, in {TERMINAL}: {pip_command(_UPDATE_YT_DLP)}")
    if "sign in to confirm" in text:
        if not sign_in.active:
            return "YouTube wants a signed-in session for this video. Click Paste cookies…"
        return "YouTube rejected the signed-in session. Click Paste cookies… and paste fresh ones."
    if re.search(r"http error (?:403|412|429|567)", text):
        return (
            "The site refused to hand the video over. It may be blocking many requests in "
            "a row, want you signed in, or not allow the video in your country. Try again "
            "later."
        )
    return None


def describe_yt_dlp_failure(fallback: str, lines: Sequence[str], sign_in: SignIn) -> str:
    """One readable sentence for a failed yt-dlp call: its reason, then the fix."""
    reason = next(
        (line.removeprefix("ERROR:").strip() for line in reversed(lines)
         if line.removeprefix("ERROR:").strip() and line.startswith("ERROR:")),
        "",
    )
    # "[youtube] dQw4w9WgXcQ: Join this channel…" -> the id is already on screen.
    reason = re.sub(r"^\[[^\]]+\]\s+[\w-]+:\s*", "", reason)
    hint = explain_yt_dlp_failure(lines, sign_in)
    return " ".join(part for part in (reason or fallback, hint) if part)


@dataclass(frozen=True)
class PipelineOptions:
    url: str
    filename: str
    save_directory: Path
    model: str = "turbo"
    language: str | None = None
    initial_prompt: str | None = None
    # "auto" is the graphics card where that works, "cpu" the processor in any case.
    device: str = "auto"
    sign_in: SignIn = field(default_factory=SignIn)
    # Lecture videos: save one clean image per slide next to the transcript.
    save_slides: bool = False
    # Also for videos skipped as already transcribed. Off where nobody asked for
    # slides: in a channel of hundreds, that would be hours of decoding.
    fill_in_slides: bool = True
    # A teacher stands in front of the slides: take them out of the images.
    slides_presenter: bool = False
    # Also print the slide notes as a PDF, for handing to an AI model.
    save_pdf: bool = False

    @property
    def output_directory(self) -> Path:
        return self.save_directory / self.filename


@dataclass(frozen=True)
class PipelineResult:
    video_path: Path
    transcript_path: Path
    source_path: Path
    # The same words with their timings, which slide notes and subtitles need.
    subtitles_path: Path | None = None


@dataclass(frozen=True)
class BatchItem:
    """One queued link or file, with the name the user gave it if they gave one.

    A file on disk is held as a file:// URL, so every item has one kind of
    source and the .url shortcut written beside its transcript opens it.

    `title` is what a playlist calls the video. Unlike `name` it is no
    instruction: its folder may be numbered when another video has it already.
    """

    url: str
    name: str | None = None
    title: str | None = None

    @property
    def label(self) -> str:
        """How the queue shows the item before it has a folder name."""
        if self.title:
            return self.title
        path = local_path(self.url)
        return str(path) if path else self.url


class ItemStatus(str, Enum):
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class ItemOutcome:
    """What became of one queued link, successful or not."""

    item: BatchItem
    name: str
    status: ItemStatus
    result: PipelineResult | None = None
    message: str = ""


@dataclass(frozen=True)
class BatchReport:
    outcomes: list[ItemOutcome]
    cancelled: bool = False

    def _count(self, status: ItemStatus) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status is status)

    @property
    def done(self) -> int:
        return self._count(ItemStatus.DONE)

    @property
    def skipped(self) -> int:
        return self._count(ItemStatus.SKIPPED)

    @property
    def failed(self) -> int:
        return self._count(ItemStatus.FAILED)

    @property
    def stopped(self) -> int:
        return self._count(ItemStatus.CANCELLED)

    def summary(self) -> str:
        parts = [f"{self.done} transcribed"]
        if self.skipped:
            parts.append(f"{self.skipped} skipped")
        if self.failed:
            parts.append(f"{self.failed} failed")
        if self.stopped:
            parts.append(f"{self.stopped} cancelled")
        elif self.cancelled:
            parts.append("cancelled")
        return ", ".join(parts)


# In a folder whose slide images were begun but not finished, so that the next run
# makes them even where old videos are left without.
_SLIDES_WANTED = ".slides-wanted"
SLIDES_DIRNAME = "frames"  # keyframes.FRAMES_DIRNAME, which tests keep equal


def slides_missing(directory: Path) -> bool:
    """True when a folder has no finished set of slide images yet.

    frames.json is written last, so a run cut short leaves it absent and the
    images are made again next time.
    """
    # Not imported from keyframes, which needs numpy: checking must work without it.
    return not (directory / SLIDES_DIRNAME / "frames.json").is_file()


def slides_presenter(directory: Path) -> bool | None:
    """Whether a folder's slide images were made with the presenter taken out;
    None when it has none, or its frames.json does not say."""
    try:
        index = json.loads(
            (directory / SLIDES_DIRNAME / "frames.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    made = index.get("presenter") if isinstance(index, dict) else None
    return made if isinstance(made, bool) else None


def presenter_for(
    course: Path, flag: bool | None, lecture: Path | None = None
) -> tuple[bool, str]:
    """Whether the command-line tools take a presenter out of slide images, and
    why: what was asked for, else how the one lecture they are to do was done
    before, else what the window remembers for the course folder, else how its
    first finished lecture was done."""
    if flag is not None:
        return flag, "as asked for"
    if lecture is not None and slides_presenter(lecture) is not None:
        return bool(slides_presenter(lecture)), "as it was done before"
    folders = PresenterFolders()
    chosen = folders.chosen(course)
    if chosen is not None:
        return chosen, "as chosen for this folder in the window"
    try:
        for folder in sorted(course.iterdir()):
            if folder.is_dir() and not slides_missing(folder):
                # A frames.json that does not say counts as presenter taken out.
                return slides_presenter(folder) is not False, f"like {folder.name}"
    except OSError:
        pass
    return folders.default(course), "nothing else chosen"


def find_sound(directory: Path, name: str) -> Path | None:
    """The sound saved in a finished folder, from a link that has no picture."""
    candidates = (directory / f"{name}{extension}" for extension in sorted(_AUDIO_EXTENSIONS))
    return next((path for path in candidates if path.is_file()), None)


def has_transcripts(save_directory: Path) -> bool:
    """Whether a folder already holds a finished video."""
    try:
        return any((entry / f"{entry.name}.txt").is_file()
                   for entry in save_directory.iterdir() if entry.is_dir())
    except OSError:
        return False


def find_video(directory: Path, name: str) -> Path | None:
    """The video saved in a finished folder: `<name>.<ext>` first, else any video."""
    for extension in sorted(_KNOWN_VIDEO_EXTENSIONS):
        candidate = directory / f"{name}{extension}"
        if candidate.is_file():
            return candidate
    try:
        return next(
            (entry for entry in sorted(directory.iterdir())
             if entry.is_file() and entry.suffix.lower() in _KNOWN_VIDEO_EXTENSIONS),
            None,
        )
    except OSError:
        return None


def describe_transcription(options: PipelineOptions) -> str:
    """One log line saying exactly what Whisper was asked to do."""
    prompt = options.initial_prompt or "(none)"
    return (
        f"Whisper: model {options.model}, language {options.language or 'auto-detect'}, "
        f"prompt: {prompt}"
    )


def write_source_url(options: PipelineOptions) -> Path:
    """Record the original link next to the video, as a double-clickable shortcut.

    A transcript on its own loses track of where it came from, and the filename the
    user typed rarely matches the video's title. This is a Windows .url file, which
    is plain INI text, so it stays readable even where it is not clickable.
    """
    target = options.output_directory / f"{options.filename}.url"
    target.write_text(f"[InternetShortcut]\nURL={options.url}\n", encoding="utf-8")
    return target


def parse_batch_input(text: str) -> list[BatchItem]:
    """Read the videos box: one link or file per line, optionally `<source> | <name>`.

    A line is a link, a media file on disk, or a folder, which stands for
    the media files directly inside it. Blank lines and `#` comments are skipped
    so a list can be kept in a file and pasted in wholesale. Every line is
    validated here rather than mid-run, so a typo on line 9 is reported before
    line 1 starts.
    """
    items: list[BatchItem] = []
    positions: dict[str, int] = {}
    named_on: dict[str, int] = {}  # the line that gave each video its name
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        # Windows paths cannot contain "|", so the separator is unambiguous.
        source_text, separator, name_text = line.partition("|")
        try:
            urls, is_folder = _line_sources(source_text)
        except ValueError as error:
            raise ValueError(f"Line {number}: {error}") from error

        name = None
        if separator:
            if is_folder:
                raise ValueError(
                    f"Line {number}: a folder stands for several videos, so it "
                    "cannot be given one name."
                )
            try:
                name = normalize_filename(name_text)
            except ValueError as error:
                raise ValueError(f"Line {number}: {error}") from error

        for url in urls:
            _add_item(items, positions, named_on, number, url, name)

    if not items:
        raise ValueError("Enter at least one link or media file.")
    return items


def _add_item(
    items: list[BatchItem],
    positions: dict[str, int],
    named_on: dict[str, int],
    number: int,
    url: str,
    name: str | None,
) -> None:
    """Queue one source, merging it with an earlier line for the same video."""
    # Identity is the video id or the file, so the same video spelled two ways
    # is caught.
    key = source_id(url) or url
    if key in positions:
        existing = items[positions[key]]
        if name and existing.name and name != existing.name:
            # One video makes one folder, so one of the names would be lost.
            raise ValueError(
                f"Line {number}: this video is already named "
                f"“{existing.name}” on line {named_on[key]}. Give it one name."
            )
        # A later line that names the video says more than an earlier bare one.
        if name and not existing.name:
            items[positions[key]] = BatchItem(url=existing.url, name=name)
            named_on[key] = number
        return
    positions[key] = len(items)
    items.append(BatchItem(url=url, name=name))
    if name:
        named_on[key] = number


def _unquote_path(text: str) -> str:
    """Explorer's "Copy as path" wraps the path in double quotes."""
    return text.strip().strip('"').strip()


def _line_sources(text: str) -> tuple[list[str], bool]:
    """The sources one line of the videos box stands for, as URLs, and whether
    the line named a folder."""
    value = text.strip()
    if urlparse(value).scheme in {"http", "https"}:
        return [validate_link(value)], False

    path = Path(_unquote_path(value)).expanduser()
    if not path.is_absolute():
        raise ValueError(
            "Enter a link beginning with http:// or https://, "
            "or the full path of a media file or folder."
        )
    if path.is_dir():
        files = media_files_in(path)
        if not files:
            raise ValueError(f"{path} holds no audio or video files.")
        return [file_url(file) for file in files], True
    if not path.is_file():
        raise ValueError(f"{path} was not found.")
    if path.suffix.lower() not in MEDIA_EXTENSIONS:
        raise ValueError(f"{path.name} is not an audio or video file this app can read.")
    return [file_url(path)], False


def media_files_in(folder: Path) -> list[Path]:
    """The audio and video files directly inside `folder`, in Explorer's order.

    Not recursive: a course folder that already holds this app's output folders
    would otherwise queue its own saved videos again.
    """
    try:
        entries = list(folder.iterdir())
    except OSError as error:
        raise ValueError(f"Could not read {folder}: {error}") from error
    return sorted(
        (entry for entry in entries
         if entry.is_file() and entry.suffix.lower() in MEDIA_EXTENSIONS),
        key=lambda entry: natural_key(entry.name),
    )


def file_url(path: Path) -> str:
    """A file on disk as a file:// URL, which is how the queue holds it."""
    return path.expanduser().resolve().as_uri()


def local_path(url: str) -> Path | None:
    """The file a file:// URL names, or None for any other link."""
    parsed = urlparse(url)
    if parsed.scheme != "file":
        return None
    # file://server/share/x is a network path; file:///D:/x a local one.
    location = f"//{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
    return Path(url2pathname(location))


def source_id(url: str) -> str | None:
    """What makes two sources the same video: its YouTube id, the file itself, or
    elsewhere the link without what only says how someone came by it.

    Files compare the way Windows does, ignoring case and slash direction. None
    for a YouTube link to no single video, and for anything that is not a link.
    """
    path = local_path(url)
    if path is not None:
        return "file:" + os.path.normcase(os.path.normpath(path))
    if is_youtube(url):
        return youtube_video_id(url)
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = re.sub(r"^(?:www|m)\.", "", parsed.hostname.lower())
    # By hand: parse_qsl drops a query that is no more than a number, "?123".
    query = "&".join(sorted(part for part in parsed.query.split("&")
                            if part and not _TRACKING.match(part.partition("=")[0])))
    # A fragment is mostly a place on the page, but some sites keep the page in it.
    fragment = parsed.fragment if re.match(r"[/!]|video=\d+$", parsed.fragment) else ""
    return (f"link:{host}{parsed.path.rstrip('/')}" + (f"?{query}" if query else "")
            + (f"#{fragment}" if fragment else ""))


def name_candidates(name: str) -> Iterator[str]:
    """The name itself, then `name (2)`, `name (3)`… still within the length cap."""
    yield name
    for suffix in range(2, 1000):
        marker = f" ({suffix})"
        yield name[: _MAX_TITLE_LENGTH - len(marker)].rstrip(" .") + marker


def unique_filename(name: str, taken: Collection[str]) -> str:
    """Set `name` apart from the ones already claimed.

    Two videos really can share a folder name: a daily show reuses its title, and
    sanitize_filename truncates long ones to the same prefix. Left alone, the
    second video silently overwrites the first, or is mistaken for it and skipped.

    Comparison folds case because the target is Windows, where `Daily News` and
    `DAILY NEWS` are one directory however different they look here.
    """
    claimed = {existing.casefold() for existing in taken}
    for candidate in name_candidates(name):
        if candidate.casefold() not in claimed:
            return candidate
    raise PipelineError(f"Could not find a free folder name for {name!r}.")


def folder_video_id(directory: Path, name: str) -> str | None:
    """Which video a finished folder belongs to, read back from its .url file.

    This is what makes a folder name safe to reuse across separate runs: the same
    video returning is a resume, while a different video with the same title is a
    clash that needs its own folder.
    """
    link = source_link(directory, name)
    return source_id(link) if link else None


def source_link(directory: Path, name: str) -> str | None:
    """The link in a folder's .url file."""
    try:
        raw = (directory / f"{name}.url").read_bytes()
    except OSError:
        return None
    # Windows writes these too, in ANSI or UTF-16, so decoding must not raise.
    # A shortcut that still names no video is "owner unknown", which callers
    # must not mistake for "no owner": see has_source_link.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    for line in text.splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key.strip().upper() == "URL":
            return value.strip()
    return None


# What a browser plays from a link with a time in it.
_PLAYABLE = frozenset({".mp4", ".m4v", ".webm", ".mov", ".mp3", ".m4a", ".wav", ".ogg"})


def video_link(directory: Path) -> str | None:
    """Where the course page can open a lecture's video at a given second: the
    link up to the number. The saved or original file first, else YouTube."""
    name = directory.name
    video = find_video(directory, name) or find_sound(directory, name)
    if video is not None and video.suffix.lower() in _PLAYABLE:
        # Relative, so the course folder can be moved or copied as a whole.
        return f"{quote(directory.name)}/{quote(video.name)}#t="
    source = source_link(directory, name) or ""
    path = local_path(source)
    if path is not None:
        if path.suffix.lower() not in _PLAYABLE or not path.is_file():
            return None
        beside = path.parent == directory.resolve().parent
        return f"{quote(path.name) if beside else source}#t="
    if is_youtube(source) and (video_id := youtube_video_id(source)):
        return f"https://www.youtube.com/watch?v={video_id}&t="
    return None


def has_source_link(directory: Path, name: str) -> bool:
    """Whether the folder has a .url at all, readable or not.

    folder_video_id gives None both for a folder that never had one (made by
    hand, or copied without it, safe to adopt) and for one whose shortcut names no video it can
    read (owner unknown, so it may be another video's). Only the first may be
    written into.
    """
    return (directory / f"{name}.url").exists()


_UNKNOWN_OWNER = "a video its .url does not name"


def other_video_in(directory: Path, name: str, video_id: str | None) -> str | None:
    """Who else this folder belongs to, if anyone: a video id, or a description
    when its .url exists but names no video that can be read.

    Writing into such a folder replaces that video's transcript and source link
    with this one's, so every route to a folder has to rule this out.
    """
    owner = folder_video_id(directory, name)
    if owner is None:
        return _UNKNOWN_OWNER if has_source_link(directory, name) else None
    if owner != video_id:
        return owner
    return None


def folder_clash_message(directory: Path, url: str, owner: str) -> str:
    return (
        f"{directory} already holds another video ({owner}), so {url} was not "
        "saved there. Give this link a different name."
    )


def folder_owners(save_directory: Path) -> dict[str, str]:
    """Map each video already saved here to the folder holding it.

    Lets a video be recognised without asking YouTube anything, which is what
    makes a re-run a real resume: no metadata call per finished link, and no
    failure reported for a video that is sitting on disk. It also survives the
    uploader renaming a video, where matching on the title alone would not.

    One video can own several folders, for instance a failed attempt that only
    got as far as its .url and a later run that finished elsewhere. The folder
    holding the transcript wins, or the unfinished one would be picked, found
    to have no transcript and the video transcribed all over again.
    """
    owners: dict[str, str] = {}
    try:
        directories = [entry for entry in save_directory.iterdir() if entry.is_dir()]
    except OSError:
        return owners
    # Finished folders first; then by name, so the choice does not depend on
    # the order the file system happens to list them in.
    def finished(entry: Path) -> bool:
        try:
            return (entry / f"{entry.name}.txt").is_file()
        except OSError:  # one unreadable folder must not stop the whole queue
            return False

    directories.sort(key=lambda entry: (not finished(entry), entry.name.casefold()))
    for entry in directories:
        video_id = folder_video_id(entry, entry.name)
        if video_id:
            owners.setdefault(video_id, entry.name)
    return owners


def sanitize_filename(value: str, fallback: str = "video") -> str:
    """Force an arbitrary video title into a name Windows will accept.

    Unlike normalize_filename, which rejects bad input from the user, this has to
    salvage whatever YouTube supplies: titles routinely carry ':', '/', '?' and
    emoji, and can be far longer than a path may be.
    """
    cleaned = _INVALID_FILENAME_CHARS.sub(" ", value)
    cleaned = " ".join(cleaned.split())  # collapse the gaps left behind
    cleaned = cleaned[:_MAX_TITLE_LENGTH].strip(" .")

    if not cleaned or cleaned in {".", ".."}:
        return fallback
    if is_reserved_filename(cleaned):
        # The prefix has to go in front: Windows reads the device name from the
        # part before the first dot, so anything added at the end changes nothing.
        cleaned = f"_{cleaned}"[:_MAX_TITLE_LENGTH].rstrip(" .")
    if is_reserved_filename(cleaned):
        return fallback
    return cleaned


def is_reserved_filename(name: str) -> bool:
    """Whether Windows would take `name` for a device such as CON, NUL or COM1.

    Windows decides from the part before the first dot, ignoring case and any
    spaces at its end, so `con`, `CON.txt`, `Con. Ed` and `nul .md` all qualify.
    """
    return name.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_RESERVED_NAMES


# YouTube hides its stream URLs behind a JavaScript challenge that yt-dlp solves
# by running a JS runtime. Without one it sees only thumbnails, so every video
# fails with "Requested format is not available", members-only or not.
# With the oldest version yt-dlp accepts, where the app may have to bring Deno
# instead. An old Deno is for its owner to update: it would be found before ours.
_JS_RUNTIMES = {"deno": None, "node": (22,), "bun": (1, 2, 11)}


# Its titles and paths are read back as UTF-8. PYTHONIOENCODING, which says so to a
# yt-dlp run by Python, is ignored by the yt-dlp.exe the app downloads: that would
# answer in the code page of this Windows, and lose names written in any other.
# A user's yt-dlp configuration can enable cookies even when the UI says signed out.
_YT_DLP = ("yt-dlp", "--ignore-config", "--no-plugin-dirs", "--encoding", "utf-8")


def js_runtime() -> str | None:
    """The JavaScript runtime yt-dlp can use here, if there is one."""
    for name, oldest in _JS_RUNTIMES.items():
        path = shutil.which(name)
        if path and (oldest is None or (_version_of(path) or oldest) >= oldest):
            return name
    return None


def _version_of(program: str) -> tuple[int, ...] | None:
    """Its version, or None if it does not say."""
    try:
        return _ask_version(program, os.stat(program).st_mtime)
    except OSError:
        return None


@functools.lru_cache
def _ask_version(program: str, _changed: float) -> tuple[int, ...] | None:
    try:
        said = subprocess.run(
            [program, "--version"], capture_output=True, text=True, errors="replace",
            stdin=subprocess.DEVNULL, timeout=10, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"\d+(?:\.\d+)+", said)
    return tuple(int(part) for part in found.group().split(".")) if found else None


def js_runtime_arguments() -> list[str]:
    """Point yt-dlp at whichever runtime is installed.

    yt-dlp only looks for Deno unless told otherwise, so a machine that has
    Node.js but not Deno fails although it has everything it needs.
    """
    runtime = js_runtime()
    return ["--js-runtimes", runtime] if runtime and runtime != "deno" else []


# A video that has no link of its own, being one of several on a page, is held as
# the page's link with its place on it.
_PLACE_ON_PAGE = re.compile(r"#video=(\d+)$")
_ENTRY_PREFIX = "YT_ENTRY:"
_UNAVAILABLE = ("[Private video]", "[Deleted video]")
# Characters that end a line somewhere, or that no link has.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _one_video(url: str) -> tuple[list[str], str]:
    """yt-dlp's arguments for the single video a link stands for, and the link.

    Playlists are taken apart before the run (see _expand). Should one get this far,
    every entry would be saved over the one before; one alone is the lesser evil.
    """
    if place := _PLACE_ON_PAGE.search(url):
        return ["--yes-playlist", "--playlist-items", place[1]], url[:place.start()]
    return ["--no-playlist", "--playlist-items", "1"], url


def build_entries_command(url: str, sign_in: SignIn) -> list[str]:
    """List the videos behind a link, without opening each of them."""
    return [
        *_YT_DLP,
        # On YouTube, a video opened from a playlist means the video. Elsewhere the
        # link of a course can be that of its first part, as on Bilibili.
        "--no-playlist" if is_youtube(url) else "--yes-playlist",
        "--flat-playlist",
        *js_runtime_arguments(),
        *sign_in.arguments(),
        "--print",
        _ENTRY_PREFIX + "%(.{title,playlist_index,webpage_url})j",
        url,
    ]


def _entry_link(entry: dict) -> str:
    """The link a playlist gives for a video, or "" if it gives none."""
    return str(entry.get("webpage_url") or "").strip()


def _unsafe_link(url: str) -> bool:
    """Whether a video with this link must be left out of the queue.

    A file:// link would pass for a file the user added, and be read from their disk
    or from someone's network share. A line break would add lines to the .url file.
    Links that only yt-dlp knows, such as `kaltura:…`, do no harm: playlist_items
    opens those videos through the playlist's own page.
    """
    try:
        return urlparse(url).scheme == "file" or _CONTROL_CHARS.search(url) is not None
    except ValueError:  # not a link at all, such as "http://["
        return True


def playlist_items(page: str, entries: Sequence[dict]) -> list[BatchItem]:
    """The videos of a playlist, named so that folders sort in its order.

    A course whose titles count themselves ("Lecture 2") keeps them as they are.
    Otherwise a number goes in front, or the course page would show the lectures in
    alphabetical order.
    """
    titles = [str(entry.get("title") or "") for entry in entries]
    numbered = _count_themselves(titles)
    places = [int(entry["playlist_index"]) for entry in entries]
    width = max(2, len(str(max(places, default=0))))
    items = []
    for entry, title, place in zip(entries, titles, places):
        # Not the address of the media, which many sites let expire.
        url = _entry_link(entry) or page
        if source_id(url) in (None, source_id(page)):
            url = f"{page.partition('#')[0]}#video={place}"
        if title and not numbered:
            title = f"{place:0{width}d} {title}"
        items.append(BatchItem(url=url, title=title or None))
    return items


def _count_themselves(titles: Sequence[str]) -> bool:
    """Whether titles are like "Lecture 1", "Lecture 2" or "058-1", "058-2": the same
    words, then a number that goes up. Being in alphabetical order is not enough: that is chance,
    and ends with the next video added."""
    parts = [match for title in titles
             if (match := re.match(r"(\D*)(\d+(?:[-–.]\d+)*)", title))]
    if not parts or len(parts) < len(titles):
        return False
    numbers = [[int(number) for number in re.findall(r"\d+", part[2])] for part in parts]
    return (
        len({part[1].casefold() for part in parts}) == 1
        and all(before < after for before, after in zip(numbers, numbers[1:]))
        # One alone counts only when it begins to: "Lecture 1", not "Top 10 tips".
        and (len(numbers) > 1 or numbers[0][0] <= 1)
    )


def build_title_command(url: str, sign_in: SignIn | None = None) -> list[str]:
    # Signed in here too: a members-only video will not even report its title
    # to a guest, so the queue would fail before reaching the download.
    one_video, url = _one_video(url)
    return [
        *_YT_DLP,
        *one_video,
        "--skip-download",
        # Warnings are kept: they carry the real cause ("n challenge solving
        # failed") when the error itself only says a format is unavailable.
        *js_runtime_arguments(),
        *(sign_in or SignIn()).arguments(),
        "--print",
        "YT_TITLE:%(title)s",
        url,
    ]


# Parts of a link that say where it was shared or opened, not which video it is.
_TRACKING = re.compile(
    r"utm_|share_|spm|from|vd_source|fbclid|gclid|si$|ref$|feature$|timestamp$", re.IGNORECASE)


def is_youtube(url: str) -> bool:
    hostname = (urlparse(url).hostname or "").lower()
    return hostname == "youtu.be" or re.fullmatch(
        r"(?:.+\.)?youtube(?:-nocookie)?\.com", hostname) is not None


def validate_link(value: str) -> str:
    """A link to a video or a playlist, on any site yt-dlp knows.

    Which sites those are only yt-dlp can say, when the run starts. A YouTube
    channel is refused here: it can stand for thousands of videos.
    """
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Enter a link beginning with http:// or https://.")
    if is_youtube(url) and youtube_video_id(url) is None and not _youtube_playlist(url):
        raise ValueError(
            "This YouTube link is neither a video nor a playlist. For a channel, "
            "open its Playlists tab and add the playlist you want."
        )
    return url


def _youtube_playlist(url: str) -> bool:
    return bool(parse_qs(urlparse(url).query).get("list"))


def may_be_playlist(url: str) -> bool:
    """Whether a link can stand for several videos. A YouTube link says so
    itself; `watch?v=X&list=Y` means video X. Elsewhere only yt-dlp can tell."""
    if local_path(url) is not None or _PLACE_ON_PAGE.search(url):
        return False
    return not is_youtube(url) or youtube_video_id(url) is None


def youtube_video_id(url: str) -> str | None:
    """The video id a link refers to, or None if it names no single video.

    Two links can spell the same video (`youtu.be/X` and `watch?v=X`), so the id
    is what identity should be based on, not the text the user pasted.
    """
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").lower()
    segments = [segment for segment in parsed.path.split("/") if segment]

    if hostname == "youtu.be":
        return segments[0] if segments else None
    if segments and segments[0] in {"shorts", "embed", "live", "v"}:
        return segments[1] if len(segments) > 1 else None
    return parse_qs(parsed.query).get("v", [None])[0]


def normalize_filename(value: str) -> str:
    filename = value.strip()
    if Path(filename).suffix.lower() in _KNOWN_VIDEO_EXTENSIONS:
        filename = filename[: -len(Path(filename).suffix)].rstrip()

    if not filename:
        raise ValueError("Enter a filename.")
    if filename in {".", ".."} or _INVALID_FILENAME_CHARS.search(filename):
        raise ValueError('The filename cannot contain < > : " / \\ | ? * characters.')
    if filename.endswith((".", " ")):
        raise ValueError("The filename cannot end with a period or space.")
    if is_reserved_filename(filename):
        raise ValueError("That filename is reserved by Windows. Choose another name.")
    return filename


def missing_dependencies(include_downloader: bool = True, youtube: bool = True) -> list[str]:
    """What has to be installed first. yt-dlp is only needed when the queue has links,
    and a JavaScript runtime only when one of them is to YouTube."""
    use_own_programs()  # another window may have moved them since
    missing = []
    if include_downloader and not (own_yt_dlp() if packaged() else shutil.which("yt-dlp")):
        missing.append("yt-dlp")
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if include_downloader and youtube and js_runtime() is None:
        missing.append("Deno")
    if importlib.util.find_spec("faster_whisper") is None:
        missing.append("faster-whisper")
    return missing


def needs_downloader(items: Iterable[BatchItem]) -> bool:
    return any(local_path(item.url) is None for item in items)


def has_youtube_links(items: Iterable[BatchItem]) -> bool:
    return any(is_youtube(item.url) for item in items)


def _as_it_is(path: Path) -> str:
    """A path for yt-dlp's --output, which would fill in `%(id)s` or `$HOME` in it.

    Each `%` and `$` is written as the default of a field that does not exist. `$$`
    does not stand for `$` there, and on Windows `%%` goes wrong beside a `$`.
    """
    return re.sub(r"[%$]", r"%(_|\g<0>)s", str(path))


def build_download_command(options: PipelineOptions) -> list[str]:
    one_video, url = _one_video(options.url)
    output_template = _as_it_is(options.output_directory / options.filename) + ".%(ext)s"
    return [
        *_YT_DLP,
        "--newline",
        "--no-color",
        *one_video,
        "--no-simulate",
        "--progress",
        "--force-overwrites",
        # H.264 video and AAC audio, not YouTube's default best of AV1/VP9 and
        # Opus: Windows' own players play Opus-in-MP4 silently, so the video
        # looked broken although Whisper could hear it fine. H.264 tops out at
        # 1080p on YouTube, which is plenty for a transcript. Separate streams
        # ("bv", not "bv*") keep it on plain HTTPS rather than slow HLS.
        "--format",
        "bv+ba/b/ba",  # the last for sites with sound only, such as podcasts
        "--format-sort",
        "vcodec:h264,acodec:aac",
        "--merge-output-format",
        "mp4",
        "--output",
        output_template,
        "--progress-template",
        "download:YT_PROGRESS:%(progress._percent_str)s|%(progress._speed_str)s|ETA %(progress._eta_str)s",
        "--print",
        "after_move:YT_OUTPUT:%(filepath)s",
        *js_runtime_arguments(),
        *options.sign_in.arguments(),
        url,
    ]


def build_whisper_command(
    video_path: Path, options: PipelineOptions, output_directory: Path | None = None
) -> list[str]:
    command = [
        *worker_command(),
        str(video_path),
        "--model",
        options.model,
        "--output_dir",
        str(output_directory or options.output_directory),
    ]
    if options.language:
        command.extend(("--language", options.language))
    if options.initial_prompt:
        command.extend(("--initial_prompt", options.initial_prompt))
    if options.device != "auto":
        command.extend(("--device", options.device))
    return command


class PipelineRunner:
    def __init__(self) -> None:
        self._cancel_event = threading.Event()
        # Set when a cancel stopped slide images after the transcript was kept,
        # which the queue must still report as a stop.
        self._slides_interrupted = False
        # Set once slide images turn out to be impossible here (numpy missing),
        # so the reason is logged once, not for every video in the queue.
        self._slides_unavailable = False
        self._tried_to_update = False
        # Likewise once no browser to print PDFs with was found.
        self._pdf_unavailable = False
        self._process: subprocess.Popen[str] | None = None
        self._process_lock = threading.Lock()

    def cancel(self) -> None:
        self._cancel_event.set()
        with self._process_lock:
            process = self._process
        if process is None or process.poll() is not None:
            return

        if os.name == "nt":
            subprocess.run(
                ("taskkill", "/PID", str(process.pid), "/T", "/F"),
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
        else:
            process.terminate()

    def run_batch(
        self,
        items: Sequence[BatchItem],
        template: PipelineOptions,
        on_log: LogCallback,
        on_stage: StageCallback,
        on_item: ItemCallback,
        skip_existing: bool = True,
        on_outcome: OutcomeCallback | None = None,
        on_queue: QueueCallback | None = None,
    ) -> BatchReport:
        """Work through the queue, one link at a time.

        A playlist among the items is replaced by its videos first, and
        `on_queue` is then told what the queue has become.

        A failure is recorded and the queue continues: one dead link should not
        cost the user the rest of a long list. Cancelling stops the queue, since
        that is a deliberate "stop everything" rather than a per-item problem.

        The cancel flag is deliberately not cleared here. A runner is built fresh
        per run, so it already starts clear, and clearing it on this thread would
        discard a cancel made between constructing the runner and getting here.
        """
        outcomes: list[ItemOutcome] = []
        taken: set[str] = set()
        owners = folder_owners(template.save_directory)
        cancelled = False
        index = 0

        def record(outcome: ItemOutcome) -> None:
            outcomes.append(outcome)
            if on_outcome:
                on_outcome(index, outcome)

        try:
            items, unreadable = self._expand(
                items, template, owners if skip_existing else {}, on_log, on_stage)
        except PipelineCancelled:
            return BatchReport(outcomes, cancelled=True)
        if on_queue:
            on_queue(items)

        for index, item in enumerate(items, start=1):
            if self._cancel_event.is_set():
                cancelled = True
                break

            on_item(index, len(items), item)
            if item.url in unreadable:
                on_log(f"[{index}/{len(items)}] Failed: {unreadable[item.url]}")
                record(ItemOutcome(item, item.name or item.label, ItemStatus.FAILED,
                                   message=unreadable[item.url]))
                continue
            video_id = source_id(item.url)

            # Settled before the title lookup, so resuming a finished queue costs
            # no metadata calls and cannot report a failure for a saved video.
            try:
                done = self._finished_name(item, video_id, owners, template, taken)
            except OSError as error:
                # A folder that cannot be read (access denied, a dropped network
                # share) fails this link only, like any other per-item problem.
                on_log(f"[{index}/{len(items)}] Failed: {error}")
                record(ItemOutcome(item, item.label, ItemStatus.FAILED, message=str(error)))
                continue
            if skip_existing and done:
                on_log(f"[{index}/{len(items)}] Already transcribed, skipping: {done}")
                taken.add(done)
                self._fill_in(template, done, on_log, on_stage)
                record(ItemOutcome(item, done, ItemStatus.SKIPPED))
                continue

            try:
                name = self._claim_name(
                    item, video_id, owners, template, taken, on_log,
                    adopt_unmarked=skip_existing,
                )
            except PipelineCancelled:
                cancelled = True
                record(ItemOutcome(item, item.label, ItemStatus.CANCELLED, message="Cancelled."))
                break
            except (PipelineError, OSError) as error:
                on_log(f"[{index}/{len(items)}] Failed: {error}")
                record(ItemOutcome(item, item.label, ItemStatus.FAILED, message=str(error)))
                continue

            # Claimed even when skipped below, so the next item cannot take it.
            taken.add(name)

            # Only known once the title is: a folder of that name with a
            # transcript but no .url.
            options = replace(template, url=item.url, filename=name)
            try:
                already = skip_existing and (options.output_directory / f"{name}.txt").is_file()
            except OSError as error:
                on_log(f"[{index}/{len(items)}] Failed: {error}")
                record(ItemOutcome(item, name, ItemStatus.FAILED, message=str(error)))
                continue
            if already:
                on_log(f"[{index}/{len(items)}] Already transcribed, skipping: {name}")
                self._fill_in(template, name, on_log, on_stage)
                record(ItemOutcome(item, name, ItemStatus.SKIPPED))
                continue

            on_log(f"[{index}/{len(items)}] {name}")
            try:
                result = self._run_one(options, on_log, on_stage)
            except PipelineCancelled:
                cancelled = True
                # Recorded, or the item in flight is neither done, skipped nor
                # failed and the report's numbers do not add up.
                record(ItemOutcome(item, name, ItemStatus.CANCELLED, message="Cancelled."))
                break
            except (PipelineError, OSError) as error:
                on_log(f"[{index}/{len(items)}] Failed: {error}")
                record(ItemOutcome(item, name, ItemStatus.FAILED, message=str(error)))
                continue

            record(ItemOutcome(item, name, ItemStatus.DONE, result=result))

        # A cancel during the last item's slide images keeps that item's
        # transcript (DONE or SKIPPED above) but still reports the stop. A cancel
        # pressed after the work ended stopped nothing, so it does not count.
        cancelled = cancelled or self._slides_interrupted
        if outcomes:
            # Also after a cancel: the lectures finished so far belong on it.
            self._write_site(template.save_directory, on_log)
        return BatchReport(outcomes=outcomes, cancelled=cancelled)

    @staticmethod
    def _write_site(base: Path, on_log: LogCallback) -> None:
        """Rebuild the course page. Never fails the run: it can be made again."""
        try:
            path = write_site(base, video_link)
        except (OSError, ValueError) as error:
            on_log(f"Course notes page not saved: {error}")
            return
        if path is not None:
            on_log(f"Saved course notes: {path}")

    def _fill_in(
        self,
        template: PipelineOptions,
        name: str,
        on_log: LogCallback,
        on_stage: StageCallback,
    ) -> None:
        """Bring a skipped video's folder up to date: slide images, then notes.

        Notes and the PDF are written when the folder has none yet, or when
        the slide images are newer than they are. Notes the user edited are
        never written over, not even then.
        """
        directory = template.save_directory / name
        had_slides = self._has_slides(directory)
        self._fill_in_slides(template, name, on_log, on_stage)
        if self._cancel_event.is_set():
            return  # the next run sees what is out of date
        notes = notes_path(directory, name)
        wrote_notes = False
        if not self._exists(notes):
            wrote_notes = self._write_notes(directory, name, on_log)
        elif older_than_slides(notes, directory):
            # Asked now rather than before the images, which take minutes.
            if not self._notes_edited(directory, name):
                wrote_notes = self._write_notes(directory, name, on_log)
            elif not had_slides:
                on_log(f"  You edited {notes.name}, so it is left without the new slide "
                       "images. Rename it and start the queue again for notes with them.")
        pdf = pdf_path(directory, name)
        if template.save_pdf and (wrote_notes or not self._exists(pdf)
                                  or older_than_slides(pdf, directory)):
            self._write_pdf(directory, name, on_log)

    def _expand(
        self,
        items: Sequence[BatchItem],
        template: PipelineOptions,
        owners: Collection[str],
        on_log: LogCallback,
        on_stage: StageCallback,
    ) -> tuple[list[BatchItem], dict[str, str]]:
        """Put the videos of each playlist in its place.

        Also returns the links that could not be read, with the reason: they stay
        in the queue, to be reported as failed in their turn. A video that came
        up before is dropped. `owners` are the videos already saved, whose links
        need no asking.
        """
        expanded: list[BatchItem] = []
        unreadable: dict[str, str] = {}
        seen: dict[str, int] = {}
        for item in items:
            found = [item]
            if may_be_playlist(item.url) and source_id(item.url) not in owners:
                on_stage("Reading the link", None)
                try:
                    found = self._videos_behind(item, template.sign_in, on_log)
                except PipelineCancelled:
                    raise
                except PipelineError as error:
                    unreadable[item.url] = str(error)
            for video in found:
                key = source_id(video.url) or video.url
                if key not in seen:
                    seen[key] = len(expanded)
                    expanded.append(video)
                elif video.name and not expanded[seen[key]].name:
                    # The line that names a video says more than a playlist it is in.
                    expanded[seen[key]] = replace(expanded[seen[key]], name=video.name)
        return expanded, unreadable

    def _videos_behind(
        self, item: BatchItem, sign_in: SignIn, on_log: LogCallback
    ) -> list[BatchItem]:
        entries: list[dict] = []

        def collect(line: str) -> None:
            if line.startswith(_ENTRY_PREFIX):
                entries.append(json.loads(line.removeprefix(_ENTRY_PREFIX)))
            else:
                on_log(line)

        try:
            self._run_yt_dlp(build_entries_command(item.url, sign_in), collect, sign_in)
        except PipelineCancelled:
            raise
        except PipelineError as error:
            # One video that cannot be had makes yt-dlp fail, after listing the rest.
            if not entries:
                raise
            on_log(f"  Not everything behind this link could be listed: {error}")
        if not entries:
            raise PipelineError(
                "No videos were found behind this link. If it is a playlist, check that "
                "it exists and is not private.")
        if entries[0].get("playlist_index") is None:  # a single video, so as it was
            return [item if item.name else replace(item, title=entries[0].get("title") or None)]
        available = [entry for entry in entries if entry.get("title") not in _UNAVAILABLE]
        if len(available) < len(entries):
            on_log(f"  Left out {len(entries) - len(available)} private or deleted video(s).")
        if not available:
            raise PipelineError("Every video of this playlist is private or deleted.")
        safe = [entry for entry in available if not _unsafe_link(_entry_link(entry))]
        if len(safe) < len(available):
            on_log(f"  Left out {len(available) - len(safe)} item(s) whose link is not to "
                   "a web page.")
        if not safe:
            raise PipelineError("No item of this playlist has a link to a web page.")
        videos = playlist_items(item.url, safe)
        if item.name and len(videos) > 1:
            raise PipelineError(
                f"This link is a playlist of {len(videos)} videos, so it cannot be given "
                "one name. Take the name off the line.")
        if item.name:
            return [replace(videos[0], name=item.name)]
        on_log(f"Playlist: {len(videos)} videos behind {item.url}")
        return videos

    @staticmethod
    def _exists(path: Path) -> bool:
        """Whether a file is there; an unreadable folder counts as yes, so
        nothing is written into it."""
        try:
            return path.exists()
        except OSError:
            return True

    @staticmethod
    def _notes_edited(directory: Path, name: str) -> bool:
        try:
            return notes_edited(directory, name)
        except (OSError, ValueError):
            return True  # cannot tell, so assume there is something to lose

    @staticmethod
    def _has_slides(directory: Path) -> bool:
        try:
            return not slides_missing(directory)
        except OSError:
            return False

    @staticmethod
    def _write_notes(directory: Path, name: str, on_log: LogCallback) -> bool:
        """Write the slide notes, saying whether any were written. Never fails
        the item: they can be made again."""
        try:
            path = write_notes(directory, name)
        except (OSError, ValueError) as error:  # UnicodeDecodeError is a ValueError
            on_log(f"  Notes failed, transcript kept: {error}")
            return False
        if path is not None:
            on_log(f"Saved notes: {path}")
        return path is not None

    def _write_pdf(self, directory: Path, name: str, on_log: LogCallback) -> None:
        """Print the notes as a PDF. Never fails the item."""
        if self._pdf_unavailable:
            return
        try:
            path = write_pdf(directory, name)
        except NoBrowserError as error:
            self._pdf_unavailable = True
            on_log(f"  PDF not saved, transcript kept: {error}")
            return
        except (NotesError, OSError, ValueError) as error:
            on_log(f"  PDF not saved, transcript kept: {error}")
            return
        if path is not None:
            on_log(f"Saved PDF: {path}")

    def _fill_in_slides(
        self,
        template: PipelineOptions,
        name: str,
        on_log: LogCallback,
        on_stage: StageCallback,
    ) -> None:
        """Add slide images to a video skipped as already transcribed.

        Videos transcribed with slide images off get them from the saved video
        rather than by downloading anything again. Whichever skip found
        the folder, this is the same step. A cancel stops the images only; the
        loop sees the cancel and stops the queue.
        """
        directory = template.save_directory / name
        try:
            unfinished = (directory / _SLIDES_WANTED).is_file()
            if not template.save_slides or not (template.fill_in_slides or unfinished):
                return
            if not slides_missing(directory):
                self._say_if_done_the_other_way(directory, template, on_log)
                return
        except OSError as error:
            on_log(f"  Could not check for slide images: {error}")
            return
        video = (find_video(directory, name) or find_sound(directory, name)
                 or self._source_file(directory, name))
        if video is None:
            on_log("  No saved video to take slide images from.")
            return
        if video.suffix.lower() in _AUDIO_EXTENSIONS:
            return
        try:
            self._save_slides(video, on_log, on_stage, directory / SLIDES_DIRNAME,
                              presenter=template.slides_presenter)
            self._slides_done(directory)
        except PipelineCancelled:
            self._slides_interrupted = True
            on_log("  Slide images stopped; the transcript is kept.")
        # Otherwise the window keeps saying "Saving slide images" with a spinning
        # bar through every later skipped item.
        on_stage("Skipped", 100)

    @staticmethod
    def _slides_done(directory: Path) -> None:
        try:
            if not slides_missing(directory):
                (directory / _SLIDES_WANTED).unlink(missing_ok=True)
        except OSError:
            pass  # the images are there, which is asked first

    @staticmethod
    def _say_if_done_the_other_way(
        directory: Path, template: PipelineOptions, on_log: LogCallback
    ) -> None:
        """Finished images are never replaced here: they may have been done
        the other way on purpose, for this one lecture."""
        made = slides_presenter(directory)
        if made is not None and made != template.slides_presenter:
            how = "with the presenter taken out" if made else "without taking a presenter out"
            on_log(f"  Kept the slide images, which were made {how}. To have them made "
                   "again, delete the frames folder and start the queue again.")

    @staticmethod
    def _source_file(directory: Path, name: str) -> Path | None:
        """The file on disk a folder was transcribed from, if it is still there."""
        try:
            text = (directory / f"{name}.url").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return None
        for line in text.splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key.strip().upper() == "URL":
                path = local_path(value.strip())
                return path if path is not None and path.is_file() else None
        return None

    def _finished_name(
        self,
        item: BatchItem,
        video_id: str | None,
        owners: dict[str, str],
        template: PipelineOptions,
        taken: Collection[str],
    ) -> str | None:
        """The folder already holding a transcript of *this* video, if any.

        Ownership matters, not just the name: an inline name pointing at a folder
        that belongs to a different video must not count as "already
        transcribed", or a video the user explicitly asked for would never be
        fetched.
        """
        claimed = {existing.casefold() for existing in taken}
        candidates = []
        if video_id and video_id in owners:
            candidates.append(owners[video_id])
        if item.name:
            candidates.append(item.name)

        for name in candidates:
            if name.casefold() in claimed:
                continue
            directory = template.save_directory / name
            if not (directory / f"{name}.txt").is_file():
                continue
            # An unmarked folder (no .url at all) was made by hand or copied
            # without its shortcut; treat it as ours so it resumes instead of
            # being transcribed again. A .url that names no readable video is not
            # unmarked: it may well be another video's.
            if other_video_in(directory, name, video_id) is None:
                return name
        return None

    def _claim_name(
        self,
        item: BatchItem,
        video_id: str | None,
        owners: dict[str, str],
        template: PipelineOptions,
        taken: Collection[str],
        on_log: LogCallback,
        adopt_unmarked: bool = False,
    ) -> str:
        """Decide which folder this video gets.

        Whichever way the name is chosen, a folder whose .url names a different
        video is never handed out: yt-dlp and Whisper would overwrite that
        video's transcript and source link without a word.

        An inline name is an instruction, so it is used exactly as given or not
        at all. If another video already holds that folder the link fails with
        the reason, rather than quietly becoming `name (2)`: the user picked that
        name, often a lesson code, and a renamed folder would hide the clash.
        Only a name repeated within this batch is numbered.

        A title-derived name has to be checked against the folders already on
        disk as well: two different videos really do share a title, and reusing
        a folder would either skip a video that was never transcribed or
        overwrite one that was. With `adopt_unmarked`, a folder with the title's
        transcript but no .url (made by hand, or copied without its shortcut)
        is taken to be this video's, so the caller can skip it as finished; without it
        (that is, when existing transcripts are to be replaced) nothing vouches
        that the transcript is this video's, so it gets a folder of its own.
        """
        claimed = {existing.casefold() for existing in taken}

        if item.name:
            if item.name.casefold() not in claimed:
                directory = template.save_directory / item.name
                owner = other_video_in(directory, item.name, video_id)
                if owner:
                    raise PipelineError(folder_clash_message(directory, item.url, owner))
                return item.name
            # Already used by another link in this queue, so a number is added
            # anyway. A numbered folder with no .url was made by hand, never by
            # this app, so it is not adopted.
            return self._free_name(item.name, video_id, template, claimed, False)

        # A folder already holding this video wins over its current title, which
        # the uploader may have changed since it was saved.
        known = owners.get(video_id or "")
        if known and known.casefold() not in claimed:
            return known

        base = self._resolve_name(item, template.sign_in, on_log)
        return self._free_name(base, video_id, template, claimed, adopt_unmarked)

    @staticmethod
    def _free_name(
        base: str,
        video_id: str | None,
        template: PipelineOptions,
        claimed: Collection[str],
        adopt_unmarked: bool,
    ) -> str:
        """The first of `base`, `base (2)`… that this video may write into."""
        for candidate in name_candidates(base):
            if candidate.casefold() in claimed:
                continue
            directory = template.save_directory / candidate
            if not directory.is_dir():
                return candidate
            owner = folder_video_id(directory, candidate)
            # The same video coming back is a resume.
            if owner is not None and owner == video_id:
                return candidate
            # A transcript but no .url: made by hand or copied without it.
            if (
                adopt_unmarked
                and owner is None
                and not has_source_link(directory, candidate)
                and (directory / f"{candidate}.txt").is_file()
            ):
                return candidate
            # Anything else needs its own folder: another video's, or one with
            # nothing to vouch for it.
        raise PipelineError(f"Could not find a free folder name for {base!r}.")

    def _resolve_name(self, item: BatchItem, sign_in: SignIn, on_log: LogCallback) -> str:
        """Name an unnamed link after the video itself.

        Asking yt-dlp for the title up front costs one quick metadata call, and
        names every folder after its video. A file on disk is named after
        itself.
        """
        path = local_path(item.url)
        if path is not None:
            return sanitize_filename(path.stem)
        if item.title:
            return sanitize_filename(item.title)
        title = ""

        def collect(line: str) -> None:
            nonlocal title
            # stderr is merged into this stream, so pick the line yt-dlp tagged
            # rather than the first non-empty one, which could be a warning.
            if line.startswith("YT_TITLE:") and not title:
                title = line.removeprefix("YT_TITLE:").strip()
            on_log(line)

        try:
            self._run_yt_dlp(build_title_command(item.url, sign_in), collect, sign_in)
        except PipelineCancelled:
            raise
        except PipelineError as error:
            # The caller reports every claim failure as "Failed: …", folder
            # clashes included, so say which step this was.
            raise PipelineError(f"Could not read the title: {error}") from error
        if not title:
            raise PipelineError(f"yt-dlp did not report a title for {item.url}.")
        return sanitize_filename(title)

    def _run_one(
        self,
        options: PipelineOptions,
        on_log: LogCallback,
        on_stage: StageCallback,
    ) -> PipelineResult:
        # The last line of defence, ahead of the first write: whoever chose this
        # folder, it must not belong to another video.
        owner = other_video_in(
            options.output_directory, options.filename, source_id(options.url)
        )
        if owner:
            raise PipelineError(
                folder_clash_message(options.output_directory, options.url, owner)
            )

        options.output_directory.mkdir(parents=True, exist_ok=True)

        # Written before the download so the link survives a cancelled or failed run.
        source_path = write_source_url(options)
        on_log(f"Saved source link: {source_path}")

        local = local_path(options.url)
        if local is None:
            on_stage("Downloading video", 0)
            video_path = self._download(options, on_log, on_stage)
            self._raise_if_cancelled()
        else:
            # Read where it is: copying a lecture recording would double the
            # space it takes. The .url beside the transcript points back to it.
            if not local.is_file():
                raise PipelineError(f"{local} was not found.")
            video_path = local
        transcript_path, subtitles_path = self._transcribe(video_path, options, on_log, on_stage)

        # A recording of sound alone has no slides, which is nothing to report.
        if options.save_slides and video_path.suffix.lower() not in _AUDIO_EXTENSIONS:
            try:
                (options.output_directory / _SLIDES_WANTED).touch()
                self._save_slides(video_path, on_log, on_stage,
                                  options.output_directory / SLIDES_DIRNAME,
                                  presenter=options.slides_presenter)
                self._slides_done(options.output_directory)
            except PipelineCancelled:
                # The transcript is complete, so this video is done; the loop
                # sees the cancel and stops the rest of the queue.
                self._slides_interrupted = True
                on_log("  Slide images stopped; the transcript is kept.")

        # Written even without slides: timed paragraphs are notes in their own right.
        wrote_notes = self._write_notes(options.output_directory, options.filename, on_log)
        if wrote_notes and options.save_pdf:
            on_stage("Saving PDF", None)
            self._write_pdf(options.output_directory, options.filename, on_log)

        on_stage("Transcribed", 100)
        return PipelineResult(
            video_path=video_path,
            transcript_path=transcript_path,
            source_path=source_path,
            subtitles_path=subtitles_path,
        )

    def _transcribe(
        self,
        media: Path,
        options: PipelineOptions,
        on_log: LogCallback,
        on_stage: StageCallback,
    ) -> tuple[Path, Path | None]:
        """Run Whisper, ending with `<folder>/<name>.txt` and `<name>.srt`.

        The output is named after the input file, which need not match the folder
        name (a file on disk keeps its own name; a long one is shortened, a clash
        numbered). So it goes into a scratch folder first, and both files are
        moved into place from there. The transcript goes last, because a folder
        with one counts as finished.
        """
        scratch = options.output_directory / ".whisper-output"
        shutil.rmtree(scratch, ignore_errors=True)
        scratch.mkdir()
        try:
            on_stage("Transcribing with Whisper", None)
            self._run_whisper(build_whisper_command(media, options, scratch), on_log, on_stage)
            self._raise_if_cancelled()
            produced = scratch / f"{media.stem}.txt"
            if not produced.is_file():
                raise PipelineError(
                    f"Whisper finished but the transcript was not found at {produced}."
                )
            subtitles_path: Path | None = None
            timed = scratch / f"{media.stem}.srt"
            if timed.is_file():
                subtitles_path = options.output_directory / f"{options.filename}.srt"
                timed.replace(subtitles_path)
            else:
                on_log("  Whisper wrote no subtitles, so this video gets no timings.")
            transcript_path = options.output_directory / f"{options.filename}.txt"
            produced.replace(transcript_path)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        return transcript_path, subtitles_path

    def _run_whisper(
        self, command: Sequence[str], on_log: LogCallback, on_stage: StageCallback
    ) -> None:
        """Run the transcriber, showing how far it is and, if it fails, why."""
        reason = ""

        def handle_line(line: str) -> None:
            nonlocal reason
            if line.startswith(PROGRESS_PREFIX):
                percent = line.removeprefix(PROGRESS_PREFIX).strip(" %")
                on_stage("Transcribing with Whisper", int(percent))
                return
            if line.startswith(ERROR_PREFIX):
                reason = line.removeprefix(ERROR_PREFIX).strip()
            on_log(line)

        try:
            self._run_command(command, handle_line)
        except PipelineCancelled:
            raise
        except PipelineError as error:
            raise PipelineError(f"Whisper failed: {reason or error}") from error

    def _save_slides(
        self,
        video_path: Path,
        on_log: LogCallback,
        on_stage: StageCallback,
        frames_directory: Path | None = None,
        presenter: bool = False,
    ) -> None:
        """Save slide images into `frames_directory`, by default beside the
        video. Never fails the item: the transcript is already written, and
        slides can be made again later."""
        if self._slides_unavailable:
            return
        try:
            from .keyframes import PRESENTER, SLIDES, KeyframesCancelled, extract_keyframes
        except ImportError as error:  # numpy or Pillow not installed
            self._slides_unavailable = True
            on_log(f"  Slide images are off for this run, transcripts are kept: {error}. "
                   f"Run in {TERMINAL}: {pip_command('-r requirements.txt')}")
            return

        on_stage("Saving slide images", None)
        try:
            extract_keyframes(
                video_path,
                output_directory=frames_directory,
                settings=PRESENTER if presenter else SLIDES,
                on_log=on_log,
                should_stop=self._cancel_event.is_set,
            )
        except KeyframesCancelled as error:
            raise PipelineCancelled(str(error)) from error
        except Exception as error:  # noqa: BLE001 - reported, transcript kept
            on_log(f"  Slide images failed, transcript kept: {error}")
        self._raise_if_cancelled()

    def _download(
        self,
        options: PipelineOptions,
        on_log: LogCallback,
        on_stage: StageCallback,
    ) -> Path:
        output_path: Path | None = None

        def handle_line(line: str) -> None:
            nonlocal output_path
            if line.startswith("YT_OUTPUT:"):
                output_path = Path(line.removeprefix("YT_OUTPUT:").strip())
                on_log(f"Saved video: {output_path}")
                return

            progress_match = _PROGRESS_PATTERN.search(line)
            if progress_match:
                percent = min(100, max(0, int(float(progress_match.group(1)))))
                on_stage("Downloading video", percent)
            on_log(line)

        self._run_yt_dlp(build_download_command(options), handle_line, options.sign_in)
        if output_path is None or not output_path.is_file():
            raise PipelineError("yt-dlp finished but did not report a downloaded video file.")
        return output_path

    def _run_yt_dlp(
        self, command: Sequence[str], on_log: LogCallback, sign_in: SignIn
    ) -> None:
        """Run yt-dlp, and on failure report its own reason plus what to do.

        Without this the user sees only "exited with code 1", while the line that
        says why ("Join this channel…", "Private video") scrolls past in the log.
        """
        use_own_programs()  # another window may have moved them since
        # Before they are held: it could not replace itself then.
        self._keep_yt_dlp_current(on_log)
        recent: deque[str] = deque(maxlen=40)

        def collect(line: str) -> None:
            recent.append(line)
            on_log(line)

        try:
            with hold_link_programs():
                use_own_programs()  # from the place they are held in
                self._run_command(command, collect)
        except PipelineCancelled:
            raise
        except PipelineError as error:
            raise PipelineError(
                describe_yt_dlp_failure(str(error), list(recent), sign_in)
            ) from error

    def _keep_yt_dlp_current(self, on_log: LogCallback) -> None:
        """Let the app's own yt-dlp update itself, once a day, when it is needed.

        YouTube breaks an old one every few weeks. Failing to update, offline say,
        is no reason to stop: the copy at hand may well do. Nor to try again before
        every video, which takes yt-dlp half a minute where GitHub is blocked.
        """
        if self._tried_to_update or not yt_dlp_update_due():
            return
        self._tried_to_update = True
        on_log("Checking for a newer yt-dlp…")
        try:
            self._run_command([*_YT_DLP, "-U"], on_log)
        except PipelineCancelled:
            raise
        except PipelineError as error:
            on_log(f"  yt-dlp was not updated: {error}")
        else:
            yt_dlp_updated()

    def _run_command(self, command: Sequence[str], on_log: LogCallback) -> None:
        self._raise_if_cancelled()
        if packaged() and command[0] == "yt-dlp":
            # A second window may have moved or removed it since the UI check.
            program = own_yt_dlp()
            if program is None:
                raise PipelineError("Open Download… and get Support for links before using links.")
            command = [str(program), *command[1:]]
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        child_environment = os.environ.copy()
        child_environment["PYTHONIOENCODING"] = "utf-8"
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creation_flags,
                env=child_environment,
            )
        except OSError as error:
            raise PipelineError(f"Could not start {command[0]}: {error}") from error

        with self._process_lock:
            self._process = process

        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                line = raw_line.rstrip()
                if line:
                    on_log(line)
            return_code = process.wait()
        finally:
            with self._process_lock:
                self._process = None

        self._raise_if_cancelled()
        if return_code != 0:
            raise PipelineError(f"{command[0]} exited with code {return_code}.")

    def _raise_if_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise PipelineCancelled("The operation was cancelled.")
