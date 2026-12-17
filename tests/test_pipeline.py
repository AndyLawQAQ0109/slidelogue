import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue import ui
from slidelogue.pipeline import (
    SCENARIOS,
    BatchItem,
    BatchReport,
    ItemOutcome,
    ItemStatus,
    PipelineCancelled,
    PipelineError,
    PipelineOptions,
    PipelineResult,
    PipelineRunner,
    build_download_command,
    build_title_command,
    build_whisper_command,
    folder_owners,
    folder_video_id,
    normalize_filename,
    parse_batch_input,
    sanitize_filename,
    scenario_for_label,
    unique_filename,
    validate_link,
    write_source_url,
    youtube_video_id,
)
from slidelogue.ui import SlidelogueApp


class ValidationTests(TestCase):
    def test_accepts_links_from_any_site(self) -> None:
        urls = (
            "https://www.youtube.com/watch?v=abc",
            "https://youtu.be/abc",
            "https://music.youtube.com/watch?v=abc",
            "https://www.youtube.com/playlist?list=PL1",
            "https://www.bilibili.com/video/BV1x54y1e7zf",
            "https://example.com/video",
        )
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(validate_link(url), url)

    def test_rejects_what_is_no_link(self) -> None:
        for text in ("ftp://example.com/a", "https://", "example.com/video"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_link(text)

    def test_normalizes_a_video_extension(self) -> None:
        self.assertEqual(normalize_filename("My lesson.mp4"), "My lesson")

    def test_rejects_invalid_and_reserved_filenames(self) -> None:
        for filename in ("", "bad/name", "CON", "lesson."):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                normalize_filename(filename)


class CommandTests(TestCase):
    def setUp(self) -> None:
        self.options = PipelineOptions(
            url="https://youtu.be/abc",
            filename="My lesson",
            save_directory=Path("C:/Videos"),
            model="small",
            language="English",
        )

    def test_output_directory_uses_filename_subfolder(self) -> None:
        self.assertEqual(self.options.output_directory, Path("C:/Videos/My lesson"))

    @skipUnless(os.name == "nt", "Windows paths")
    def test_download_command_uses_argument_list_and_output_template(self) -> None:
        command = build_download_command(self.options)
        self.assertEqual(command[0], "yt-dlp")
        self.assertIn("--no-playlist", command)
        self.assertIn("--no-simulate", command)
        self.assertIn("--progress", command)
        self.assertIn("C:\\Videos\\My lesson\\My lesson.%(ext)s", command)
        self.assertEqual(command[-1], self.options.url)

    @skipUnless(os.name == "nt", "Windows paths")
    def test_whisper_command_sets_requested_options(self) -> None:
        command = build_whisper_command(Path("C:/Videos/My lesson.mp4"), self.options)
        self.assertEqual(command[command.index("--transcribe") + 1],
                         "C:\\Videos\\My lesson.mp4")
        self.assertEqual(
            command[command.index("--output_dir") + 1],
            "C:\\Videos\\My lesson",
        )
        self.assertEqual(command[command.index("--model") + 1], "small")
        self.assertEqual(command[command.index("--language") + 1], "English")

    def test_whisper_command_omits_language_and_prompt_when_unset(self) -> None:
        options = PipelineOptions(
            url="https://youtu.be/abc",
            filename="My lesson",
            save_directory=Path("C:/Videos"),
        )
        command = build_whisper_command(Path("C:/Videos/My lesson.mp4"), options)
        self.assertNotIn("--language", command)
        self.assertNotIn("--initial_prompt", command)
        self.assertNotIn("--device", command)

    def test_the_processor_can_be_asked_for(self) -> None:
        command = build_whisper_command(
            Path("C:/Videos/a.mp4"), replace(self.options, device="cpu"))
        self.assertEqual(command[command.index("--device") + 1], "cpu")

    def test_the_prompt_is_passed_on(self) -> None:
        options = PipelineOptions(
            url="https://youtu.be/abc",
            filename="My lesson",
            save_directory=Path("C:/Videos"),
            language="Chinese",
            initial_prompt="Keep the English terms.",
        )
        command = build_whisper_command(Path("C:/Videos/My lesson.mp4"), options)
        self.assertEqual(command[command.index("--initial_prompt") + 1], "Keep the English terms.")


class SourceUrlTests(TestCase):
    def _options(self, directory: str, url: str = "https://youtu.be/abc") -> PipelineOptions:
        return PipelineOptions(
            url=url,
            filename="My lesson",
            save_directory=Path(directory),
        )

    def test_writes_a_shortcut_beside_the_video(self) -> None:
        with TemporaryDirectory() as directory:
            options = self._options(directory)
            options.output_directory.mkdir(parents=True)

            written = write_source_url(options)

            self.assertEqual(written.name, "My lesson.url")
            self.assertEqual(written.parent, options.output_directory)
            self.assertEqual(
                written.read_text(encoding="utf-8").splitlines(),
                ["[InternetShortcut]", "URL=https://youtu.be/abc"],
            )

    def test_rerunning_replaces_the_previous_link(self) -> None:
        with TemporaryDirectory() as directory:
            first = self._options(directory, "https://youtu.be/old")
            first.output_directory.mkdir(parents=True)
            write_source_url(first)

            written = write_source_url(self._options(directory, "https://youtu.be/new"))

            self.assertIn("URL=https://youtu.be/new", written.read_text(encoding="utf-8"))
            self.assertNotIn("old", written.read_text(encoding="utf-8"))

    def test_query_string_is_preserved_verbatim(self) -> None:
        url = "https://www.youtube.com/watch?v=abc&t=90s&list=PL1"
        with TemporaryDirectory() as directory:
            options = self._options(directory, url)
            options.output_directory.mkdir(parents=True)
            self.assertIn(f"URL={url}", write_source_url(options).read_text(encoding="utf-8"))


class BatchInputTests(TestCase):
    def test_reads_one_link_per_line(self) -> None:
        items = parse_batch_input(
            "https://youtu.be/a\nhttps://www.youtube.com/watch?v=b\n"
        )
        self.assertEqual([item.url for item in items],
                         ["https://youtu.be/a", "https://www.youtube.com/watch?v=b"])
        self.assertEqual([item.name for item in items], [None, None])

    def test_inline_name_after_a_pipe(self) -> None:
        items = parse_batch_input("https://youtu.be/a | My lesson")
        self.assertEqual(items[0].name, "My lesson")

    def test_skips_blank_lines_and_comments(self) -> None:
        text = "# a pasted list\n\nhttps://youtu.be/a\n\n  # note\nhttps://youtu.be/b\n"
        self.assertEqual(len(parse_batch_input(text)), 2)

    def test_drops_repeated_links(self) -> None:
        items = parse_batch_input("https://youtu.be/a\nhttps://youtu.be/a\n")
        self.assertEqual(len(items), 1)

    def test_reports_the_offending_line_number(self) -> None:
        text = "https://youtu.be/a\nhttps://youtu.be/b\nexample.com/c\n"
        with self.assertRaises(ValueError) as caught:
            parse_batch_input(text)
        self.assertIn("Line 3", str(caught.exception))

    def test_rejects_a_bad_inline_name(self) -> None:
        with self.assertRaises(ValueError) as caught:
            parse_batch_input("https://youtu.be/a | bad/name")
        self.assertIn("Line 1", str(caught.exception))

    def test_empty_input_is_rejected(self) -> None:
        for text in ("", "   \n\n", "# only a comment\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_batch_input(text)


class VideoIdTests(TestCase):
    def test_reads_the_id_from_every_link_shape(self) -> None:
        cases = {
            "https://youtu.be/X1": "X1",
            "https://www.youtube.com/watch?v=X1": "X1",
            "https://www.youtube.com/watch?v=X1&t=90s&list=PL1": "X1",
            "https://www.youtube.com/shorts/S1": "S1",
            "https://www.youtube.com/live/L1": "L1",
            "https://www.youtube.com/embed/E1": "E1",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(youtube_video_id(url), expected)

    def test_returns_none_when_no_single_video_is_named(self) -> None:
        for url in ("https://www.youtube.com/playlist?list=PL1",
                    "https://www.youtube.com/@channel",
                    "https://www.youtube.com/"):
            with self.subTest(url=url):
                self.assertIsNone(youtube_video_id(url))

    def test_a_channel_is_refused_with_what_to_add_instead(self) -> None:
        for url in ("https://www.youtube.com/@channel", "https://www.youtube.com/"):
            with self.subTest(url=url), self.assertRaises(ValueError) as caught:
                validate_link(url)
            self.assertIn("Playlists tab", str(caught.exception))

    def test_a_video_inside_a_playlist_is_still_accepted(self) -> None:
        url = "https://www.youtube.com/watch?v=X1&list=PL1"
        self.assertEqual(validate_link(url), url)

    def test_the_same_video_spelled_two_ways_is_one_item(self) -> None:
        items = parse_batch_input(
            "https://youtu.be/X1\nhttps://www.youtube.com/watch?v=X1&t=5s\n"
        )
        self.assertEqual(len(items), 1)

    def test_a_later_named_line_names_the_earlier_bare_one(self) -> None:
        items = parse_batch_input("https://youtu.be/X1\nhttps://youtu.be/X1 | Lesson 1\n")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].name, "Lesson 1")


class UniqueFilenameTests(TestCase):
    def test_leaves_a_free_name_alone(self) -> None:
        self.assertEqual(unique_filename("Title", set()), "Title")

    def test_numbers_each_repeat(self) -> None:
        taken: set[str] = set()
        got = []
        for _ in range(3):
            name = unique_filename("Title", taken)
            taken.add(name)
            got.append(name)
        self.assertEqual(got, ["Title", "Title (2)", "Title (3)"])

    def test_a_suffixed_name_still_fits_the_length_limit(self) -> None:
        long_name = "x" * 90
        self.assertLessEqual(len(unique_filename(long_name, {long_name})), 90)

    def test_comparison_folds_case_because_windows_does(self) -> None:
        self.assertEqual(unique_filename("Daily News", {"DAILY NEWS"}), "Daily News (2)")

    def test_keeps_the_spelling_it_was_given(self) -> None:
        self.assertEqual(unique_filename("DAILY NEWS", {"Daily News"}), "DAILY NEWS (2)")


class FolderOwnerTests(TestCase):
    def test_reads_the_video_id_back_from_the_shortcut(self) -> None:
        with TemporaryDirectory() as directory:
            options = PipelineOptions(
                url="https://www.youtube.com/watch?v=X1&t=5s",
                filename="Ep",
                save_directory=Path(directory),
            )
            options.output_directory.mkdir(parents=True)
            write_source_url(options)

            self.assertEqual(folder_video_id(options.output_directory, "Ep"), "X1")

    def test_a_folder_without_a_shortcut_has_no_owner(self) -> None:
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "Ep"
            folder.mkdir()
            self.assertIsNone(folder_video_id(folder, "Ep"))

    def test_a_missing_folder_has_no_owner(self) -> None:
        self.assertIsNone(folder_video_id(Path("C:/no/such/folder"), "Ep"))

    def test_a_shortcut_windows_wrote_does_not_raise(self) -> None:
        # Explorer writes these in UTF-16 or ANSI; decoding must never kill a run.
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "Ep"
            folder.mkdir()
            for encoding in ("utf-16", "cp1252"):
                with self.subTest(encoding=encoding):
                    (folder / "Ep.url").write_bytes(
                        "[InternetShortcut]\r\nURL=https://youtu.be/X1\r\n".encode(encoding)
                    )
                    folder_video_id(folder, "Ep")  # must not raise

    def test_owners_maps_each_saved_video_to_its_folder(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            for name, url in (("Ep one", "https://youtu.be/A"),
                              ("Ep two", "https://www.youtube.com/watch?v=B")):
                options = PipelineOptions(url=url, filename=name, save_directory=base)
                options.output_directory.mkdir(parents=True)
                write_source_url(options)
            (base / "hand made").mkdir()

            self.assertEqual(folder_owners(base), {"A": "Ep one", "B": "Ep two"})

    def test_owners_of_a_missing_folder_is_empty(self) -> None:
        self.assertEqual(folder_owners(Path("C:/no/such/base")), {})


class SanitizeFilenameTests(TestCase):
    def test_replaces_characters_windows_forbids(self) -> None:
        self.assertEqual(
            sanitize_filename('9/17 News: "wrap up" | part 1?'),
            "9 17 News wrap up part 1",
        )

    def test_keeps_non_ascii_titles(self) -> None:
        self.assertEqual(sanitize_filename("Économie 经济学 第3讲"),
                         "Économie 经济学 第3讲")

    def test_truncates_a_very_long_title(self) -> None:
        self.assertLessEqual(len(sanitize_filename("x" * 400)), 90)

    def test_strips_trailing_dots_and_spaces(self) -> None:
        self.assertEqual(sanitize_filename("Episode 12...  "), "Episode 12")

    def test_falls_back_when_nothing_usable_survives(self) -> None:
        self.assertEqual(sanitize_filename("///???"), "video")
        self.assertEqual(sanitize_filename("  ", fallback="clip"), "clip")

    def test_escapes_a_windows_reserved_name(self) -> None:
        self.assertEqual(sanitize_filename("CON"), "_CON")

    def test_title_command_asks_only_for_metadata(self) -> None:
        command = build_title_command("https://youtu.be/a")
        self.assertEqual(command[0], "yt-dlp")
        self.assertIn("--skip-download", command)
        self.assertIn("--no-playlist", command)
        self.assertEqual(command[command.index("--print") + 1], "YT_TITLE:%(title)s")
        self.assertEqual(command[-1], "https://youtu.be/a")


class BatchReportTests(TestCase):
    def _make(self, status: ItemStatus, name: str = "x") -> ItemOutcome:
        return ItemOutcome(BatchItem(url="https://youtu.be/a"), name, status)

    def test_counts_each_status(self) -> None:
        report = BatchReport([
            self._make(ItemStatus.DONE),
            self._make(ItemStatus.DONE),
            self._make(ItemStatus.SKIPPED),
            self._make(ItemStatus.FAILED),
        ])
        self.assertEqual((report.done, report.skipped, report.failed), (2, 1, 1))
        self.assertEqual(report.summary(), "2 transcribed, 1 skipped, 1 failed")

    def test_summary_hides_empty_categories(self) -> None:
        self.assertEqual(BatchReport([self._make(ItemStatus.DONE)]).summary(),
                         "1 transcribed")

    def test_summary_notes_cancellation(self) -> None:
        report = BatchReport([self._make(ItemStatus.DONE)], cancelled=True)
        self.assertIn("cancelled", report.summary())


class BatchRunnerTests(TestCase):
    """Exercises the queue itself; downloading and transcribing are stubbed out."""

    def setUp(self) -> None:
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.template = PipelineOptions(
            url="", filename="", save_directory=Path(self.directory.name)
        )
        self.runner = PipelineRunner()
        self.started: list[str] = []
        self.seen: list[tuple[int, int]] = []

    def _run(self, items, fail_on=(), skip_existing=True) -> BatchReport:
        def fake_run_one(options, on_log, on_stage):
            self.started.append(options.filename)
            if options.filename in fail_on:
                raise PipelineError(f"boom: {options.filename}")
            transcript = options.output_directory / f"{options.filename}.txt"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text("text", encoding="utf-8")
            source = write_source_url(options)
            return PipelineResult(transcript, transcript, source)

        with patch.object(PipelineRunner, "_run_one", side_effect=fake_run_one):
            return self.runner.run_batch(
                items,
                self.template,
                on_log=lambda line: None,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: self.seen.append((index, total)),
                skip_existing=skip_existing,
            )

    def _items(self, *names: str) -> list[BatchItem]:
        return [BatchItem(url=f"https://youtu.be/{n}", name=n) for n in names]

    def test_runs_every_item_and_reports_progress(self) -> None:
        report = self._run(self._items("a", "b", "c"))
        self.assertEqual(self.started, ["a", "b", "c"])
        self.assertEqual(self.seen, [(1, 3), (2, 3), (3, 3)])
        self.assertEqual((report.done, report.failed), (3, 0))

    def test_a_failure_does_not_stop_the_queue(self) -> None:
        report = self._run(self._items("a", "b", "c"), fail_on=("b",))
        self.assertEqual(self.started, ["a", "b", "c"])
        self.assertEqual((report.done, report.failed), (2, 1))
        failed = next(o for o in report.outcomes if o.status is ItemStatus.FAILED)
        self.assertEqual(failed.name, "b")
        self.assertIn("boom: b", failed.message)

    def test_skips_items_that_already_have_a_transcript(self) -> None:
        done = Path(self.directory.name) / "a"
        done.mkdir(parents=True)
        (done / "a.txt").write_text("already", encoding="utf-8")

        report = self._run(self._items("a", "b"))

        self.assertEqual(self.started, ["b"])  # "a" never started
        self.assertEqual((report.done, report.skipped), (1, 1))

    def test_skipping_can_be_turned_off(self) -> None:
        done = Path(self.directory.name) / "a"
        done.mkdir(parents=True)
        (done / "a.txt").write_text("already", encoding="utf-8")

        report = self._run(self._items("a", "b"), skip_existing=False)

        self.assertEqual(self.started, ["a", "b"])
        self.assertEqual(report.skipped, 0)

    def test_cancelling_abandons_the_rest_of_the_queue(self) -> None:
        def cancel_after_first(options, on_log, on_stage):
            self.started.append(options.filename)
            self.runner.cancel()
            raise PipelineCancelled("cancelled")

        with patch.object(PipelineRunner, "_run_one", side_effect=cancel_after_first):
            report = self.runner.run_batch(
                self._items("a", "b", "c"),
                self.template,
                on_log=lambda line: None,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

        self.assertEqual(self.started, ["a"])
        self.assertTrue(report.cancelled)
        self.assertIn("cancelled", report.summary())

    def test_two_videos_with_the_same_title_get_separate_folders(self) -> None:
        items = [BatchItem(url="https://youtu.be/a"), BatchItem(url="https://youtu.be/b")]
        with patch.object(PipelineRunner, "_resolve_name", return_value="Same Title"):
            report = self._run(items)

        # Without this the second is mistaken for the first and silently skipped.
        self.assertEqual(self.started, ["Same Title", "Same Title (2)"])
        self.assertEqual(report.done, 2)
        self.assertEqual([o.name for o in report.outcomes],
                         ["Same Title", "Same Title (2)"])

    def test_the_same_video_returning_reuses_its_folder(self) -> None:
        item = [BatchItem(url="https://youtu.be/a")]
        with patch.object(PipelineRunner, "_resolve_name", return_value="Same Title"):
            self._run(item)
            self.started.clear()
            report = self._run(item)          # a second run of the same queue

        # Its own folder is a resume, not a clash, so no "Same Title (2)" appears.
        self.assertEqual(self.started, [])
        self.assertEqual((report.done, report.skipped), (0, 1))
        self.assertEqual(sorted(p.name for p in Path(self.directory.name).iterdir()),
                         ["Same Title"])

    def test_a_folder_owned_by_another_video_is_not_reused(self) -> None:
        with patch.object(PipelineRunner, "_resolve_name", return_value="Same Title"):
            self._run([BatchItem(url="https://youtu.be/a")])
            self.started.clear()
            # Tomorrow's episode, same title, different video.
            report = self._run([BatchItem(url="https://youtu.be/b")])

        self.assertEqual(self.started, ["Same Title (2)"])
        self.assertEqual((report.done, report.skipped), (1, 0))
        self.assertEqual(sorted(p.name for p in Path(self.directory.name).iterdir()),
                         ["Same Title", "Same Title (2)"])

    def test_an_unmarked_folder_is_left_alone(self) -> None:
        stranger = Path(self.directory.name) / "Same Title"
        stranger.mkdir(parents=True)
        (stranger / "Same Title.txt").write_text("hand made", encoding="utf-8")

        with patch.object(PipelineRunner, "_resolve_name", return_value="Same Title"):
            self._run([BatchItem(url="https://youtu.be/a")], skip_existing=False)

        # Nothing vouches for that folder, so replacing is not allowed to reach it.
        self.assertEqual(self.started, ["Same Title (2)"])
        self.assertEqual((stranger / "Same Title.txt").read_text(encoding="utf-8"),
                         "hand made")

    def test_an_inline_name_never_replaces_another_videos_folder(self) -> None:
        with patch.object(PipelineRunner, "_resolve_name", return_value="unused"):
            self._run([BatchItem(url="https://youtu.be/a", name="Mine")])
            self.started.clear()
            # Even with replacing switched on, "Mine" holds a different video.
            report = self._run([BatchItem(url="https://youtu.be/b", name="Mine")],
                               skip_existing=False)

        self.assertEqual(self.started, [])
        self.assertEqual(report.failed, 1)
        self.assertEqual(sorted(p.name for p in Path(self.directory.name).iterdir()),
                         ["Mine"])
        self.assertEqual(folder_video_id(Path(self.directory.name) / "Mine", "Mine"), "a")

    def test_names_differing_only_in_case_do_not_share_a_folder(self) -> None:
        names = iter(["Daily News", "DAILY NEWS"])
        items = [BatchItem(url="https://youtu.be/a"), BatchItem(url="https://youtu.be/b")]
        with patch.object(PipelineRunner, "_resolve_name", side_effect=lambda *a: next(names)):
            self._run(items)

        # Windows would treat these as one directory.
        self.assertEqual(self.started, ["Daily News", "DAILY NEWS (2)"])

    def test_a_cancel_before_the_run_starts_is_honoured(self) -> None:
        # The runner is built on the main thread, so Cancel can land first.
        self.runner.cancel()
        report = self._run(self._items("a", "b"))
        self.assertEqual(self.started, [])
        self.assertTrue(report.cancelled)

    def test_an_inline_name_pointing_at_another_video_fails_loudly(self) -> None:
        with patch.object(PipelineRunner, "_resolve_name", return_value="unused"):
            self._run([BatchItem(url="https://youtu.be/old", name="Lesson 1")])
            self.started.clear()
            # It must not count as already transcribed, nor overwrite "old".
            report = self._run([BatchItem(url="https://youtu.be/new", name="Lesson 1")])

        self.assertEqual(self.started, [])
        self.assertEqual((report.done, report.skipped, report.failed), (0, 0, 1))
        self.assertIn("old", report.outcomes[0].message)

    def test_the_same_video_under_a_new_title_reuses_its_folder(self) -> None:
        item = [BatchItem(url="https://youtu.be/a")]
        with patch.object(PipelineRunner, "_resolve_name", return_value="Old Title"):
            self._run(item)
        # The uploader renamed it; the folder is found by id, not by title.
        with patch.object(PipelineRunner, "_resolve_name", return_value="New Title") as look:
            report = self._run(item, skip_existing=False)

        self.assertEqual(self.started, ["Old Title", "Old Title"])
        self.assertEqual(report.done, 1)     # the second run alone
        look.assert_not_called()
        self.assertEqual([p.name for p in Path(self.directory.name).iterdir()], ["Old Title"])

    def test_resuming_asks_youtube_nothing(self) -> None:
        item = [BatchItem(url="https://youtu.be/a")]
        with patch.object(PipelineRunner, "_resolve_name", return_value="Ep"):
            self._run(item)
        self.started.clear()

        # A finished link must not cost a metadata call, nor fail if one would.
        with patch.object(PipelineRunner, "_resolve_name",
                          side_effect=PipelineError("rate limited")) as look:
            report = self._run(item)

        look.assert_not_called()
        self.assertEqual(self.started, [])
        self.assertEqual((report.skipped, report.failed), (1, 0))

    def test_cancelling_records_the_item_in_flight(self) -> None:
        def cancel_during(options, on_log, on_stage):
            self.started.append(options.filename)
            self.runner.cancel()
            raise PipelineCancelled("cancelled")

        with patch.object(PipelineRunner, "_run_one", side_effect=cancel_during):
            report = self.runner.run_batch(
                self._items("a", "b", "c"),
                self.template,
                on_log=lambda line: None,
                on_stage=lambda stage, percent: None,
                on_item=lambda index, total, item: None,
            )

        # Every attempted item has a verdict, so the numbers add up.
        self.assertEqual(len(report.outcomes), 1)
        self.assertEqual(report.outcomes[0].status, ItemStatus.CANCELLED)
        self.assertEqual(report.outcomes[0].name, "a")
        self.assertIn("1 cancelled", report.summary())

    def test_unnamed_items_are_named_from_the_video_title(self) -> None:
        items = [BatchItem(url="https://youtu.be/a")]
        with patch.object(PipelineRunner, "_resolve_name", return_value="A Real Title"):
            report = self._run(items)
        self.assertEqual(self.started, ["A Real Title"])
        self.assertEqual(report.outcomes[0].name, "A Real Title")


class DefaultSaveDirectoryTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        home = patch.dict("os.environ", {"APPDATA": str(self.base / "settings")})
        home.start()
        self.addCleanup(home.stop)

    def test_starts_in_a_folder_that_exists(self) -> None:
        chosen, picked = SlidelogueApp._default_output_directory()
        self.assertTrue(chosen.is_dir())
        self.assertFalse(picked)

    def test_returns_to_the_folder_used_last(self) -> None:
        for picked in (True, False):
            SlidelogueApp._remember_save_to(self.base, picked)
            self.assertEqual(SlidelogueApp._default_output_directory(), (self.base, picked))

    def test_ignores_the_last_folder_when_it_is_gone(self) -> None:
        SlidelogueApp._remember_save_to(self.base / "unplugged", True)
        chosen, _ = SlidelogueApp._default_output_directory()
        self.assertNotEqual(chosen, self.base / "unplugged")
        self.assertTrue(chosen.is_dir())


class ScenarioTests(TestCase):
    def test_labels_are_unique_and_resolvable(self) -> None:
        labels = [scenario.label for scenario in SCENARIOS]
        self.assertEqual(len(labels), len(set(labels)))
        for label in labels:
            with self.subTest(label=label):
                self.assertEqual(scenario_for_label(label).label, label)

    def test_chinese_scenario_carries_a_prompt(self) -> None:
        chinese = scenario_for_label("Chinese (中文)")
        self.assertEqual(chinese.language, "zh")
        self.assertIsNotNone(chinese.initial_prompt)

    def test_nothing_is_assumed_about_the_language_at_first(self) -> None:
        self.assertIsNone(SCENARIOS[0].language)

    def test_auto_detect_scenario_sets_no_language(self) -> None:
        auto = [s for s in SCENARIOS if s.language is None]
        self.assertEqual(len(auto), 1)
        self.assertIsNone(auto[0].initial_prompt)

    def test_unknown_label_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            scenario_for_label("Klingon")
