"""The Downloads window, with the downloads themselves stubbed out."""

import gc
import os
import threading
import time
import tkinter as tk
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from small_models import put_model, use_small_models
from test_prompts import _tk_available
from slidelogue import ui
from slidelogue.downloads import (
    GPU_LIBRARIES,
    GPU_SUPPORT_OFFERED,
    DownloadCancelled,
    DownloadError,
    hold_downloads,
    installed_models,
)
from slidelogue.settings import chosen_device, load_settings


@skipUnless(_tk_available(), "needs a display for Tk")
class DownloadWindowTests(TestCase):
    def setUp(self) -> None:
        # The windows of earlier tests, here: in a download thread, each of their
        # variables would wait a second for a main loop that has ended.
        gc.collect()
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)
        use_small_models(self)
        environment = patch.dict("os.environ", {
            "APPDATA": folder.name, "SLIDELOGUE_DATA": folder.name})
        environment.start()
        self.addCleanup(environment.stop)
        card = patch.object(ui, "nvidia_gpu", return_value="Test card")
        self.card = card.start()
        self.addCleanup(card.stop)
        gpu = patch.object(ui, "install_gpu_support")  # never the real 550 MB
        self.gpu = gpu.start()
        self.addCleanup(gpu.stop)
        # As on a computer with yt-dlp and Deno, whatever this one has.
        missing = patch.object(ui, "missing_dependencies", return_value=[])
        self.missing = missing.start()
        self.addCleanup(missing.stop)
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)
        self.app = ui.SlidelogueApp(self.root)

    def cancel_timers(self) -> None:
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            # Not after_cancel: a timer may belong to a dialog, which would then
            # fail to take it down with itself.
            self.root.tk.call("after", "cancel", timer)

    def have(self, name: str) -> None:
        put_model(self.data, name)

    def open(self) -> tk.Toplevel:
        self.app._start()  # with no model, Start leads here
        return self.only_dialog()

    def only_dialog(self) -> tk.Toplevel:
        windows = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
        self.assertEqual(len(windows), 1)
        windows[0].grab_release()
        self.root.update()
        return windows[0]

    def find(self, parent: tk.Misc, kind: type) -> list:
        found = [child for child in parent.winfo_children() if isinstance(child, kind)]
        for child in parent.winfo_children():
            found += self.find(child, kind)
        return found

    def button(self, dialog: tk.Toplevel, text: str):
        return next(b for b in self.find(dialog, ui.ttk.Button) if b.cget("text") == text)

    def texts(self, dialog: tk.Toplevel) -> str:
        return "\n".join(str(label.cget("text")) for label in self.find(dialog, ui.ttk.Label))

    def wait_for(self, condition) -> None:
        until = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), until, "timed out")
            self.root.update()
            time.sleep(0.01)

    def low_screen(self, height: int = 574) -> None:
        """As on 1366x768 at 125 %, with the taskbar."""
        area = patch.object(self.app, "_screen_around", return_value=(0, 0, 1092, height))
        area.start()
        self.addCleanup(area.stop)
        self.root.update()  # shown, as it is when a button in it is pressed

    def bottom(self, widget: tk.Misc) -> int:
        self.root.update()
        return widget.winfo_rooty() + widget.winfo_height()

    def can_be_seen(self, dialog: tk.Toplevel, widget: tk.Misc) -> bool:
        """Whether it is in the part of the list that is shown."""
        self.root.update()
        form, = self.find(dialog, ui.ScrolledForm)
        canvas, = self.find(form, tk.Canvas)
        return (widget.winfo_rooty() >= canvas.winfo_rooty()
                and self.bottom(widget) <= self.bottom(canvas))

    def last_row(self, dialog: tk.Toplevel) -> tk.Misc:
        """The card's, or where there is none to offer, the heading of links below it."""
        if GPU_SUPPORT_OFFERED:
            return self.row(dialog, "Support for Test card")
        return next(label for label in self.find(dialog, ui.ttk.Label)
                    if str(label.cget("text")) == "Links")

    def row(self, dialog: tk.Toplevel, name: str) -> tk.Misc:
        return next(check for check in self.find(dialog, ui.ttk.Checkbutton)
                    if str(check.cget("text")).startswith(name))

    def test_on_a_low_screen_the_list_scrolls_and_the_buttons_stay(self) -> None:
        self.low_screen()
        dialog = self.open()
        form, = self.find(dialog, ui.ScrolledForm)
        self.assertTrue(form.scrolls)
        for name in ("Close", "Download", "Change…"):
            self.assertLessEqual(self.bottom(self.button(dialog, name)), 574)
        self.assertTrue(self.can_be_seen(dialog, self.row(dialog, "turbo")))
        card = self.last_row(dialog)
        self.assertFalse(self.can_be_seen(dialog, card))
        for _ in range(5):
            card.event_generate("<MouseWheel>", delta=-120)
        self.assertTrue(self.can_be_seen(dialog, card))

    def test_on_a_larger_one_all_of_it_is_shown(self) -> None:
        self.low_screen(1040)
        dialog = self.open()
        form, = self.find(dialog, ui.ScrolledForm)
        self.assertFalse(form.scrolls)
        self.assertTrue(self.can_be_seen(dialog, self.last_row(dialog)))

    def test_what_a_link_waits_for_is_scrolled_to(self) -> None:
        self.low_screen()
        self.missing.return_value = ["yt-dlp", "Deno"]
        self.app._show_downloads(for_links=True)
        dialog = self.only_dialog()
        self.assertTrue(self.can_be_seen(dialog, self.row(dialog, "Support for links")))

    def test_a_long_message_does_not_push_the_buttons_off_the_screen(self) -> None:
        self.low_screen()
        dialog = self.open()
        full = threading.Event()

        def install(model, progress, stopped):
            full.wait(5)
            raise DownloadError("No room. " * 40)

        with patch.object(ui, "install_model", side_effect=install):
            self.button(dialog, "Download").invoke()
            self.assertLessEqual(self.bottom(self.button(dialog, "Stop")), 574)
            full.set()
            self.wait_for(lambda: "No room." in self.texts(dialog))
        self.assertLessEqual(self.bottom(self.button(dialog, "Download")), 574)

    def test_it_is_not_moved_sideways_when_it_is_done(self) -> None:
        # With room to spare. On a low screen it is moved up if it does not fit, which
        # would hang on whether the random name of the folder takes up a second line.
        self.low_screen(1040)
        dialog = self.open()
        dialog.geometry("+40+20")  # where the user dragged it
        self.root.update()
        before = dialog.winfo_x(), dialog.winfo_y()

        with patch.object(ui, "install_model", side_effect=lambda model, *_: self.have(model.name)):
            self.button(dialog, "Download").invoke()
            self.wait_for(lambda: "Everything is downloaded." in self.texts(dialog))
        self.root.update()
        self.assertEqual((dialog.winfo_x(), dialog.winfo_y()), before)

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_start_without_a_model_offers_the_recommended_one_and_the_card(self) -> None:
        dialog = self.open()
        self.assertEqual(self.ticked(dialog), ["turbo", "Support for Test card"])

    def ticked(self, dialog: tk.Toplevel) -> list[str]:
        return [str(check.cget("text")).split(" · ")[0]
                for check in self.find(dialog, ui.ttk.Checkbutton)
                if check.instate(["selected", "!disabled"])]

    def test_a_link_without_yt_dlp_offers_it_and_a_file_does_not_need_it(self) -> None:
        self.have("turbo")
        self.app._refresh_models()
        self.card.return_value = None
        self.missing.return_value = ["yt-dlp", "Deno"]
        self.app.directory_var.set(str(self.data))
        self.app.links_text.insert("1.0", "https://youtu.be/abc")
        self.app._start()
        dialog = self.only_dialog()
        self.assertEqual(self.ticked(dialog), ["Support for links"])
        self.assertFalse(self.app._working)

        def install(progress, stopped):
            self.missing.return_value = []

        self.button(dialog, "Close").invoke()
        with patch.object(ui, "install_link_programs", side_effect=install) as links:
            self.app._start()
            dialog = self.only_dialog()
            self.button(dialog, "Download").invoke()
            self.wait_for(lambda: "Everything is downloaded." in self.texts(dialog))
        links.assert_called_once()
        self.assertEqual(self.ticked(dialog), [])

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_a_downloaded_model_can_be_used_at_once(self) -> None:
        dialog = self.open()

        def install(model, progress, stopped):
            progress(1, 2)
            self.have(model.name)

        with patch.object(ui, "install_model", side_effect=install) as model:
            self.button(dialog, "Download").invoke()
            self.wait_for(lambda: "Everything is downloaded." in self.texts(dialog))

        self.assertEqual((model.call_count, self.gpu.call_count), (1, 1))
        self.assertEqual(self.app._selected_model_name(), "turbo")
        self.assertEqual(self.app.status_var.get(), "Ready")

    def test_stop_waits_for_the_download_to_let_go(self) -> None:
        dialog = self.open()
        started = threading.Event()

        def install(model, progress, stopped):
            started.set()
            while not stopped():
                time.sleep(0.01)
            raise DownloadCancelled("stopped")

        with patch.object(ui, "install_model", side_effect=install):
            self.button(dialog, "Download").invoke()
            self.assertTrue(started.wait(5))
            self.button(dialog, "Stop").invoke()
            self.wait_for(lambda: "Stopped." in self.texts(dialog))
        self.assertTrue(dialog.winfo_exists())
        self.button(dialog, "Close").invoke()
        self.assertFalse(dialog.winfo_exists())

    def test_a_failed_download_is_explained_and_can_be_tried_again(self) -> None:
        dialog = self.open()
        with patch.object(ui, "install_model", side_effect=DownloadError("No room.")):
            self.button(dialog, "Download").invoke()
            self.wait_for(lambda: "No room." in self.texts(dialog))
        self.assertTrue(self.button(dialog, "Download").instate(["!disabled"]))

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_without_a_card_nothing_is_offered_for_one(self) -> None:
        self.card.return_value = None
        dialog = self.open()
        self.assertIn("No NVIDIA card was found", self.texts(dialog))

    def choose_folder(self, dialog: tk.Toplevel, folder: Path, move: bool | None):
        with patch.object(ui.filedialog, "askdirectory", return_value=str(folder)), \
                patch.object(ui.messagebox, "askyesnocancel", return_value=move) as ask:
            self.button(dialog, "Change…").invoke()
        return ask

    def free_to_choose(self) -> Path:
        """Without SLIDELOGUE_DATA, so in the default place under LOCALAPPDATA."""
        local = patch.dict("os.environ", {"LOCALAPPDATA": str(self.data / "local")})
        local.start()
        self.addCleanup(local.stop)
        del os.environ["SLIDELOGUE_DATA"]
        put_model(self.data / "local" / "Slidelogue", "turbo")
        self.app._refresh_models()
        return self.data / "other disk"

    def test_downloads_can_be_moved_to_another_disk(self) -> None:
        other = self.free_to_choose()
        self.app._show_downloads()
        self.choose_folder(self.only_dialog(), other, move=True)
        moved = other / "Slidelogue"
        self.wait_for(lambda: str(moved) in self.all_texts())

        self.assertEqual([model.path for model in installed_models()],
                         [moved / "models" / "turbo"])
        self.assertEqual(self.app._selected_model_name(), "turbo")
        self.assertFalse((self.data / "local" / "Slidelogue").exists())

    def test_what_was_in_use_and_left_behind_is_named(self) -> None:
        other = self.free_to_choose()
        left = self.data / "local" / "Slidelogue" / "models" / "turbo" / "model.bin"
        self.app._show_downloads()
        with patch.object(ui, "move_location", return_value=[left]), \
                patch.object(ui.messagebox, "showinfo") as told:
            self.choose_folder(self.only_dialog(), other, move=True)
            self.wait_for(lambda: told.called)
        self.assertIn(str(left.parent), told.call_args.args[1])

    def all_texts(self) -> str:
        return "\n".join(self.texts(w) for w in self.root.winfo_children()
                         if isinstance(w, tk.Toplevel))

    def test_or_left_where_they_are(self) -> None:
        other = self.free_to_choose()
        self.app._show_downloads()
        self.choose_folder(self.only_dialog(), other, move=False)
        self.assertEqual(installed_models(), [])
        self.assertEqual(self.app.status_var.get(), "Download a speech model to begin")
        self.assertTrue((self.data / "local" / "Slidelogue" / "models" / "turbo").is_dir())

    def test_changing_ones_mind_changes_nothing(self) -> None:
        other = self.free_to_choose()
        self.app._show_downloads()
        self.choose_folder(self.only_dialog(), other, move=None)
        self.assertEqual(len(installed_models()), 1)
        self.assertFalse(other.exists())

    def test_a_place_set_from_outside_cannot_be_changed_here(self) -> None:
        dialog = self.open()
        self.assertTrue(self.button(dialog, "Change…").instate(["disabled"]))
        self.assertIn("Set by SLIDELOGUE_DATA", self.texts(dialog))

    def press_delete(self, dialog: tk.Toplevel, name: str, sure: bool = True):
        """The button in the row that starts with this name."""
        row = next(int(label.grid_info()["row"]) for label in self.find(dialog, ui.ttk.Label)
                   if f"✓  {name} ·" in str(label.cget("text")))
        button = next(b for b in self.find(dialog, ui.ttk.Button)
                      if b.cget("text") == "Delete" and b.grid_info().get("row") == row)
        with patch.object(ui.messagebox, "askyesno", return_value=sure) as ask:
            button.invoke()
        return ask

    def deletable(self, dialog: tk.Toplevel) -> int:
        return len([b for b in self.find(dialog, ui.ttk.Button)
                    if b.cget("text") == "Delete" and b.grid_info()])

    def test_a_model_can_be_deleted_and_downloaded_again(self) -> None:
        for name in ("turbo", "medium"):
            self.have(name)
        self.app._refresh_models()
        self.app._show_downloads()
        dialog = self.only_dialog()
        self.assertEqual(self.deletable(dialog), 2)
        self.press_delete(dialog, "turbo")

        self.assertFalse((self.data / "models" / "turbo").exists())
        self.assertEqual(self.app._selected_model_name(), "medium")
        self.assertIn("turbo was deleted.", self.texts(dialog))
        self.assertEqual(self.deletable(dialog), 1)
        box = next(check for check in self.find(dialog, ui.ttk.Checkbutton)
                   if str(check.cget("text")).startswith("turbo · "))
        self.assertTrue(box.grid_info())
        self.assertTrue(box.instate(["!selected", "!disabled"]))

        self.press_delete(dialog, "medium")
        self.assertEqual(self.app.model_var.get(), "")
        self.assertEqual(self.app.status_var.get(), "Download a speech model to begin")

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_nothing_is_deleted_without_a_yes_or_while_in_use(self) -> None:
        self.have("turbo")
        self.app._refresh_models()
        self.app._show_downloads()
        dialog = self.only_dialog()
        self.assertTrue(self.press_delete(dialog, "turbo", sure=False).called)
        with hold_downloads("turbo"):
            self.press_delete(dialog, "turbo")
        self.assertIn("It is in use", self.texts(dialog))
        self.assertEqual([model.name for model in installed_models()], ["turbo"])
        self.assertEqual(self.app._selected_model_name(), "turbo")

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_nothing_can_be_deleted_during_a_download(self) -> None:
        self.have("turbo")
        self.app._refresh_models()
        self.app._show_downloads()
        dialog = self.only_dialog()
        finish = threading.Event()
        self.gpu.side_effect = lambda progress, stopped: finish.wait(5)
        self.button(dialog, "Download").invoke()
        self.assertTrue(self.button(dialog, "Delete").instate(["disabled"]))
        finish.set()
        self.wait_for(lambda: "Everything is downloaded." in self.texts(dialog))
        self.assertTrue(self.button(dialog, "Delete").instate(["!disabled"]))

    def test_the_users_own_yt_dlp_is_not_offered_for_deletion(self) -> None:
        self.app._show_downloads()
        dialog = self.only_dialog()
        self.assertIn("Support for links · already installed", self.texts(dialog))
        self.assertEqual(self.deletable(dialog), 0)

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_the_processor_can_be_chosen_and_is_remembered(self) -> None:
        self.assertIn("Until then, the processor is used", self.hint())
        self.app.device_var.set("Processor")
        self.app._choose_device()
        self.assertIn("takes many times longer", self.hint())
        self.assertEqual(chosen_device(load_settings()), "cpu")
        # And then the card needs no support.
        self.assertEqual(self.ticked(self.open()), ["turbo"])

        self.have("turbo")
        self.app._refresh_models()
        self.app.directory_var.set(str(self.data))
        self.app.links_text.insert("1.0", "https://youtu.be/abc")
        self.assertEqual(self.app._validated_batch()[1].device, "cpu")

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_the_card_is_used_unless_the_processor_is_chosen(self) -> None:
        self.assertEqual(self.app._device(), "auto")
        for name in GPU_LIBRARIES:
            (self.data / "gpu").mkdir(exist_ok=True)
            (self.data / "gpu" / name).write_bytes(b"MZ")
        self.app._refresh_models()
        self.assertIn("the processor takes over", self.hint())

    @skipUnless(GPU_SUPPORT_OFFERED, "graphics card support is offered on Windows only")
    def test_the_driver_is_left_alone_until_the_downloads_window_opens(self) -> None:
        self.app._choose_device()
        self.app._refresh_models()
        self.card.assert_not_called()
        self.open()
        self.card.assert_called()

    def hint(self) -> str:
        return str(self.app.device_hint.cget("text"))

    @skipUnless(not GPU_SUPPORT_OFFERED, "elsewhere than on Windows")
    def test_elsewhere_the_processor_is_all_there_is(self) -> None:
        self.assertEqual(self.app._device(), "cpu")
        self.assertEqual(list(self.app.device_combo.cget("values")), ["Processor"])
        self.assertTrue(self.app.device_combo.instate(["disabled"]))
        self.assertIn("Windows only", self.hint())
        dialog = self.open()
        self.card.assert_not_called()
        self.assertIn("offered on Windows only", self.texts(dialog))
        self.assertEqual(self.ticked(dialog), ["turbo"])

    def test_another_model_does_not_change_the_one_chosen(self) -> None:
        self.have("medium")
        self.app._refresh_models()
        self.have("turbo")
        self.app._refresh_models()
        self.assertEqual(self.app._selected_model_name(), "medium")
