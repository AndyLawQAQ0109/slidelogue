"""Prompts for using slide notes with an AI model, and the window that offers them."""

import tkinter as tk
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from slidelogue import ui
from slidelogue.prompts import HOW_TO_USE, PROMPTS, prompt_named


def _tk_available() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


class PromptTests(TestCase):
    def test_every_prompt_has_a_unique_name_and_says_what_it_is_for(self) -> None:
        names = [prompt.name for prompt in PROMPTS]
        self.assertEqual(len(names), len(set(names)))
        for prompt in PROMPTS:
            with self.subTest(prompt=prompt.name):
                self.assertTrue(prompt.use.strip())
                self.assertGreater(len(prompt.text), 200)

    def test_every_prompt_explains_the_handout_and_asks_for_its_language(self) -> None:
        for prompt in PROMPTS:
            with self.subTest(prompt=prompt.name):
                self.assertIn("slide image is followed by what", prompt.text)
                self.assertIn("misheard", prompt.text)
                self.assertIn("language the lecture", prompt.text)

    def test_single_lecture_prompts_ask_for_slide_and_time_references(self) -> None:
        for prompt in PROMPTS:
            if prompt.name not in {"Whole course", "Flashcards"}:
                with self.subTest(prompt=prompt.name):
                    self.assertIn("(Slide N, mm:ss)", prompt.text)

    def test_the_instructions_name_the_pdf_and_the_tools(self) -> None:
        self.assertIn(".notes.pdf", HOW_TO_USE)
        for tool in ("Claude", "ChatGPT", "NotebookLM"):
            self.assertIn(tool, HOW_TO_USE)

    def test_no_sentence_is_broken_across_lines(self) -> None:
        # A hard break shows up mid-sentence in the window and in chat boxes.
        for prompt in PROMPTS:
            for line in prompt.text.splitlines():
                with self.subTest(prompt=prompt.name, line=line):
                    self.assertTrue(not line or line.endswith((".", ":")))

    def test_lookup_by_name(self) -> None:
        self.assertIs(prompt_named("Summary"), PROMPTS[1])
        with self.assertRaises(ValueError):
            prompt_named("Nope")


@skipUnless(_tk_available(), "needs a display for Tk")
class PromptWindowTests(TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        # Runs before the destroy: the window's polling timer must not fire
        # into a destroyed interpreter.
        self.addCleanup(self.cancel_timers)
        # Away from the real settings of whoever runs the tests.
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(ui, "save_settings"), patch.dict("os.environ", {"APPDATA": folder.name}):
            self.app = ui.SlidelogueApp(self.root)

    def cancel_timers(self) -> None:
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.after_cancel(timer)

    def dialog(self) -> tk.Toplevel:
        self.app._show_prompts()
        windows = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
        self.assertEqual(len(windows), 1)
        dialog = windows[0]
        dialog.grab_release()
        self.addCleanup(dialog.destroy)
        return dialog

    def widgets(self, parent: tk.Misc, kind: type) -> list:
        found = []
        for child in parent.winfo_children():
            if isinstance(child, kind):
                found.append(child)
            found += self.widgets(child, kind)
        return found

    def test_it_opens_on_the_first_prompt_and_copies_what_is_shown(self) -> None:
        dialog = self.dialog()
        text = self.widgets(dialog, tk.Text)[0]
        self.assertEqual(text.get("1.0", "end-1c"), PROMPTS[0].text)

        text.insert("end", "\nKeep it short.")
        copy = next(b for b in self.widgets(dialog, ui.ttk.Button)
                    if b.cget("text") == "Copy prompt")
        copy.invoke()

        self.assertEqual(self.root.clipboard_get(), PROMPTS[0].text + "\nKeep it short.")

    def test_choosing_another_prompt_shows_it(self) -> None:
        dialog = self.dialog()
        combo = self.widgets(dialog, ui.ttk.Combobox)[0]
        combo.set("Flashcards")
        combo.event_generate("<<ComboboxSelected>>")
        self.root.update()

        text = self.widgets(dialog, tk.Text)[0]
        self.assertEqual(text.get("1.0", "end-1c"), prompt_named("Flashcards").text)
