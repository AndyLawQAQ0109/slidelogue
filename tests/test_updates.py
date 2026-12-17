"""The notice that there is a newer version, without ever asking GitHub."""

import io
import json
import time
import tkinter as tk
import urllib.error
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from test_prompts import _tk_available
from slidelogue import ui, updates


class NewerVersionTests(TestCase):
    def ask(self, answer: object, current: str = "0.9.1") -> str | None:
        """What is made of GitHub's answer: the body it sends, or an error."""
        reply = {"side_effect": answer} if isinstance(answer, Exception) else {
            "return_value": io.BytesIO(answer)}
        with patch.object(updates, "__version__", current), \
                patch.object(updates.urllib.request, "urlopen", **reply) as self.urlopen:
            return updates.newer_version()

    def tagged(self, tag: object, current: str = "0.9.1") -> str | None:
        return self.ask(json.dumps({"tag_name": tag}).encode(), current)

    def test_a_newer_release_is_reported_by_its_number(self) -> None:
        self.assertEqual(self.tagged("v0.9.2"), "0.9.2")
        self.assertEqual(self.tagged("1.0"), "1.0")

    def test_numbers_are_compared_as_numbers(self) -> None:
        self.assertEqual(self.tagged("v0.10.0"), "0.10.0")
        self.assertIsNone(self.tagged("v0.9.1", current="0.10.0"))

    def test_the_same_or_an_older_release_is_not(self) -> None:
        self.assertIsNone(self.tagged("v0.9.1"))
        self.assertIsNone(self.tagged("v0.9.0"))
        self.assertIsNone(self.tagged("v1.0", current="1.0.0"))

    def test_a_tag_that_is_no_version_is_ignored(self) -> None:
        for tag in ("nightly", "v2.0-beta", "v2", "", None, 2, "9.9\nClick here"):
            with self.subTest(tag=tag):
                self.assertIsNone(self.tagged(tag))

    def test_no_answer_is_no_news(self) -> None:
        missing = urllib.error.HTTPError("", 404, "Not Found", None, None)  # type: ignore[arg-type]
        for answer in (urllib.error.URLError("offline"), TimeoutError(), missing,
                       updates.http.client.IncompleteRead(b""),
                       b"", b"<html>Sign in to this Wi-Fi", b"\xff\xfe", b"[]", b"{}"):
            with self.subTest(answer=answer):
                self.assertIsNone(self.ask(answer))

    def test_github_is_told_nothing_about_the_user(self) -> None:
        self.tagged("v0.9.2")
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.full_url, updates._LATEST)
        self.assertIsNone(request.data)
        self.assertEqual(dict(request.header_items()), {
            "User-agent": "Slidelogue", "Accept": "application/vnd.github+json"})


@skipUnless(_tk_available(), "needs a display for Tk")
class NoticeTests(TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = patch.dict("os.environ", {
            "APPDATA": folder.name, "SLIDELOGUE_DATA": folder.name})
        home.start()
        self.addCleanup(home.stop)
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)
        self.app = ui.SlidelogueApp(self.root)

    def cancel_timers(self) -> None:
        for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
            self.root.tk.call("after", "cancel", timer)

    def look(self, answer: str | None) -> None:
        with patch.object(ui, "newer_version", return_value=answer) as asked:
            self.app.look_for_update()
            until = time.monotonic() + 5
            while not asked.called or (answer and not self.app.update_button.winfo_manager()):
                self.assertLess(time.monotonic(), until, "timed out")
                self.root.update()
                time.sleep(0.01)
        self.root.update()

    def test_a_newer_version_is_shown_and_leads_to_its_download(self) -> None:
        self.look("0.9.2")
        self.assertIn("0.9.2", self.app.update_button.cget("text"))
        with patch.object(ui.webbrowser, "open", return_value=True) as opened:
            self.app.update_button.invoke()
        opened.assert_called_once_with(updates.DOWNLOAD_PAGE)

    def test_without_a_browser_the_address_is_given(self) -> None:
        self.look("0.9.2")
        with patch.object(ui.webbrowser, "open", return_value=False), \
                patch.object(ui.messagebox, "showinfo") as told:
            self.app.update_button.invoke()
        self.assertIn(updates.DOWNLOAD_PAGE, told.call_args.args[1])

    def test_nothing_is_shown_without_one(self) -> None:
        self.assertFalse(self.app.update_button.winfo_manager())
        self.look(None)
        self.assertFalse(self.app.update_button.winfo_manager())


class StartTests(TestCase):
    def start(self, packaged: bool):
        with patch.object(ui, "packaged", return_value=packaged), \
                patch.object(ui, "use_own_programs"), patch.object(ui, "hold_running_mark"), \
                patch.object(ui.tk, "Tk"), patch.object(ui, "SlidelogueApp") as window:
            ui.main()
        return window.return_value.look_for_update

    def test_only_the_installed_app_looks(self) -> None:
        self.start(packaged=True).assert_called_once_with()
        self.start(packaged=False).assert_not_called()
