"""The notice that there is a newer version, and getting it, without ever asking GitHub."""

import hashlib
import io
import json
import os
import time
import tkinter as tk
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

from test_downloads import CONTENT, DownloadTestCase, _Server, never
from test_prompts import _tk_available
from slidelogue import programs, ui, updates
from slidelogue.downloads import DownloadCancelled, DownloadError
from slidelogue.linux_update import UpdateError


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


class DownloadVersionTests(DownloadTestCase):
    NAME = f"Slidelogue-0.9.2-{updates._FILE}"

    def setUp(self) -> None:
        super().setUp()
        release = patch.object(updates, "_RELEASE", self.address)
        release.start()
        self.addCleanup(release.stop)
        self.publish(f"{hashlib.sha256(CONTENT).hexdigest()}  {self.NAME}\n")

    def publish(self, sums: str) -> None:
        _Server.files = {"/v0.9.2/SHA256SUMS": sums.encode(), f"/v0.9.2/{self.NAME}": CONTENT}

    def download(self, cancelled=never) -> Path:
        return updates.download_version("0.9.2", self.base, lambda *_: None, cancelled)

    def assert_nothing_kept(self) -> None:
        self.assertEqual(list(self.base.iterdir()), [])

    def test_it_is_saved_once_it_is_checked(self) -> None:
        file = self.download()
        self.assertEqual(file, self.base / self.NAME)
        self.assertEqual(file.read_bytes(), CONTENT)

    def test_one_that_does_not_match_its_checksum_is_not_kept(self) -> None:
        self.publish(f"{'0' * 64}  {self.NAME}\n")
        with self.assertRaises(DownloadError):
            self.download()
        self.assert_nothing_kept()

    def test_without_a_checksum_for_it_nothing_is_downloaded(self) -> None:
        right = hashlib.sha256(CONTENT).hexdigest()
        for sums in ("", "<html>Sign in to this Wi-Fi", f"{right}  Other-{self.NAME}",
                     f"{right}  {self.NAME}.old", f"{right[:-1]}  {self.NAME}", self.NAME):
            with self.subTest(sums=sums):
                self.publish(sums)
                with self.assertRaisesRegex(DownloadError, "can be checked"):
                    self.download()
                self.assert_nothing_kept()

    def test_a_release_without_it_is_an_error_to_show(self) -> None:
        _Server.files = {}
        with self.assertRaisesRegex(DownloadError, "0.9.2"):
            self.download()
        self.assert_nothing_kept()

    def test_it_can_be_stopped(self) -> None:
        with self.assertRaises(DownloadCancelled):
            self.download(cancelled=lambda: True)

    @skipUnless(os.name == "nt", "only Windows marks files from the internet")
    def test_windows_is_told_that_it_is_from_the_internet(self) -> None:
        with open(f"{self.download()}:Zone.Identifier", encoding="ascii") as mark:
            self.assertIn("ZoneId=3", mark.read())

    def test_the_downloads_folder_is_there(self) -> None:
        self.assertTrue(updates.downloads_folder().is_dir())


class OpenInstallerTests(TestCase):
    def open(self, **result: object) -> bool:
        def start(_path: Path) -> None:
            self.reset = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
            if error := result.get("error"):
                raise error  # type: ignore[misc]

        with patch.object(programs.os, "startfile", start, create=True), \
                patch.object(programs, "hold_running_mark") as self.held:
            try:
                return programs.open_installer(Path("setup.exe"))
            finally:
                self.assertNotIn("PYINSTALLER_RESET_ENVIRONMENT", os.environ)

    def failed(self, winerror: int) -> OSError:
        error = OSError("no")
        error.winerror = winerror  # type: ignore[attr-defined]
        return error

    def test_the_new_version_starts_afresh(self) -> None:
        self.assertTrue(self.open())
        self.assertEqual(self.reset, "1")
        self.held.assert_not_called()

    def test_no_to_windows_leaves_the_app_open(self) -> None:
        self.assertFalse(self.open(error=self.failed(1223)))
        self.held.assert_called_once_with()

    def test_one_that_cannot_be_started_is_an_error(self) -> None:
        with self.assertRaises(OSError):
            self.open(error=self.failed(5))
        self.held.assert_called_once_with()

    @skipUnless(os.name == "nt", "only Windows has the mark")
    def test_the_installer_no_longer_sees_the_app_running(self) -> None:
        import ctypes

        def seen() -> bool:
            handle = ctypes.windll.kernel32.OpenMutexW(0x00100000, False, name)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
            return bool(handle)

        name = f"Slidelogue-test-{os.getpid()}"
        with patch.object(programs, "packaged", return_value=True), \
                patch.object(programs, "RUNNING_MARK", name), \
                patch.object(programs, "_running_mark", None):
            programs.hold_running_mark()
            self.assertTrue(seen())
            with patch.object(programs.os, "startfile", side_effect=self.failed(1223)):
                self.assertFalse(programs.open_installer(Path("setup.exe")))
            self.assertTrue(seen())  # the app stays, so it is held again
            with patch.object(programs.os, "startfile") as start:
                start.side_effect = lambda _path: self.assertFalse(seen())
                self.assertTrue(programs.open_installer(Path("setup.exe")))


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
        self.addCleanup(self.destroy)
        self.app = ui.SlidelogueApp(self.root)

    def destroy(self) -> None:
        try:
            self.cancel_timers()
            self.root.destroy()
        except tk.TclError:
            pass  # the app closed it, for the installer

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

    def test_a_newer_version_is_shown_and_leads_to_what_is_new(self) -> None:
        dialog = self.open()
        self.assertIn("0.9.2", self.app.update_button.cget("text"))
        with patch.object(ui.webbrowser, "open", return_value=True) as opened:
            self.press(dialog, "What is new")
        opened.assert_called_once_with(updates.DOWNLOAD_PAGE)

    def test_without_a_browser_the_address_is_given(self) -> None:
        dialog = self.open()
        with patch.object(ui.webbrowser, "open", return_value=False), \
                patch.object(ui.messagebox, "showinfo") as told:
            self.press(dialog, "What is new")
        self.assertIn(updates.DOWNLOAD_PAGE, told.call_args.args[1])

    def open(self) -> tk.Toplevel:
        self.look("0.9.2")
        self.app.update_button.invoke()
        dialog, = (w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        dialog.grab_release()
        return dialog

    def widgets(self, parent: tk.Misc, kind: type) -> list:
        found = [child for child in parent.winfo_children() if isinstance(child, kind)]
        for child in parent.winfo_children():
            found += self.widgets(child, kind)
        return found

    def press(self, dialog: tk.Toplevel, text: str) -> None:
        button, = (b for b in self.widgets(dialog, ui.ttk.Button) if b.cget("text") == text)
        button.invoke()

    def wait_for_text(self, dialog: tk.Toplevel, text: str) -> None:
        until = time.monotonic() + 5
        while not any(text in str(label.cget("text"))
                      for label in self.widgets(dialog, ui.ttk.Label)):
            self.assertLess(time.monotonic(), until, f"never said {text!r}")
            self.root.update()
            time.sleep(0.01)

    def downloaded(self, system: str = "win32") -> tk.Toplevel:
        on = patch.object(ui, "sys", SimpleNamespace(platform=system))
        on.start()
        self.addCleanup(on.stop)
        dialog = self.open()
        with patch.object(ui, "download_version", return_value=Path("new-version")) as fetched:
            self.press(dialog, "Download")
            self.wait_for_text(dialog, "Downloaded and checked")
        self.assertEqual(fetched.call_args.args[0], "0.9.2")
        return dialog

    def test_nothing_is_downloaded_before_the_user_says_so(self) -> None:
        with patch.object(ui, "download_version") as fetched, \
                patch.object(ui.webbrowser, "open") as opened:
            dialog = self.open()
            self.root.update()
            self.press(dialog, "Close")
        fetched.assert_not_called()
        opened.assert_not_called()

    def test_install_opens_the_installer_and_closes_the_app(self) -> None:
        dialog = self.downloaded()
        with patch.object(ui, "open_installer", return_value=True) as opened, \
                patch.object(self.app, "_on_close") as closed:
            opened.side_effect = lambda _path: closed.assert_not_called() or True
            self.press(dialog, "Install")
        opened.assert_called_once_with(Path("new-version"))
        closed.assert_called_once_with()

    def test_the_app_stays_if_the_installer_does_not_open(self) -> None:
        dialog = self.downloaded()
        for result in ({"return_value": False}, {"side_effect": OSError("blocked")}):
            with self.subTest(result=result), patch.object(ui, "open_installer", **result), \
                    patch.object(self.app, "_on_close") as closed:
                self.press(dialog, "Install")
                closed.assert_not_called()
        self.wait_for_text(dialog, "blocked")

    def test_a_running_queue_is_not_cut_off(self) -> None:
        for system, installs in (("win32", "open_installer"), ("linux", "prepare")):
            with self.subTest(system=system):
                dialog = self.downloaded(system)
                self.app._working = True
                with patch.object(ui, installs) as installing:
                    self.press(dialog, "Install")
                installing.assert_not_called()
                self.wait_for_text(dialog, "still running")
                self.app._working = False
                dialog.destroy()

    def install_on_linux(self, **steps: object) -> tuple[tk.Toplevel, MagicMock]:
        """Press Install there, with what each step of linux_update does."""
        dialog = self.downloaded("linux")
        done = MagicMock()
        done.open_elsewhere.return_value = False
        done.configure_mock(**steps)
        for name in ("open_elsewhere", "prepare", "put_in_place"):
            step = patch.object(ui, name, getattr(done, name))
            step.start()
            self.addCleanup(step.stop)
        closing = patch.object(self.app, "_on_close", done.close)
        closing.start()
        self.addCleanup(closing.stop)
        self.press(dialog, "Install")
        return dialog, done

    def test_on_linux_the_app_puts_it_in_place_itself(self) -> None:
        _dialog, done = self.install_on_linux()
        until = time.monotonic() + 5
        while not done.close.called:
            self.assertLess(time.monotonic(), until, "timed out")
            self.root.update()
            time.sleep(0.01)
        self.assertEqual([call[0] for call in done.method_calls],
                         ["open_elsewhere", "prepare", "put_in_place", "close"])
        self.assertEqual(done.prepare.call_args.args[0], Path("new-version"))
        self.assertTrue(self.app.start_again)

    def test_on_linux_the_app_stays_as_it_is_if_a_step_fails(self) -> None:
        for step, error in (("prepare", UpdateError("does not run")),
                            ("put_in_place", OSError(13, "Permission denied"))):
            with self.subTest(step=step):
                dialog, done = self.install_on_linux(**{f"{step}.side_effect": error})
                self.wait_for_text(dialog, "You still have")
                done.close.assert_not_called()
                self.assertFalse(self.app.start_again)
                self.press(dialog, "Install")  # it can be tried again
                dialog.destroy()

    def test_on_linux_another_window_has_to_be_closed_first(self) -> None:
        dialog, done = self.install_on_linux(**{"open_elsewhere.return_value": True})
        self.wait_for_text(dialog, "another window")
        done.prepare.assert_not_called()

    def test_a_download_that_fails_can_be_tried_again(self) -> None:
        dialog = self.open()
        with patch.object(ui, "download_version", side_effect=DownloadError("no network")):
            self.press(dialog, "Download")
            self.wait_for_text(dialog, "no network")
        with patch.object(ui, "download_version", return_value=Path("new-version")):
            self.press(dialog, "Download")
            self.wait_for_text(dialog, "Downloaded and checked")

    def test_nothing_is_shown_without_one(self) -> None:
        self.assertFalse(self.app.update_button.winfo_manager())
        self.look(None)
        self.assertFalse(self.app.update_button.winfo_manager())


class StartTests(TestCase):
    def start(self, packaged: bool, updated: bool = False):
        with patch.object(ui, "packaged", return_value=packaged), \
                patch.object(ui, "use_own_programs"), patch.object(ui, "hold_running_mark"), \
                patch.object(ui.tk, "Tk"), patch.object(ui, "SlidelogueApp") as window, \
                patch.object(ui, "start_again") as self.started_again:
            window.return_value.start_again = updated
            ui.main()
        return window.return_value.look_for_update

    def test_only_the_installed_app_looks(self) -> None:
        self.start(packaged=True).assert_called_once_with()
        self.start(packaged=False).assert_not_called()

    def test_the_new_version_is_opened_only_after_an_update(self) -> None:
        self.start(packaged=True)
        self.started_again.assert_not_called()
        self.start(packaged=True, updated=True)
        self.started_again.assert_called_once_with(ui.app_folder())
