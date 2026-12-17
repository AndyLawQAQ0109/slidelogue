"""What someone meets who opens the app for the first time, or with settings already saved."""

import os
import tkinter as tk
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from test_prompts import _tk_available
from slidelogue import ui
from slidelogue.course_site import find_lectures, render_site, site_path
from slidelogue.notes import notes_edited, notes_path, write_notes
from slidelogue.pipeline import (
    BatchItem,
    PipelineCancelled,
    PipelineOptions,
    PipelineRunner,
    file_url,
    video_link,
)
from slidelogue.settings import SlidesFolders, save_settings

_SRT = "1\n00:01:15,000 --> 00:01:20,000\nHello.\n"


@skipUnless(_tk_available(), "needs a display for Tk")
class WindowTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        home = patch.dict("os.environ", {
            "APPDATA": str(self.base / "settings"), "SLIDELOGUE_DATA": str(self.base / "data")})
        home.start()
        self.addCleanup(home.stop)
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)

    def cancel_timers(self) -> None:
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", timer)

    def window(self) -> ui.SlidelogueApp:
        return ui.SlidelogueApp(self.root)

    def course(self, name: str) -> Path:
        folder = self.base / name
        folder.mkdir()
        (folder / "Lecture 1.mp4").write_bytes(b"media")
        return folder

    def add(self, app: ui.SlidelogueApp, folder: Path) -> None:
        with patch.object(ui.filedialog, "askdirectory", return_value=str(folder)):
            app._add_folder()

    def test_slides_are_on_for_a_new_user(self) -> None:
        self.assertTrue(self.window().save_slides_var.get())

    def test_a_slides_folder_in_the_settings_leaves_them_off_elsewhere(self) -> None:
        save_settings({"save_slides_folder": str(self.base / "deck")})
        app = self.window()
        app.directory_var.set(str(self.base / "channel"))
        self.assertFalse(app.save_slides_var.get())
        app.directory_var.set(str(self.base / "deck"))
        self.assertTrue(app.save_slides_var.get())

    def test_a_folder_switched_off_stays_off(self) -> None:
        app = self.window()
        app.directory_var.set(str(self.base / "channel"))
        app.save_slides_check.invoke()
        app.directory_var.set(str(self.base / "course"))
        self.assertTrue(app.save_slides_var.get())
        app.directory_var.set(str(self.base / "channel"))
        self.assertFalse(app.save_slides_var.get())

    def test_old_videos_get_slides_only_where_they_were_asked_for(self) -> None:
        app = self.window()
        old = self.base / "channel"
        (old / "Talk").mkdir(parents=True)
        (old / "Talk" / "Talk.txt").write_text("words", encoding="utf-8")
        template = PipelineOptions(url="", filename="", save_directory=old, save_slides=True)
        self.assertFalse(app._slides_for_finished(template))
        SlidesFolders().choose(old, True)
        self.assertTrue(app._slides_for_finished(template))

    def test_a_new_course_cut_short_still_gets_its_missing_slides(self) -> None:
        app = self.window()
        new = self.base / "course"
        template = PipelineOptions(url="", filename="", save_directory=new, save_slides=True)
        self.assertTrue(app._slides_for_finished(template))
        (new / "Talk").mkdir(parents=True)
        (new / "Talk" / "Talk.txt").write_text("words", encoding="utf-8")
        self.assertTrue(app._slides_for_finished(template))

    def test_notes_go_where_the_course_is(self) -> None:
        app = self.window()
        first, second = self.course("Econ"), self.course("Law")
        self.add(app, first)
        self.assertEqual(app.directory_var.get(), str(first))
        self.add(app, second)  # joins a queue that has its place
        self.assertEqual(app.directory_var.get(), str(first))

        app.links_text.delete("1.0", "end")
        self.add(app, second)
        self.assertEqual(app.directory_var.get(), str(second))

    def test_a_folder_the_user_picked_is_left_alone(self) -> None:
        app = self.window()
        app.directory_var.set(str(self.base / "mine"))
        self.add(app, self.course("Econ"))
        self.assertEqual(app.directory_var.get(), str(self.base / "mine"))

    def test_a_folder_picked_last_time_is_left_alone_too(self) -> None:
        # Or the course would be transcribed again, into a second place.
        mine = self.base / "mine"
        mine.mkdir()
        ui.SlidelogueApp._remember_save_to(mine, picked=True)
        app = self.window()
        self.add(app, self.course("Econ"))
        self.assertEqual(app.directory_var.get(), str(mine))

    def test_cookies_for_another_site_are_accepted_for_its_links(self) -> None:
        cookies = self.base / "bilibili_cookies.txt"
        cookies.write_text("# Netscape HTTP Cookie File\n"
                           ".bilibili.com\tTRUE\t/\tTRUE\t0\tSESSDATA\tx\n", encoding="utf-8")
        app = self.window()
        app.sign_in_var.set(ui.SIGN_IN_FILE)
        app.cookie_file_var.set(str(cookies))
        with patch.object(app, "_selected_model_name", return_value="turbo"):
            app.links_text.insert("1.0", "https://www.bilibili.com/video/BV1")
            self.assertEqual(app._validated_batch()[1].sign_in.cookie_file, cookies)
            app.links_text.insert("end", "\nhttps://youtu.be/abc")
            with self.assertRaisesRegex(ValueError, "no signed-in YouTube session"):
                app._validated_batch()

    def test_the_course_page_opens_from_the_window(self) -> None:
        app = self.window()
        app.directory_var.set(str(self.base))
        with patch.object(ui, "messagebox") as box, patch.object(app, "_open_file") as opened:
            app.notes_button.invoke()
            box.showinfo.assert_called_once()
            opened.assert_not_called()
            site_path(self.base).write_text("page", encoding="utf-8")
            app.notes_button.invoke()
        opened.assert_called_once_with(site_path(self.base))

    @skipUnless(os.name == "nt", "the work area comes from Windows")
    def test_the_window_fits_above_the_taskbar(self) -> None:
        import ctypes
        from ctypes import wintypes

        area = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(ui._SPI_GETWORKAREA, 0, ctypes.byref(area), 0)
        self.window()
        self.root.update()
        self.assertLessEqual(self.root.winfo_rooty() + self.root.winfo_height(), area.bottom)
        self.assertGreaterEqual(self.root.winfo_rooty(), area.top)

    @skipUnless(os.name == "nt", "the work area comes from Windows")
    def test_a_small_screen_gets_a_smaller_window(self) -> None:
        app = self.window()

        def small(_action, _size, area, _flags):
            area._obj.left, area._obj.top, area._obj.right, area._obj.bottom = 0, 0, 1366, 728
            return 1

        with patch("ctypes.windll.user32.SystemParametersInfoW", side_effect=small):
            app._fit_to_screen()
        self.root.update()
        self.assertEqual(self.root.winfo_height(), 688)

    def test_playlists_show_as_their_videos(self) -> None:
        app = self.window()
        app._fill_queue([BatchItem("https://www.youtube.com/playlist?list=PL1")])
        app._events.put(("queue", [BatchItem("https://youtu.be/a", title="01 Supply"),
                                   BatchItem("https://youtu.be/b", title="02 Demand")]))
        app._process_events()
        rows = [app.queue_tree.item(row, "values")[1] for row in app.queue_tree.get_children()]
        self.assertEqual(rows, ["01 Supply", "02 Demand"])


class SoundOnlyTests(TestCase):
    def test_a_recording_without_picture_is_not_a_failure(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            podcast = base / "talk.mp3"
            podcast.write_bytes(b"sound")

            def transcribe(media, options, on_log, on_stage):
                path = options.output_directory / "talk.txt"
                path.write_text("words", encoding="utf-8")
                return path, None

            log: list[str] = []
            for _ in range(2):  # done, then skipped
                with patch.object(PipelineRunner, "_transcribe", side_effect=transcribe), \
                        patch.object(PipelineRunner, "_save_slides") as slides:
                    PipelineRunner().run_batch(
                        [BatchItem(file_url(podcast))],
                        PipelineOptions(url="", filename="", save_directory=base / "out",
                                        save_slides=True),
                        on_log=log.append, on_stage=lambda *_: None, on_item=lambda *_: None)
                slides.assert_not_called()
            self.assertFalse([line for line in log if "lide" in line])


class UnfinishedSlidesTests(TestCase):
    def test_images_cut_short_are_made_next_time_even_among_old_videos(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            lecture = base / "Lecture 1.mp4"
            lecture.write_bytes(b"video")
            template = PipelineOptions(url="", filename="", save_directory=base / "out",
                                       save_slides=True, fill_in_slides=False)
            (base / "out" / "Old talk").mkdir(parents=True)
            (base / "out" / "Old talk" / "Old talk.txt").write_text("words", encoding="utf-8")
            (base / "out" / "Old talk" / "Old talk.mp4").write_bytes(b"video")
            asked: list[str] = []

            def transcribe(media, options, on_log, on_stage):
                path = options.output_directory / "Lecture 1.txt"
                path.write_text("words", encoding="utf-8")
                return path, None

            def run(finish: bool) -> None:
                def slides(video, on_log, on_stage, frames, presenter):
                    asked.append(frames.parent.name)
                    if not finish:
                        raise PipelineCancelled("stopped")
                    frames.mkdir()
                    (frames / "frames.json").write_text("{}", encoding="utf-8")

                with patch.object(PipelineRunner, "_transcribe", side_effect=transcribe), \
                        patch.object(PipelineRunner, "_save_slides", side_effect=slides):
                    PipelineRunner().run_batch(
                        [BatchItem(file_url(lecture)), BatchItem("https://youtu.be/x", "Old talk")],
                        template, on_log=lambda _: None, on_stage=lambda *_: None,
                        on_item=lambda *_: None)

            run(finish=False)
            run(finish=True)
            run(finish=True)
            self.assertEqual(asked, ["Lecture 1", "Lecture 1"])
            self.assertEqual([path.name for path in (base / "out" / "Lecture 1").iterdir()
                              if path.name.startswith(".")], [])


class CoursePageTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.folder = self.base / "Leçon 1 & 2"
        self.folder.mkdir()
        (self.folder / "Leçon 1 & 2.srt").write_text(_SRT, encoding="utf-8")

    def source(self, link: str) -> None:
        (self.folder / "Leçon 1 & 2.url").write_text(
            f"[InternetShortcut]\nURL={link}\n", encoding="utf-8")

    def page(self) -> str:
        return render_site("Course", find_lectures(self.base, video_link))

    def test_a_time_opens_the_saved_video_there(self) -> None:
        (self.folder / "Leçon 1 & 2.mp4").write_bytes(b"video")
        self.source("https://youtu.be/abc")
        self.assertIn('href="Le%C3%A7on%201%20%26%202/Le%C3%A7on%201%20%26%202.mp4#t=75"',
                      self.page())

    def test_without_one_it_opens_the_original(self) -> None:
        self.source("https://youtu.be/abc")
        self.assertIn('href="https://www.youtube.com/watch?v=abc&amp;t=75"', self.page())
        elsewhere = self.base / "recordings"
        elsewhere.mkdir()
        for original, link in ((elsewhere / "first.mp4", file_url(elsewhere / "first.mp4")),
                               (self.base / "my first.mp4", "my%20first.mp4")):
            original.write_bytes(b"video")
            self.source(file_url(original))
            self.assertIn(f'href="{link}#t=75"', self.page())

    def test_sound_saved_from_a_link_opens_too(self) -> None:
        (self.folder / "Leçon 1 & 2.mp3").write_bytes(b"sound")
        self.source("https://podcast.test/1")
        self.assertIn(".mp3#t=75", self.page())

    def test_a_recording_out_of_reach_does_not_cost_the_lecture(self) -> None:
        self.source("file:///C:/locked/first.mp4")
        with patch("slidelogue.pipeline.local_path", side_effect=PermissionError("denied")):
            page = self.page()
        self.assertIn("Hello.", page)
        self.assertNotIn("_blank", page)

    def test_nothing_to_open_leaves_the_time_as_it_is(self) -> None:
        for link in ("https://vimeo.com/1", "file:///C:/gone.mp4"):
            self.source(link)
            self.assertNotIn("_blank", self.page(), link)

    def test_notes_with_unnumbered_part_headings_are_not_taken_for_edited(self) -> None:
        name = self.folder.name
        write_notes(self.folder, name)
        notes = notes_path(self.folder, name)
        text = notes.read_text(encoding="utf-8")
        self.assertIn("## Part 1 · ", text)
        notes.write_text(text.replace("## Part 1 · ", "## "), encoding="utf-8")
        self.assertFalse(notes_edited(self.folder, name))
        notes.write_text(text.replace("Hello.", "Hello, all."), encoding="utf-8")
        self.assertTrue(notes_edited(self.folder, name))
