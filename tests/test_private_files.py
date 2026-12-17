"""Cookies are a login, so nobody else on the computer may read the files they are in."""

import io
import os
import sys
import tkinter as tk
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf, skipUnless
from unittest.mock import patch

from test_prompts import _tk_available
from slidelogue import settings, ui

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import cookies_from_header  # noqa: E402

HEADER = "SID=a; __Secure-3PAPISID=b; LOGIN_INFO=c"
NO_MODES = "Windows has no modes; its user folders are private"


class CookieFileCase(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.file = self.folder / "data" / "youtube_cookies.txt"
        for module in (settings, ui):
            self.patch(patch.object(module, "pasted_cookies_path", return_value=self.file))
        # What most systems have: others may read new files.
        self.addCleanup(os.umask, os.umask(0o022))

    def patch(self, patcher) -> None:
        patcher.start()
        self.addCleanup(patcher.stop)

    def put(self, file: Path) -> None:
        file.parent.mkdir(exist_ok=True)
        file.write_text("from before", encoding="utf-8")
        file.chmod(0o644)

    def assert_private(self, file: Path) -> None:
        self.assertEqual(oct(file.stat().st_mode & 0o777), oct(0o600))

    def assert_only_file(self, file: Path) -> None:
        self.assertEqual(list(file.parent.iterdir()), [file])


@skipUnless(_tk_available(), "needs a display for Tk")
class PasteCookiesTests(CookieFileCase):
    def paste(self) -> None:
        """As the user does it, in the window."""
        with patch.dict("os.environ", {"APPDATA": str(self.folder / "home"),
                                       "SLIDELOGUE_DATA": str(self.folder / "home")}):
            root = tk.Tk()
            try:
                app = ui.SlidelogueApp(root)
                app._paste_cookies()
                dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
                self.find(dialog, tk.Text).insert("1.0", HEADER)
                self.find(dialog, ui.ttk.Button, "Save and use").invoke()
                self.assertEqual(app.cookie_file_var.get(), str(self.file))
            finally:
                for timer in root.tk.splitlist(root.tk.call("after", "info")):
                    root.tk.call("after", "cancel", timer)
                root.destroy()

    def find(self, parent: tk.Misc, kind: type, text: str | None = None):
        for child in parent.winfo_children():
            if isinstance(child, kind) and (text is None or child.cget("text") == text):
                return child
            if (found := self.find(child, kind, text)) is not None:
                return found
        return None

    def test_they_take_the_place_of_the_ones_before(self) -> None:
        self.put(self.file)
        self.paste()
        said = self.file.read_text(encoding="utf-8")
        self.assertIn("LOGIN_INFO\tc\n", said)
        self.assertNotIn("from before", said)
        self.assert_only_file(self.file)

    @skipIf(os.name == "nt", NO_MODES)
    def test_only_the_user_can_read_them(self) -> None:
        # From the start, rather than from a moment after they are in the file.
        with patch("os.chmod", side_effect=AssertionError("changed afterwards")):
            self.paste()
        self.assert_private(self.file)

    @skipIf(os.name == "nt", NO_MODES)
    def test_nor_when_others_could_read_the_ones_before(self) -> None:
        self.put(self.file)
        self.paste()
        self.assert_private(self.file)


class CookiesFromHeaderTests(CookieFileCase):
    def convert(self) -> None:
        header = self.folder / "cookie_header.txt"
        header.write_text(HEADER, encoding="utf-8")
        self.file.parent.mkdir(exist_ok=True)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(
                cookies_from_header.main(["tool", str(header), str(self.file)]), 0)

    def test_the_tool_writes_them(self) -> None:
        self.convert()
        self.assertIn("LOGIN_INFO\tc\n", self.file.read_text(encoding="utf-8"))
        self.assert_only_file(self.file)

    @skipIf(os.name == "nt", NO_MODES)
    def test_only_the_user_can_read_them(self) -> None:
        for before in ("nothing there", "a file others can read"):
            with self.subTest(before=before):
                self.convert()
                self.assert_private(self.file)
            self.put(self.file)


@skipIf(os.name == "nt", NO_MODES)
class CookieFilePermissionTests(CookieFileCase):
    def test_starting_the_app_makes_them_private(self) -> None:
        self.put(self.file)
        settings.secure_pasted_cookies()
        self.assert_private(self.file)

    def test_a_file_the_user_chose_is_left_alone(self) -> None:
        chosen = self.folder / "cookies.txt"
        self.put(chosen)
        settings.secure_pasted_cookies()
        self.assertEqual(chosen.stat().st_mode & 0o777, 0o644)
