import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from slidelogue.pipeline import (
    BatchItem,
    ItemStatus,
    PipelineError,
    PipelineOptions,
    PipelineResult,
    PipelineRunner,
    SignIn,
    build_download_command,
    build_title_command,
    cookie_file_problem,
    cookie_text_problem,
    describe_yt_dlp_failure,
    explain_yt_dlp_failure,
    header_to_netscape,
    pasted_cookies_to_netscape,
    js_runtime_arguments,
)
from slidelogue.settings import load_settings, save_settings

URL = "https://youtu.be/abc"
FUTURE = int(time.time()) + 86_400
PAST = int(time.time()) - 86_400
MEMBERS_ERROR = (
    "ERROR: [youtube] abc: Join this channel to get access to members-only "
    "content like this video, and other exclusive perks."
)


def cookie_line(
    name: str, expires: int = FUTURE, domain: str = ".youtube.com", http_only: bool = False
) -> str:
    prefix = "#HttpOnly_" if http_only else ""
    return f"{prefix}{domain}\tTRUE\t/\tTRUE\t{expires}\t{name}\tvalue"


def run_quietly(runner: PipelineRunner, items, template, **extra):
    return runner.run_batch(
        items,
        template,
        on_log=lambda line: None,
        on_stage=lambda stage, percent: None,
        on_item=lambda index, total, item: None,
        **extra,
    )


class SignInTests(TestCase):
    def test_not_signed_in_adds_nothing(self) -> None:
        self.assertEqual(SignIn().arguments(), [])
        self.assertFalse(SignIn().active)

    def test_cookie_file_and_browser_arguments(self) -> None:
        self.assertEqual(SignIn(cookie_file=Path("c.txt")).arguments(), ["--cookies", "c.txt"])
        self.assertEqual(
            SignIn(browser="firefox").arguments(), ["--cookies-from-browser", "firefox"]
        )

    def test_rejects_both_sources_and_unknown_browsers(self) -> None:
        with self.assertRaises(ValueError):
            SignIn(browser="firefox", cookie_file=Path("c.txt"))
        with self.assertRaises(ValueError):
            SignIn(browser="netscape")

    def test_both_yt_dlp_calls_carry_the_sign_in(self) -> None:
        # A members-only video will not even report its title to a guest.
        sign_in = SignIn(cookie_file=Path("c.txt"))
        options = PipelineOptions(
            url=URL, filename="x", save_directory=Path("out"), sign_in=sign_in
        )
        for command in (build_title_command(URL, sign_in), build_download_command(options)):
            with self.subTest(command=command[:3]):
                self.assertEqual(command[command.index("--cookies") + 1], "c.txt")
                self.assertEqual(command[-1], URL)

    def test_both_yt_dlp_calls_are_answered_in_utf_8(self) -> None:
        # The downloaded yt-dlp.exe ignores PYTHONIOENCODING.
        options = PipelineOptions(url=URL, filename="x", save_directory=Path("out"))
        for command in (build_title_command(URL), build_download_command(options)):
            self.assertIn("--ignore-config", command)
            self.assertIn("--no-plugin-dirs", command)
            self.assertEqual(command[command.index("--encoding") + 1], "utf-8")

    def test_commands_stay_unsigned_by_default(self) -> None:
        options = PipelineOptions(url=URL, filename="x", save_directory=Path("out"))
        for command in (build_title_command(URL), build_download_command(options)):
            self.assertNotIn("--cookies", command)
            self.assertNotIn("--cookies-from-browser", command)


class PlayableFormatTests(TestCase):
    def test_download_prefers_formats_windows_can_play(self) -> None:
        # Opus audio in an MP4 plays silently in Windows' built-in players.
        options = PipelineOptions(url=URL, filename="x", save_directory=Path("out"))
        command = build_download_command(options)
        self.assertEqual(command[command.index("--format-sort") + 1], "vcodec:h264,acodec:aac")
        self.assertEqual(command[command.index("--format") + 1], "bv+ba/b/ba")


class JsRuntimeTests(TestCase):
    def _arguments_with(self, *installed: str) -> list[str]:
        def which(name):
            return f"C:/bin/{name}.exe" if name in installed else None

        with patch("slidelogue.pipeline.shutil.which", side_effect=which):
            return js_runtime_arguments()

    def test_node_is_named_because_yt_dlp_only_looks_for_deno(self) -> None:
        self.assertEqual(self._arguments_with("node"), ["--js-runtimes", "node"])

    def test_deno_needs_no_argument(self) -> None:
        self.assertEqual(self._arguments_with("deno", "node"), [])

    def test_nothing_installed_adds_nothing(self) -> None:
        self.assertEqual(self._arguments_with(), [])

    def test_both_commands_carry_the_runtime(self) -> None:
        options = PipelineOptions(url=URL, filename="x", save_directory=Path("out"))
        with patch("slidelogue.pipeline.js_runtime", return_value="node"):
            for command in (build_title_command(URL), build_download_command(options)):
                self.assertEqual(command[command.index("--js-runtimes") + 1], "node")

    def test_missing_runtime_is_explained(self) -> None:
        lines = [
            "WARNING: [youtube] abc: n challenge solving failed: Some formats may be missing.",
            "ERROR: [youtube] abc: Requested format is not available.",
        ]
        self.assertIn("Install Deno", explain_yt_dlp_failure(lines, SignIn()))


class CookieFileTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "cookies.txt"

    def _write(self, *lines: str) -> Path:
        self.path.write_text(
            "# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n", encoding="utf-8"
        )
        return self.path

    def test_a_signed_in_export_passes(self) -> None:
        path = self._write(
            cookie_line("LOGIN_INFO", http_only=True),
            cookie_line("__Secure-3PAPISID"),
            cookie_line("PREF"),
        )
        self.assertIsNone(cookie_file_problem(path))

    def test_missing_file(self) -> None:
        self.assertIn("not found", cookie_file_problem(self.path))

    def test_json_export_is_rejected(self) -> None:
        self.path.write_text('[{"name": "LOGIN_INFO"}]', encoding="utf-8")
        self.assertIn("Netscape", cookie_file_problem(self.path))

    def test_export_made_while_signed_out(self) -> None:
        path = self._write(cookie_line("PREF"), cookie_line("VISITOR_INFO1_LIVE"))
        self.assertIn("no signed-in YouTube session", cookie_file_problem(path))

    def test_cookies_for_another_site_do_not_count(self) -> None:
        path = self._write(
            cookie_line("LOGIN_INFO", domain=".example.com"),
            cookie_line("SAPISID", domain=".example.com"),
        )
        self.assertIn("no signed-in YouTube session", cookie_file_problem(path))

    def test_expired_session(self) -> None:
        path = self._write(cookie_line("LOGIN_INFO", PAST), cookie_line("SAPISID", PAST))
        self.assertIn("expired", cookie_file_problem(path))

    def test_session_cookies_never_expire(self) -> None:
        path = self._write(cookie_line("LOGIN_INFO", 0), cookie_line("SAPISID", 0))
        self.assertIsNone(cookie_file_problem(path))


class CookieHeaderConversionTests(TestCase):
    def test_a_copied_header_becomes_a_usable_cookies_file(self) -> None:
        header = "cookie: PREF=f6=4; LOGIN_INFO=AFmm:x==; SAPISID=abc/def; __Host-X=1"
        text = header_to_netscape(header)
        rows = [line.split("\t") for line in text.splitlines()[1:]]
        # Values may contain '=' themselves; only the first one splits.
        self.assertIn(["LOGIN_INFO", "AFmm:x=="], [row[5:] for row in rows])
        self.assertEqual(rows[-1][:2], ["www.youtube.com", "FALSE"])

        with TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.txt"
            path.write_text(text, encoding="utf-8")
            self.assertIsNone(cookie_file_problem(path))

        with self.assertRaises(ValueError):
            header_to_netscape("   ")


class PastedCookiesTests(TestCase):
    def test_header_with_prefix_and_line_wraps_is_accepted(self) -> None:
        # A wrap can land mid-value; the halves must rejoin without a space.
        pasted = "cookie: PREF=f6=4; LOGIN_INFO=AF\r\n mm; __Secure-3PAPISID=abc\n"
        netscape = pasted_cookies_to_netscape(pasted)
        self.assertIsNone(cookie_text_problem(netscape))
        self.assertIn("\tLOGIN_INFO\tAFmm\n", netscape)

    def test_a_whole_cookies_file_is_kept_as_is(self) -> None:
        pasted = "\n".join((cookie_line("LOGIN_INFO"), cookie_line("SAPISID")))
        self.assertEqual(pasted_cookies_to_netscape(pasted), pasted + "\n")

    def test_a_header_from_the_wrong_request_points_at_log_event(self) -> None:
        # e.g. the googlevideo.com videoplayback request, which has no sign-in.
        with self.assertRaisesRegex(ValueError, "log_event"):
            pasted_cookies_to_netscape("PREF=f6=4; VISITOR_INFO1_LIVE=x")

    def test_empty_paste_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            pasted_cookies_to_netscape("  \n ")


class FailureExplanationTests(TestCase):
    def test_members_only_without_sign_in_says_to_sign_in(self) -> None:
        hint = explain_yt_dlp_failure([MEMBERS_ERROR], SignIn())
        self.assertIn("Paste cookies", hint)

    def test_members_only_while_signed_in_blames_the_account(self) -> None:
        hint = explain_yt_dlp_failure([MEMBERS_ERROR], SignIn(browser="firefox"))
        self.assertIn("Firefox profile cannot watch it", hint)

    def test_locked_and_encrypted_browser_cookies(self) -> None:
        locked = "ERROR: Could not copy Chrome cookie database. See  https://example"
        encrypted = "ERROR: Failed to decrypt with DPAPI. See  https://example"
        self.assertIn("Paste cookies", explain_yt_dlp_failure([locked], SignIn()))
        self.assertIn("Paste cookies", explain_yt_dlp_failure([encrypted], SignIn()))

    def test_unrelated_failures_get_no_hint(self) -> None:
        self.assertIsNone(explain_yt_dlp_failure(["ERROR: Video unavailable"], SignIn()))

    def test_description_leads_with_yt_dlp_reason(self) -> None:
        message = describe_yt_dlp_failure(
            "yt-dlp exited with code 1.", ["[youtube] abc: Downloading", MEMBERS_ERROR], SignIn()
        )
        self.assertTrue(message.startswith("Join this channel"), message)
        self.assertIn("Paste cookies", message)

    def test_description_falls_back_to_the_exit_code(self) -> None:
        message = describe_yt_dlp_failure("yt-dlp exited with code 1.", ["noise"], SignIn())
        self.assertEqual(message, "yt-dlp exited with code 1.")


class RunnerSignInTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.save_directory = Path(directory.name)
        self.template = PipelineOptions(url="", filename="", save_directory=self.save_directory)

    def test_title_failure_explains_members_only(self) -> None:
        def fake_run_command(command, on_log):
            on_log(MEMBERS_ERROR)
            raise PipelineError("yt-dlp exited with code 1.")

        with patch.object(PipelineRunner, "_run_command", side_effect=fake_run_command):
            report = run_quietly(PipelineRunner(), [BatchItem(URL)], self.template)
        outcome = report.outcomes[0]
        self.assertIs(outcome.status, ItemStatus.FAILED)
        self.assertIn("members-only", outcome.message)
        self.assertIn("Paste cookies", outcome.message)

    def test_title_lookup_is_signed_in(self) -> None:
        commands = []

        def fake_run_command(command, on_log):
            commands.append(command)
            on_log("YT_TITLE:Members Stream")

        def fake_run_one(options, on_log, on_stage):
            path = options.output_directory / "x.txt"
            return PipelineResult(path, path, path)

        template = PipelineOptions(
            url="", filename="", save_directory=self.save_directory,
            sign_in=SignIn(browser="firefox"),
        )
        with patch.object(PipelineRunner, "_run_command", side_effect=fake_run_command), \
                patch.object(PipelineRunner, "_run_one", side_effect=fake_run_one):
            report = run_quietly(PipelineRunner(), [BatchItem(URL)], template)
        self.assertIn("--cookies-from-browser", commands[0])
        self.assertEqual(report.outcomes[0].name, "Members Stream")

    def test_reports_each_outcome_as_it_happens(self) -> None:
        seen = []

        def fake_run_one(options, on_log, on_stage):
            if options.filename == "b":
                raise PipelineError("boom")
            path = options.output_directory / f"{options.filename}.txt"
            return PipelineResult(path, path, path)

        items = [BatchItem(f"https://youtu.be/{n}", n) for n in ("a", "b")]
        with patch.object(PipelineRunner, "_run_one", side_effect=fake_run_one):
            run_quietly(
                PipelineRunner(), items, self.template,
                on_outcome=lambda index, outcome: seen.append((index, outcome.status)),
            )
        self.assertEqual(seen, [(1, ItemStatus.DONE), (2, ItemStatus.FAILED)])


class SettingsTests(TestCase):
    def test_round_trip(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "settings.json"
            save_settings({"sign_in": "Firefox", "theme": "dark"}, path)
            self.assertEqual(load_settings(path), {"sign_in": "Firefox", "theme": "dark"})

    def test_missing_or_damaged_file_is_ignored(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            self.assertEqual(load_settings(path), {})
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_settings(path), {})
            path.write_text('["a list"]', encoding="utf-8")
            self.assertEqual(load_settings(path), {})
