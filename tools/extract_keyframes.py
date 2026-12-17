"""Save slide images for videos that are already downloaded.

The app does this as part of a run when "Save slide images" is on. This is for
folders done before that, or for redoing them after the settings change:

    python tools/extract_keyframes.py "D:\\Videos\\French course" --presenter
    python tools/extract_keyframes.py "D:\\Videos\\French course" --presenter --redo
    python tools/extract_keyframes.py "D:\\Videos\\French course\\Lesson 1\\Lesson 1.mp4" --presenter

--presenter is for videos with a teacher standing in front of the slides, who is
taken out of the images; --no-presenter takes the slides as they are, which is
right for a screen recording or a slide deck. Without either it goes by what was
chosen for the folder in the window, else by how its finished videos were done, and
says which.

A folder argument is either one video's folder, or a folder of them (a course):
whichever it holds. Folders that already have a finished set (frames/frames.json)
are skipped unless --redo is given, and it says how many of those were made the
other way (with --presenter, or without); video folders with no saved video are
listed, and a folder with no video folders in it (a channel whose videos sit
one level deeper, in group folders) is said so. Besides frames/, only what shows
its images is written: notes, their PDF and the course page, where there are any.
A lecture whose notes were edited by hand is left out, since they would lose
their images: rename the notes first. Videos and transcripts are only read. It will not start while a run (the window or
run_queue.py) holds the course's lock, since that run may be writing frames/.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# Run as a plain script, so the package next door is not importable by default.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from slidelogue.keyframes import (  # noqa: E402
    FRAMES_DIRNAME,
    PRESENTER,
    SLIDES,
    KeyframeSettings,
    clean_up,
    extract_keyframes,
)
from slidelogue.course_site import site_path, write_site  # noqa: E402
from slidelogue.notes import (  # noqa: E402
    NotesError,
    notes_edited,
    notes_path,
    pdf_path,
    write_notes,
    write_pdf,
)
from slidelogue.pipeline import (  # noqa: E402
    _KNOWN_VIDEO_EXTENSIONS,
    find_video,
    presenter_for,
    slides_missing,
    slides_presenter,
    video_link,
)
from slidelogue.run_lock import busy_message, take_lock  # noqa: E402


# What the app leaves in a video folder, each named after the folder itself.
_OWN_FILES = (".txt", ".url", *sorted(_KNOWN_VIDEO_EXTENSIONS))


def _subfolders(folder: Path) -> list[Path]:
    return sorted(entry for entry in folder.iterdir()
                  if entry.is_dir() and not entry.name.startswith(".")
                  and entry.name != FRAMES_DIRNAME)


def is_video_folder(folder: Path) -> bool:
    """A folder the app made for one video, as a course's subfolder.

    Its own files are named after it; one renamed by hand keeps its files' old
    names, so any video in it counts too.
    """
    try:
        if any((folder / f"{folder.name}{suffix}").is_file() for suffix in _OWN_FILES):
            return True
        return find_video(folder, folder.name) is not None
    except OSError:
        return False


def _is_lesson_target(folder: Path) -> bool:
    """Whether a folder passed on the command line is itself one video's.

    A stray video does not make a channel one video: if any of its subfolders
    holds video folders (group folders, say), it is a channel. Other
    subfolders (notes, say) do not change a lesson into anything else.
    """
    if any((folder / f"{folder.name}{suffix}").is_file() for suffix in _OWN_FILES):
        return True
    if find_video(folder, folder.name) is None:
        return False
    return not any(is_video_folder(grandchild)
                   for child in _subfolders(folder) for grandchild in _subfolders(child))


class NoVideoFolders(Exception):
    pass


def plan(target: Path) -> tuple[list[Path], Path]:
    """The video folders to look at, and the course folder to lock.

    Decided once, in this order: a folder of video folders is a course, even if
    it also holds a video or notes named after itself; failing that, a video's
    own folder is a lesson; anything else has nothing to do.
    """
    target = target.resolve()  # so parents mean something for "." or a bare name
    if target.is_file():
        return [target.parent], target.parent.parent
    children = [child for child in _subfolders(target) if is_video_folder(child)]
    if children:
        return children, target
    if _is_lesson_target(target):
        return [target], target.parent
    raise NoVideoFolders(target)


def lock_folder(target: Path) -> Path:
    return plan(target)[1]


def videos_under(target: Path, redo: bool) -> tuple[list[Path], list[str]]:
    """The videos to do, and the video folders that have no saved video."""
    if target.is_file():
        target = target.resolve()
        done = not slides_missing(target.parent) and not _shown_instead(target)
        return ([] if done and not redo else [target]), []
    found, without_video = [], []
    for folder in plan(target)[0]:
        if not redo and not slides_missing(folder):
            continue
        video = find_video(folder, folder.name)
        if video is None:
            without_video.append(folder.name)
        else:
            found.append(video)
    return found, without_video


def _shown_instead(video: Path) -> str | None:
    """The other video beside this one whose images are in the folder, if any."""
    try:
        index = json.loads(
            (video.parent / FRAMES_DIRNAME / "frames.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    name = index.get("video") if isinstance(index, dict) else None
    if not isinstance(name, str) or name == video.name or not (video.parent / name).is_file():
        return None
    return name


def made_the_other_way(target: Path, presenter: bool) -> int:
    """How many video folders have finished images made with the other choice."""
    return sum(slides_presenter(folder) is (not presenter) for folder in plan(target)[0])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("target", type=Path, help="a video file, or a folder of video folders")
    parser.add_argument("--redo", action="store_true", help="also redo folders that have slides")
    parser.add_argument("--presenter", action=argparse.BooleanOptionalAction,
                        help="a teacher stands in front of the slides, to be taken out; "
                             "default: as chosen for the folder, or as done before")
    args = parser.parse_args(argv)

    if not args.target.exists():
        print(f"Not found: {args.target}")
        return 2
    try:
        _, root = plan(args.target)
        videos, without_video = videos_under(args.target, args.redo)
        folders = plan(args.target)[0]
        one = folders[0] if folders != [root] and len(folders) == 1 else None
        presenter, why = presenter_for(root, args.presenter, one)
        other_way = 0 if args.redo else made_the_other_way(args.target, presenter)
    except NoVideoFolders:
        print(f"No video folders in {args.target}. If its videos sit in group folders "
              "one level down, run this on one of those.")
        return 2
    except OSError as error:  # a drive that went away, access denied
        print(f"Could not read {args.target}: {error}")
        return 2

    if without_video:
        shown = ", ".join(without_video[:5]) + ("…" if len(without_video) > 5 else "")
        print(f"{len(without_video)} folder(s) have no saved video, so no slide images: {shown}")
    if other_way:
        print(f"{other_way} folder(s) keep slide images made "
              f"with {'--no-presenter' if presenter else '--presenter'}; "
              "add --redo to replace them.")
    if not videos:
        if not without_video:
            print("Nothing to do: every video folder already has slide images.")
        return 0  # a folder without its video is reported, not a failure

    print(f"Presenter {'taken out' if presenter else 'not taken out'} ({why}).")
    lock = take_lock(root)
    if lock is None:
        print(busy_message(root))
        return 3
    try:
        try:
            return _extract(videos, lock, PRESENTER if presenter else SLIDES)
        finally:  # also after Ctrl+C: what was done by then has new images
            _update_site(root)
    finally:
        lock.release()


def _extract(videos: list[Path], lock, settings: KeyframeSettings = SLIDES) -> int:
    failed = 0
    for number, video in enumerate(videos, 1):
        lock.refresh()  # for other computers, which judge the lock by its age
        started = time.monotonic()
        print(f"[{number}/{len(videos)}] {video.parent.name}")
        folder = video.parent
        clean_up(folder / FRAMES_DIRNAME)  # puts back what a killed run took out
        other = _shown_instead(video)
        if other:
            print(f"  left as it is: the slide images there are of {other}. "
                  f"Put {video.name} in a folder of its own.")
            continue
        # A folder renamed by hand keeps its files' old names.
        names = [name for name in dict.fromkeys((folder.name, video.stem))
                 if notes_path(folder, name).is_file()]
        edited = [notes_path(folder, name).name for name in names if _edited(folder, name)]
        if edited and not slides_missing(folder):
            print(f"  left as it is: {edited[0]} was edited by hand and shows its slide images. "
                  "Rename it first to have them made again.")
            continue
        try:
            saved = extract_keyframes(video, settings=settings)
        except Exception as error:  # noqa: BLE001 - report and carry on
            failed += 1
            print(f"  failed: {error}")
            continue
        print(f"  {len(saved)} slides in {time.monotonic() - started:.0f}s")
        for name in names:
            _update_notes(folder, name)
    print(f"Done: {len(videos) - failed} saved, {failed} failed.")
    return 1 if failed else 0


def _edited(folder: Path, name: str) -> bool:
    try:
        return notes_edited(folder, name)
    except (OSError, ValueError):
        return True  # cannot tell, so assume there is something to lose


def _update_notes(folder: Path, name: str) -> None:
    """Write the notes again, since they link to images that are gone."""
    if _edited(folder, name):  # meanwhile, or before there were any images
        print(f"  {notes_path(folder, name).name} was edited by hand, so it is left as it is.")
        return
    try:
        write_notes(folder, name)
        if pdf_path(folder, name).is_file():
            write_pdf(folder, name)
    except (NotesError, OSError, ValueError) as error:
        print(f"  Notes not updated: {error}")


def _update_site(root: Path) -> None:
    try:
        if site_path(root).is_file():
            write_site(root, video_link)
    except (OSError, ValueError) as error:
        print(f"Course notes page not updated: {error}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
