from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from slidelogue.pipeline import (
    BatchItem,
    is_reserved_filename,
    normalize_filename,
    parse_batch_input,
    sanitize_filename,
)
from slidelogue import ui
from slidelogue.ui import SlidelogueApp


_DEVICE_NAMES = (
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
)


def _reserved_spellings(device: str) -> tuple[str, ...]:
    """The ways a title or user-typed name can still land on a device."""
    return (
        device,
        device.lower(),
        device.capitalize(),
        f"{device}.txt",
        f"{device.lower()}.tar.gz",
        f"{device.capitalize()}. Ed lecture notes",
        f"{device} .md",
        f"{device}  . notes",
    )


class ReservedFilenameTests(TestCase):
    def test_recognises_every_device_however_it_is_spelled(self) -> None:
        for device in _DEVICE_NAMES:
            for name in _reserved_spellings(device):
                with self.subTest(name=name):
                    self.assertTrue(is_reserved_filename(name))

    def test_leaves_ordinary_names_alone(self) -> None:
        for name in ("Con Ed lecture", "CONTEXT", "COM10", "LPT0", "_CON",
                     "console.log", "Auxiliary. notes", "NULL"):
            with self.subTest(name=name):
                self.assertFalse(is_reserved_filename(name))

    def test_sanitized_titles_are_never_reserved(self) -> None:
        for device in _DEVICE_NAMES:
            for title in (*_reserved_spellings(device), f"  {device}  ", f"{device}..."):
                with self.subTest(title=title):
                    cleaned = sanitize_filename(title)
                    self.assertFalse(is_reserved_filename(cleaned), cleaned)
                    normalize_filename(cleaned)  # the user-facing check agrees

    def test_the_part_before_the_first_dot_is_what_changes(self) -> None:
        self.assertEqual(sanitize_filename("Con. Ed lecture notes"),
                         "_Con. Ed lecture notes")

    def test_a_long_reserved_title_still_fits_the_length_limit(self) -> None:
        cleaned = sanitize_filename("CON." + "x" * 400)
        self.assertLessEqual(len(cleaned), 90)
        self.assertFalse(is_reserved_filename(cleaned))

    def test_user_names_with_a_spaced_device_stem_are_rejected(self) -> None:
        for name in ("CON .md", "nul  . notes", "Com1.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                normalize_filename(name)


class ConflictingInlineNameTests(TestCase):
    def test_one_video_given_two_names_is_rejected(self) -> None:
        text = ("https://youtu.be/X1 | Lesson 5\n"
                "https://youtu.be/b\n"
                "https://www.youtube.com/watch?v=X1 | Lesson 5 review\n")
        with self.assertRaises(ValueError) as caught:
            parse_batch_input(text)
        message = str(caught.exception)
        self.assertTrue(message.startswith("Line 3:"), message)
        self.assertIn("Lesson 5", message)
        self.assertIn("line 1", message)

    def test_the_earlier_line_named_is_the_one_reported(self) -> None:
        # The first line is bare, so the name came from line 2.
        text = ("https://youtu.be/X1\n"
                "https://youtu.be/X1 | Lesson 5\n"
                "https://youtu.be/X1 | Lesson 6\n")
        with self.assertRaises(ValueError) as caught:
            parse_batch_input(text)
        self.assertIn("Line 3:", str(caught.exception))
        self.assertIn("line 2", str(caught.exception))

    def test_the_same_name_twice_is_still_one_item(self) -> None:
        items = parse_batch_input("https://youtu.be/X1 | Lesson 5\n"
                                  "https://youtu.be/X1 | Lesson 5\n")
        self.assertEqual(items, [BatchItem(url="https://youtu.be/X1", name="Lesson 5")])

    def test_a_name_on_only_one_line_is_kept_either_way(self) -> None:
        for text in ("https://youtu.be/X1 | Lesson 5\nhttps://youtu.be/X1\n",
                     "https://youtu.be/X1\nhttps://youtu.be/X1 | Lesson 5\n"):
            with self.subTest(text=text):
                items = parse_batch_input(text)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0].name, "Lesson 5")


def _app_stub(base: Path, last_output: Path | None) -> MagicMock:
    """Just enough of the app for its methods to run without opening a window."""
    app = MagicMock()
    app._working = False
    app._last_output = last_output
    app.directory_var.get.return_value = str(base)
    app.skip_existing_var.get.return_value = True
    template = ui.PipelineOptions(url="", filename="", save_directory=base)
    app._validated_batch.return_value = ([ui.BatchItem("https://youtu.be/X1")], template)
    return app


class OpenFolderTests(TestCase):
    def test_a_new_run_forgets_the_previous_runs_folder(self) -> None:
        with TemporaryDirectory() as directory:
            earlier = Path(directory) / "old base" / "Earlier video"
            earlier.mkdir(parents=True)
            app = _app_stub(Path(directory) / "new base", earlier)

            with patch.object(ui, "missing_dependencies", return_value=[]), \
                    patch.object(ui, "RunLog"), patch.object(ui.threading, "Thread"):
                SlidelogueApp._start(app)

            self.assertIsNone(app._last_output)

    def test_opens_the_base_folder_when_nothing_in_this_run_finished(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            app = _app_stub(base, None)
            self.assertEqual(SlidelogueApp._folder_to_open(app), base)

    def test_opens_the_last_finished_video_in_the_base_folder(self) -> None:
        with TemporaryDirectory() as directory:
            base = Path(directory)
            finished = base / "Ep one"
            finished.mkdir()
            app = _app_stub(base, finished)
            self.assertEqual(SlidelogueApp._folder_to_open(app), finished)

    def test_ignores_a_finished_folder_under_another_base(self) -> None:
        with TemporaryDirectory() as directory:
            finished = Path(directory) / "old base" / "Ep one"
            finished.mkdir(parents=True)
            new_base = Path(directory) / "new base"
            app = _app_stub(new_base, finished)
            self.assertEqual(SlidelogueApp._folder_to_open(app), new_base)
