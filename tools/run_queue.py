"""Work through a long queue without the window: download, transcribe, slides.

    python tools/run_queue.py "D:\\Videos\\French course\\queue.txt" --presenter
    python tools/run_queue.py "D:\\Videos\\French course" --presenter    (finds queue*.txt)

--presenter is for a teacher standing in front of the slides, who is taken out
of the slide images; --no-presenter is for plain slides. Without either it goes
by what was chosen for the folder in the window, else by how its finished videos
were done, and the log says which.

The queue file is what the window's links box takes (one `<url> | <name>` per
line, `#` comments). Videos are saved next to the queue file unless --save-dir
says otherwise. It is the same runner as the window, so it resumes the same
way: a video whose folder already holds its transcript is skipped, and one
that still lacks slide images gets them from the saved video. Stopping it
(Ctrl+C, closing the console, a crash, a reboot) loses at most the video in
progress; running it again carries on from there.

The sign-in (cookies file or browser) is the one last chosen in the window.
Work is reported in batches of --batch videos.
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Run as a plain script, so the package next door is not importable by default.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from slidelogue.downloads import installed_models  # noqa: E402
from slidelogue.pipeline import (  # noqa: E402
    COOKIE_BROWSERS,
    SCENARIOS,
    PipelineOptions,
    PipelineRunner,
    SignIn,
    cookie_file_problem,
    describe_transcription,
    has_youtube_links,
    missing_dependencies,
    needs_downloader,
    parse_batch_input,
    presenter_for,
    scenario_for_label,
)
from slidelogue.programs import use_own_programs  # noqa: E402
from slidelogue.run_lock import (  # noqa: E402
    LOCK_NAME,  # noqa: F401 - kept importable from here
    QueueLock,  # noqa: F401
    busy_message,
    process_running,  # noqa: F401
    take_lock,
)
from slidelogue.run_log import RunLog  # noqa: E402
from slidelogue.settings import chosen_device, load_settings  # noqa: E402

# Renewed this often while a batch runs, for other computers sharing the folder,
# which can only judge the lock by its age.
LOCK_REFRESH_SECONDS = 60
# How long Ctrl+C waits for the video in progress to stop before letting go.
STOP_WAIT_SECONDS = 30


def saved_sign_in(log) -> SignIn:
    """The sign-in last chosen in the window, if it is still usable."""
    settings = load_settings()
    choice = settings.get("sign_in", "")
    if choice == "cookies.txt file":
        path = Path(settings.get("cookie_file", ""))
        problem = cookie_file_problem(path)
        if problem:
            log(f"Cookies file not used: {problem} Continuing without signing in.")
            return SignIn()
        return SignIn(cookie_file=path)
    if choice.lower() in COOKIE_BROWSERS:
        return SignIn(browser=choice.lower())
    return SignIn()


def _ignore_ctrl_c():
    """Ignore further Ctrl+C; returns the handler to put back, if it could."""
    try:
        return signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # not the main thread, as in some embedders
        return None


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("queue", type=Path, help="queue file, or a folder holding one queue*.txt")
    parser.add_argument("--save-dir", type=Path, help="default: the queue file's folder")
    parser.add_argument("--content", default=SCENARIOS[0].label,
                        help="a Content choice from the window; default: %(default)s")
    parser.add_argument("--model", help="Whisper model; default: the best one installed")
    parser.add_argument("--device", choices=("auto", "cpu"),
                        help="auto: the graphics card where that works; cpu: the processor; "
                             "default: as chosen in the window")
    parser.add_argument("--no-slides", action="store_true", help="skip slide images")
    parser.add_argument("--presenter", action=argparse.BooleanOptionalAction,
                        help="a teacher stands in front of the slides, to be taken out of them; "
                             "default: as chosen for the folder in the window, or as done before")
    parser.add_argument("--batch", type=positive_int, default=10, help="videos per reported batch")
    args = parser.parse_args(argv)

    use_own_programs()
    run_log = RunLog()

    def log(message: str) -> None:
        print(message, flush=True)
        run_log.write(message)

    models = installed_models()
    model = args.model or (models[0].name if models else None)
    if not model:
        log("No Whisper model is downloaded yet. Open the window and press Download… "
            "beside Whisper model.")
        return 2

    queue = args.queue
    if queue.is_dir():
        found = sorted(queue.glob("queue*.txt"))
        if len(found) != 1:
            log(f"Expected exactly one queue*.txt in {queue}, found {len(found)}.")
            return 2
        queue = found[0]
    items = parse_batch_input(queue.read_text(encoding="utf-8-sig"))
    # yt-dlp only matters when there is something to download, Deno from YouTube.
    missing = missing_dependencies(needs_downloader(items), has_youtube_links(items))
    if missing:
        log(f"Missing: {', '.join(missing)}. See Requirements in README.md.")
        return 2
    save_dir = args.save_dir or queue.parent
    save_dir.mkdir(parents=True, exist_ok=True)
    try:
        scenario = scenario_for_label(args.content)
    except ValueError:
        choices = ", ".join(s.label for s in SCENARIOS)
        log(f"Unknown --content {args.content!r}. Choose one of: {choices}")
        return 2
    presenter, why = presenter_for(save_dir, args.presenter)
    # Everything that can fail is settled before the lock is taken, so a bad
    # argument cannot leave a lock behind that turns the next run away.
    template = PipelineOptions(
        url="", filename="", save_directory=save_dir, model=model,
        language=scenario.language, initial_prompt=scenario.initial_prompt,
        device=args.device or chosen_device(load_settings()),
        sign_in=saved_sign_in(log), save_slides=not args.no_slides,
        slides_presenter=presenter,
    )

    lock = take_lock(save_dir)
    if lock is None:
        log(busy_message(save_dir))
        return 3

    runner = PipelineRunner()
    totals = {"done": 0, "skipped": 0, "failed": 0}
    failures: list[str] = []
    stopped = False
    batches = [items[i:i + args.batch] for i in range(0, len(items), args.batch)]
    worker: threading.Thread | None = None
    previous_handler = None

    def count(index: int, outcome) -> None:
        # Counted as each video ends, so a Ctrl+C mid-batch still reports the
        # videos that finished before it.
        status = outcome.status.value
        if status in ("done", "skipped", "failed"):
            totals[status] += 1
        if status == "failed":
            failures.append(f"{outcome.name}: {outcome.message}")

    try:
        if run_log.path:
            log(f"Log file: {run_log.path}")
        log(f"Queue: {queue} ({len(items)} videos)")
        log(f"Base folder: {save_dir}")
        log(f"Sign-in: {template.sign_in.description}")
        log(f"Content: {scenario.label}")
        log(describe_transcription(template))
        slides = "off"
        if template.save_slides:
            slides = f"on, presenter {'taken out' if presenter else 'not taken out'} ({why})"
        log(f"Slide images: {slides}")

        for number, batch in enumerate(batches, 1):
            first = sum(len(b) for b in batches[:number - 1])
            log(f"=== Batch {number}/{len(batches)}: videos {first + 1}-{first + len(batch)} ===")
            result: dict = {}

            def on_item(index: int, total: int, item) -> None:
                lock.refresh()
                log(f"--- {first + index}/{len(items)} {item.name or item.url}")

            def work() -> None:
                result["report"] = runner.run_batch(
                    batch, template,
                    on_log=log,
                    on_stage=lambda stage, percent: None,
                    on_item=on_item,
                    on_outcome=count,
                )

            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            # Joined in short steps so Ctrl+C reaches this thread and can stop
            # the downloader or Whisper instead of waiting for them. The lock's
            # time is renewed meanwhile, since one long video can take hours.
            renewed = time.monotonic()
            while worker.is_alive():
                worker.join(0.5)
                if time.monotonic() - renewed >= LOCK_REFRESH_SECONDS:
                    lock.refresh()
                    renewed = time.monotonic()
            report = result.get("report")
            if report is None:
                log("The batch stopped with an unexpected error; see the lines above.")
                stopped = True
                break
            log(f"Batch {number}: {report.summary()}")
            if report.cancelled:
                stopped = True
                break
    except KeyboardInterrupt:
        stopped = True
        # Ctrl+C is ignored from here until the summary below is out, so a
        # second one cannot cut short the kill (a Whisper left running would
        # keep writing after the lock is let go) or the summary. The user who
        # presses it again is asking to stop, which is under way.
        previous_handler = _ignore_ctrl_c()
        try:
            runner.cancel()
            log("Stopping: cancelling the video in progress…")
            # Give the video in progress a moment to stop (yt-dlp, Whisper,
            # ffmpeg) before the lock is released and another run may start.
            # Joined in short steps: on Windows a long join() ignores Ctrl+C.
            deadline = time.monotonic() + STOP_WAIT_SECONDS
            while worker is not None and worker.is_alive() and time.monotonic() < deadline:
                worker.join(0.5)
            if worker is not None and worker.is_alive():
                log("The video in progress is still stopping; its folder may be incomplete.")
        except KeyboardInterrupt:
            runner.cancel()  # only where Ctrl+C could not be ignored
    finally:
        lock.release()

    log(f"Total: {totals['done']} transcribed, {totals['skipped']} already done, "
        f"{totals['failed']} failed{' (stopped early)' if stopped else ''}.")
    for line in failures:
        log(f"  failed: {line}")
    if failures:
        log("Run it again to retry the failed videos; finished ones are skipped.")
    run_log.close()
    if previous_handler is not None:
        signal.signal(signal.SIGINT, previous_handler)
    return 1 if failures or stopped else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
