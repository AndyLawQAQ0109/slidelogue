"""Links from any site, and playlists taken apart into their videos."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slidelogue.course_site import natural_key
from slidelogue.pipeline import (
    BatchItem,
    ItemStatus,
    PipelineCancelled,
    PipelineError,
    PipelineOptions,
    PipelineRunner,
    SignIn,
    build_download_command,
    build_entries_command,
    build_title_command,
    describe_yt_dlp_failure,
    folder_video_id,
    parse_batch_input,
    playlist_items,
    source_id,
)

PLAYLIST = "https://www.youtube.com/playlist?list=PL1"


def entries(*titles: str | None) -> list[dict]:
    return [{"webpage_url": f"https://www.youtube.com/watch?v=v{number}", "title": title,
             "playlist_index": number} for number, title in enumerate(titles, start=1)]


class IdentityTests(TestCase):
    def test_how_a_link_was_shared_does_not_make_another_video(self) -> None:
        plain = source_id("https://www.bilibili.com/video/BV1x54y1e7zf")
        for url in (
            "https://www.bilibili.com/video/BV1x54y1e7zf/?spm_id_from=333.337&vd_source=ab",
            "https://m.bilibili.com/video/BV1x54y1e7zf?share_source=copy_web&utm_source=x",
            "http://bilibili.com/video/BV1x54y1e7zf",
        ):
            self.assertEqual(source_id(url), plain, url)

    def test_parts_and_pages_of_a_site_are_different_videos(self) -> None:
        ids = {source_id(url) for url in (
            "https://www.bilibili.com/video/BV1?p=1", "https://www.bilibili.com/video/BV1?p=2",
            "https://example.com/watch?id=1", "https://example.com/watch?id=2",
            "https://example.com/Watch?id=1")}
        self.assertEqual(len(ids), 5)

    def test_nothing_that_could_name_the_video_is_dropped(self) -> None:
        for first, second in (
            ("https://e.test/play?123", "https://e.test/play?456"),
            ("https://e.test/#/v/1", "https://e.test/#/v/2"),
            ("https://e.test/post#video=1", "https://e.test/post#video=2"),
        ):
            self.assertNotEqual(source_id(first), source_id(second))
        self.assertEqual(source_id("https://e.test/v/1#comments"), source_id("https://e.test/v/1"))

    def test_a_v_elsewhere_is_not_a_youtube_id(self) -> None:
        self.assertNotEqual(source_id("https://example.com/watch?v=abc"),
                            source_id("https://www.youtube.com/watch?v=abc"))

    def test_the_same_link_twice_is_queued_once(self) -> None:
        items = parse_batch_input("https://vimeo.com/1\nhttps://www.vimeo.com/1/ | Talk")
        self.assertEqual([(item.url, item.name) for item in items],
                         [("https://vimeo.com/1", "Talk")])


class PlaylistOrderTests(TestCase):
    def titles(self, *titles: str | None) -> list[str | None]:
        return [item.title for item in playlist_items(PLAYLIST, entries(*titles))]

    def test_titles_that_count_themselves_are_kept(self) -> None:
        names = [f"Lecture {number}: X" for number in range(1, 12)]
        self.assertEqual(self.titles(*names), names)

    def test_lesson_codes_count_too(self) -> None:
        names = ["058-1 Grammar", "058-2 Words", "059-1 Grammar"]
        self.assertEqual(self.titles(*names), names)

    def test_alphabetical_order_by_chance_is_not_counting(self) -> None:
        # The next title added may not fit, and would be sorted to the front.
        self.assertEqual(self.titles("Introduction"), ["01 Introduction"])
        self.assertEqual(self.titles("Algebra", "Limits"), ["01 Algebra", "02 Limits"])
        self.assertEqual(self.titles("Top 10 tips"), ["01 Top 10 tips"])
        self.assertEqual(self.titles("Lecture 1: Sets"), ["Lecture 1: Sets"])

    def test_any_character_may_be_in_a_title(self) -> None:
        self.assertEqual(self.titles("Area 10²", "①"), ["01 Area 10²", "02 ①"])
        self.assertLess(natural_key("a 2²"), natural_key("a 10²"))

    def test_other_titles_are_numbered_so_that_folders_keep_the_order(self) -> None:
        self.assertEqual(self.titles("Supply", "Demand"), ["01 Supply", "02 Demand"])

    def test_a_site_that_gives_no_titles_is_asked_later(self) -> None:
        self.assertEqual(self.titles(None, None), [None, None])


class CommandTests(TestCase):
    def test_only_one_video_is_ever_saved_into_a_folder(self) -> None:
        options = PipelineOptions(url="https://x.test/a", filename="x",
                                  save_directory=Path("out"))
        for command in (build_title_command(options.url), build_download_command(options)):
            self.assertEqual(command[command.index("--playlist-items") + 1], "1")

    def test_a_course_is_listed_from_the_link_of_its_first_part(self) -> None:
        # As on Bilibili. On YouTube, a video in a playlist is meant by itself.
        self.assertIn("--yes-playlist", build_entries_command(
            "https://www.bilibili.com/video/BV1", SignIn()))
        self.assertIn("--no-playlist", build_entries_command(PLAYLIST, SignIn()))

    def test_one_of_several_videos_on_a_page_is_fetched_by_its_place(self) -> None:
        options = PipelineOptions(url="https://x.test/post#video=2", filename="x",
                                  save_directory=Path("out"))
        for command in (build_title_command(options.url), build_download_command(options)):
            self.assertEqual(command[command.index("--playlist-items") + 1], "2")
            self.assertEqual(command[-1], "https://x.test/post")
            self.assertNotIn("--no-playlist", command)

    def test_listing_a_playlist_carries_the_sign_in(self) -> None:
        command = build_entries_command(PLAYLIST, SignIn(browser="firefox"))
        self.assertIn("--cookies-from-browser", command)
        self.assertIn("--flat-playlist", command)


class RefusalTests(TestCase):
    def test_a_site_that_refuses_is_named_as_the_reason(self) -> None:
        # As Bilibili does; yt-dlp's last line is then an empty "ERROR:".
        message = describe_yt_dlp_failure("yt-dlp exited with code 1.", [
            "ERROR: unable to download video data: HTTP Error 403: Forbidden", "ERROR:"],
            SignIn())
        self.assertTrue(message.startswith("unable to download video data"), message)
        self.assertIn("refused to hand the video over", message)


class RunTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.template = PipelineOptions(url="", filename="", save_directory=self.base)
        self.behind: dict[str, object] = {}
        self.asked: list[str] = []
        self.log: list[str] = []
        self.queue: list[BatchItem] = []

    def run_queue(self, text: str, skip_existing: bool = True):
        def yt_dlp(command, on_log):
            if "--flat-playlist" not in command:
                if "--print" in command:
                    on_log("YT_TITLE:Asked title")
                return
            url = command[-1]
            self.asked.append(url)
            found = self.behind.get(url, [])
            if isinstance(found, Exception):
                raise found
            for entry in found:
                if isinstance(entry, Exception):
                    raise entry
                on_log("YT_ENTRY:" + json.dumps(entry))

        def download(options, on_log, on_stage):
            return options.output_directory / "video.mp4"

        def transcribe(media, options, on_log, on_stage):
            path = options.output_directory / f"{options.filename}.txt"
            path.write_text("words", encoding="utf-8")
            return path, None

        with patch.object(PipelineRunner, "_run_command", side_effect=yt_dlp), \
                patch.object(PipelineRunner, "_download", side_effect=download), \
                patch.object(PipelineRunner, "_transcribe", side_effect=transcribe):
            return PipelineRunner().run_batch(
                parse_batch_input(text), self.template, on_log=self.log.append,
                on_stage=lambda *_: None, on_item=lambda *_: None,
                skip_existing=skip_existing,
                on_queue=lambda items: setattr(self, "queue", items))

    def folders(self) -> list[str]:
        return sorted(path.name for path in self.base.iterdir() if path.is_dir())

    def test_a_playlist_becomes_its_videos_in_order(self) -> None:
        self.behind[PLAYLIST] = entries("Supply", "Demand")
        report = self.run_queue(f"https://youtu.be/first | Intro\n{PLAYLIST}")
        self.assertEqual(report.done, 3)
        self.assertEqual(self.folders(), ["01 Supply", "02 Demand", "Intro"])
        self.assertEqual([item.label for item in self.queue],
                         ["https://youtu.be/first", "01 Supply", "02 Demand"])
        # The link written down is the video's, which is how it is known again.
        self.assertEqual(folder_video_id(self.base / "02 Demand", "02 Demand"), "v2")

    def test_a_second_run_only_does_what_is_new(self) -> None:
        self.behind[PLAYLIST] = entries("Supply", "Demand")
        self.run_queue(PLAYLIST)
        # One more was added, at the front, so every number has moved.
        self.behind[PLAYLIST] = [
            {"webpage_url": "https://www.youtube.com/watch?v=v0", "title": "Welcome",
             "playlist_index": 1}, *entries("Supply", "Demand")]
        report = self.run_queue(PLAYLIST)
        self.assertEqual((report.done, report.skipped), (1, 2))
        self.assertEqual(self.folders(), ["01 Supply", "01 Welcome", "02 Demand"])

    def test_a_video_also_on_its_own_line_is_done_once(self) -> None:
        self.behind[PLAYLIST] = entries("Supply", "Demand")
        report = self.run_queue(f"https://youtu.be/v2 | Second\n{PLAYLIST}")
        self.assertEqual(report.done, 2)
        self.assertEqual(self.folders(), ["01 Supply", "Second"])

    def test_a_name_given_after_the_playlist_counts_as_well(self) -> None:
        self.behind[PLAYLIST] = entries("Supply", "Demand")
        self.run_queue(f"{PLAYLIST}\nhttps://youtu.be/v2 | Second")
        self.assertEqual(self.folders(), ["01 Supply", "Second"])

    def test_several_videos_on_one_page_are_kept_apart(self) -> None:
        page = "https://news.test/post"
        self.behind[page] = [{"title": title, "playlist_index": number, "webpage_url": page}
                             for number, title in ((1, "Interview"), (2, "Analysis"))]
        self.assertEqual(self.run_queue(page).done, 2)
        self.assertEqual(self.folders(), ["01 Interview", "02 Analysis"])
        self.assertEqual(self.run_queue(page).skipped, 2)

    def test_private_videos_are_left_out_and_the_rest_keep_their_numbers(self) -> None:
        self.behind[PLAYLIST] = entries("Supply", "[Private video]", "Demand")
        report = self.run_queue(PLAYLIST)
        self.assertEqual((report.done, report.failed), (2, 0))
        self.assertEqual(self.folders(), ["01 Supply", "03 Demand"])
        self.assertTrue([line for line in self.log if "Left out 1" in line])

        self.behind[PLAYLIST] = entries("[Deleted video]")
        self.assertIn("private or deleted", self.run_queue(PLAYLIST).outcomes[0].message)

    def feed(self, *links: str) -> str:
        """A page on which the videos have these links."""
        page = "https://feed.test/course"
        self.behind[page] = [{"webpage_url": link, "title": f"Talk {number}",
                              "playlist_index": number}
                             for number, link in enumerate(links, start=1)]
        return page

    def test_a_playlist_cannot_point_at_files(self) -> None:
        private = self.base / "private.mp4"
        private.write_bytes(b"private")
        files = (private.as_uri(), private.as_uri().replace("file:", " FILE:"),
                 "file:///C:/x.mp4", "file://server/share/x.mp4")
        report = self.run_queue(self.feed(*files, "https://good.test/v/5"))
        self.assertEqual([item.url for item in self.queue], ["https://good.test/v/5"])
        self.assertEqual((report.done, report.failed), (1, 0))
        self.assertEqual(self.folders(), ["05 Talk 5"])
        self.assertTrue([line for line in self.log if "Left out 4" in line])

        report = self.run_queue(self.feed(*files))
        self.assertIn("link to a web page", report.outcomes[0].message)

    def test_a_line_break_in_a_link_does_not_get_into_the_shortcut(self) -> None:
        breaks = [f"https://bad.test/v{mark}IconFile=x" for mark in ("\n", "\r", "\x85", "\u2028")]
        # Feeds often put the link on a line of its own, which does no harm.
        self.run_queue(self.feed(*breaks, "\n  https://good.test/v/5\n"))
        self.assertEqual([item.url for item in self.queue], ["https://good.test/v/5"])

    def test_a_broken_link_does_not_cost_the_others(self) -> None:
        self.run_queue(self.feed("http://[", "https://good.test/v/2"))
        self.assertEqual([item.url for item in self.queue], ["https://good.test/v/2"])

    def test_a_video_only_yt_dlp_knows_how_to_open_is_opened_through_the_page(self) -> None:
        page = self.feed("kaltura:1234:0_abc", "https://good.test/v/2")
        self.assertEqual(self.run_queue(page).done, 2)
        self.assertEqual([item.url for item in self.queue],
                         [f"{page}#video=1", "https://good.test/v/2"])

    def test_a_file_the_user_adds_still_works_beside_a_playlist(self) -> None:
        lecture = self.base / "mine.mp4"
        lecture.write_bytes(b"video")
        self.behind[PLAYLIST] = entries("Supply")
        self.assertEqual(self.run_queue(f"{lecture}\n{PLAYLIST}").done, 2)
        self.assertEqual(self.folders(), ["01 Supply", "mine"])

    def test_one_video_that_cannot_be_listed_does_not_cost_the_others(self) -> None:
        self.behind[PLAYLIST] = [*entries("Supply", "Demand"), PipelineError("blocked")]
        self.assertEqual(self.run_queue(PLAYLIST).done, 2)
        self.assertTrue([line for line in self.log if "blocked" in line])

    def test_a_link_that_cannot_be_read_fails_alone_and_nothing_is_downloaded(self) -> None:
        self.behind[PLAYLIST] = PipelineError("yt-dlp exited with code 1.")
        report = self.run_queue(f"{PLAYLIST}\nhttps://youtu.be/ok | Fine")
        self.assertEqual([outcome.status for outcome in report.outcomes],
                         [ItemStatus.FAILED, ItemStatus.DONE])
        self.assertEqual(self.folders(), ["Fine"])

    def test_an_empty_or_private_playlist_says_so(self) -> None:
        report = self.run_queue(PLAYLIST)
        self.assertIn("is not private", report.outcomes[0].message)

    def test_one_name_cannot_stand_for_a_whole_playlist(self) -> None:
        self.behind[PLAYLIST] = entries("Supply", "Demand")
        report = self.run_queue(f"{PLAYLIST} | Econ")
        self.assertIn("cannot be given one name", report.outcomes[0].message)
        self.assertEqual(self.folders(), [])

    def test_a_single_video_elsewhere_keeps_its_link_and_gets_its_title(self) -> None:
        url = "https://vimeo.com/1"
        self.behind[url] = [{"title": "A talk", "playlist_index": None}]
        self.run_queue(url)
        self.assertEqual(self.folders(), ["A talk"])
        self.assertEqual(folder_video_id(self.base / "A talk", "A talk"), source_id(url))

        self.asked.clear()
        self.assertEqual(self.run_queue(url).skipped, 1)
        self.assertEqual(self.asked, [])  # a finished one needs no connection

    def test_a_youtube_video_is_not_asked_about(self) -> None:
        self.run_queue("https://www.youtube.com/watch?v=abc&list=PL1")
        self.assertEqual((self.asked, self.folders()), ([], ["Asked title"]))

    def test_cancelling_while_a_playlist_is_read_ends_the_run(self) -> None:
        self.behind[PLAYLIST] = PipelineCancelled("stopped")
        report = self.run_queue(f"{PLAYLIST}\nhttps://youtu.be/ok | Fine")
        self.assertTrue(report.cancelled)
        self.assertEqual(self.folders(), [])
