"""The window on a screen too low for all of it: 768 pixels, or 1080 at 150 %."""

import tkinter as tk
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from test_prompts import _tk_available
from slidelogue import ui


@skipUnless(_tk_available(), "needs a display for Tk")
class SmallScreenTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = patch.dict("os.environ", {
            "APPDATA": directory.name, "SLIDELOGUE_DATA": directory.name})
        home.start()
        self.addCleanup(home.stop)
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)
        self.app = ui.SlidelogueApp(self.root)
        self.root.minsize(1, 1)
        self.root.maxsize(3000, 3000)  # or it stops at the size of this screen

    def cancel_timers(self) -> None:
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", timer)

    def make(self, height: int) -> None:
        self.root.geometry(f"1000x{height}")
        for _ in range(3):
            self.root.update()
        self.assertEqual(self.root.winfo_height(), height)

    def place(self, widget: tk.Misc) -> tuple[int, int]:
        """Its top and bottom in the window."""
        top = widget.winfo_rooty() - self.root.winfo_rooty()
        return top, top + widget.winfo_height()

    def wheel(self, widget: tk.Misc, delta: int = -120) -> None:
        if (self.root.tk.call("tk", "windowingsystem") == "x11" and tk.TkVersion < 9
                and abs(delta) == 120):
            widget.event_generate("<Button-4>" if delta > 0 else "<Button-5>")
        else:
            widget.event_generate("<MouseWheel>", delta=delta)
        self.root.update()

    def test_start_progress_and_queue_can_always_be_seen(self) -> None:
        for height in (640, 688, 800, 940):
            self.make(height)
            for widget in (self.app.start_button, self.app.progress, self.app.queue_tree):
                top, bottom = self.place(widget)
                with self.subTest(height=height, widget=str(widget)):
                    self.assertGreater(bottom - top, 1)
                    self.assertLessEqual(bottom, height)
            self.assertGreaterEqual(self.app.queue_tree.winfo_height(), 60)

    def test_the_window_is_laid_out_in_a_few_rounds(self) -> None:
        # Laid out carelessly it can take 25 rounds, and seconds before the window is shown.
        with patch.object(self.app._form, "fit", wraps=self.app._form.fit) as fit:
            self.make(940)
        self.assertLess(fit.call_count, 8)

    def test_it_only_scrolls_when_it_has_to(self) -> None:
        self.make(940)
        self.assertFalse(self.app._form.scrolls)
        before = self.place(self.app.links_text)
        self.wheel(self.app.save_pdf_check)
        self.assertEqual(self.place(self.app.links_text), before)
        self.make(640)
        self.assertTrue(self.app._form.scrolls)
        self.wheel(self.app.save_pdf_check)
        self.assertLess(self.place(self.app.links_text)[0], before[0])
        self.make(940)
        self.assertFalse(self.app._form.scrolls)
        self.assertEqual(self.place(self.app.links_text), before)

    def test_a_touchpads_small_steps_go_as_far_as_one_of_a_wheel(self) -> None:
        self.make(640)
        start = self.place(self.app.links_text)[0]
        self.wheel(self.app.save_pdf_check)
        turned = start - self.place(self.app.links_text)[0]
        self.wheel(self.app.save_pdf_check, 120)
        self.assertEqual(self.place(self.app.links_text)[0], start)
        for _ in range(10):
            self.wheel(self.app.save_pdf_check, -12)
        self.assertAlmostEqual(start - self.place(self.app.links_text)[0], turned, delta=5)

    def test_the_form_keeps_its_width_when_it_scrolls(self) -> None:
        self.make(940)
        width = self.app._form.inside.winfo_width()
        self.make(640)
        self.assertEqual(self.app._form.inside.winfo_width(), width)
        bar = self.app._form._scrollbar
        self.assertTrue(bar.winfo_ismapped())
        right = bar.winfo_rootx() - self.root.winfo_rootx() + bar.winfo_width()
        self.assertLessEqual(right, self.root.winfo_width())

    def test_the_wheel_does_not_change_a_choice_on_its_way(self) -> None:
        self.make(640)
        chosen = self.app.scenario_var.get()
        self.wheel(self.app.scenario_combo)
        self.assertEqual(self.app.scenario_var.get(), chosen)

    def test_the_wheel_still_scrolls_a_long_list_of_links(self) -> None:
        self.make(640)
        self.app.links_text.insert("1.0", "https://example.com/video\n" * 30)
        self.app.links_text.yview_moveto(0)
        self.root.update()
        before = self.place(self.app.links_text)
        self.wheel(self.app.links_text)
        self.assertEqual(self.place(self.app.links_text), before)
        self.assertGreater(self.app.links_text.yview()[0], 0)

    def test_the_tab_key_brings_a_hidden_field_into_view(self) -> None:
        self.make(640)
        field, start = self.app.save_pdf_check, self.app.start_button
        self.assertGreater(self.place(field)[1], self.place(start)[0])
        field.event_generate("<<TraverseIn>>")
        self.root.update()
        self.assertLessEqual(self.place(field)[1], self.place(start)[0])
        self.app.links_text.event_generate("<<TraverseIn>>")
        self.root.update()
        self.assertGreaterEqual(self.place(self.app.links_text)[0], 0)

    def dialog_at(self, screen: tuple[int, int, int, int], window: tuple[int, int]) -> list[int]:
        """Where a dialog 560 pixels high goes: left and top."""
        self.make(640)
        dialog = tk.Toplevel(self.root)
        tk.Frame(dialog, width=300, height=560).grid()
        with patch.object(self.app, "_screen_around", return_value=screen), \
                patch.object(self.root, "winfo_rootx", return_value=window[0]), \
                patch.object(self.root, "winfo_rooty", return_value=window[1]), \
                patch.object(self.app, "_style_title_bar"), \
                patch.object(dialog, "grab_set"), \
                patch.object(dialog, "geometry") as geometry:
            self.app._show_dialog(dialog, SimpleNamespace(focus_set=lambda: None))
        return [int(part) for part in geometry.call_args.args[0].split("+")[1:]]

    def test_the_buttons_of_a_dialog_are_above_the_taskbar(self) -> None:
        _, y = self.dialog_at((0, 0, 1280, 680), (100, 200))
        self.assertEqual(y + 560 + 40, 680)

    def test_a_dialog_stays_on_the_screen_of_its_window(self) -> None:
        # One below the first, and one to the left of it.
        _, y = self.dialog_at((0, 1080, 1920, 2120), (100, 1200))
        self.assertGreaterEqual(y, 1200)
        x, _ = self.dialog_at((-1920, 0, 0, 1040), (-1500, 100))
        self.assertEqual(x, -1500 + (1000 - 300) // 2)

    def test_it_knows_the_screen_it_is_on(self) -> None:
        self.make(640)
        left, top, right, bottom = self.app._screen_around(self.root)
        self.assertLess(left, right)
        self.assertLess(top, bottom)
        # On the first screen, where a new window is put, both say the same.
        self.assertEqual((left, top, right, bottom), self.app._screen_area())
