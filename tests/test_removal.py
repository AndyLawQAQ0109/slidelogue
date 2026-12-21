"""Deleting the app's data on uninstall: all of its own, and nothing else."""

import os
import re
import shutil
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from small_models import put_model, use_small_models
from slidelogue import downloads, removal, settings
from slidelogue.removal import SETTINGS_FILES, delete_data, main


@contextmanager
def unplugged(place: Path, error: int = 21, at_once: bool = True) -> Iterator[None]:
    """`place` as Windows tells of it on a disk that is not there, or, if not
    `at_once`, on one that goes away after the first look."""
    stat = os.stat
    gone = at_once

    def without(path, *arguments, **options):
        nonlocal gone
        if not isinstance(path, int) and Path(path).is_relative_to(place):
            if gone:
                raise OSError(None, "not there", str(path), error)
            gone = True
        return stat(path, *arguments, **options)

    # Some errors are the same to Python as a folder missing on a disk that is there.
    disk = removal._disk
    with patch("os.stat", without), patch.object(
            removal, "_disk", lambda path: None if gone and path == place else disk(path)):
        yield


class DeleteDataTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        home = patch.dict("os.environ", {
            "APPDATA": str(self.base / "roaming"), "LOCALAPPDATA": str(self.base / "local")})
        home.start()
        self.addCleanup(home.stop)
        os.environ.pop("SLIDELOGUE_DATA", None)
        self.app = self.base / "apps" / "Slidelogue"
        installed = patch.multiple(
            sys, create=True, frozen=True, executable=str(self.app / "Slidelogue.exe"))
        installed.start()
        self.addCleanup(installed.stop)
        use_small_models(self)
        self.usual = self.base / "local" / "Slidelogue"
        self.roaming = self.base / "roaming" / "Slidelogue"

    def write(self, *files: Path) -> None:
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"x")

    def fill(self, place: Path) -> None:
        put_model(place, "turbo")
        self.write(*(place / name for name in (
            downloads.MARKER, "models/medium.partial/model.bin.part", "gpu/cublas64_12.dll",
            "gpu/License.txt", f"programs/{downloads.YT_DLP.name}", f"programs/{downloads.DENO}",
            "programs/yt-dlp-updated", f"programs.partial/{downloads.YT_DLP.name}.part")))

    def fill_usual(self) -> None:
        self.write(self.usual / "youtube_cookies.txt",
                   self.usual / "logs" / "2026-12-12_101500.log",
                   self.usual / "logs" / "errors.log",
                   *(self.roaming / name for name in SETTINGS_FILES if name != "downloads.json"))

    def test_nothing_is_left(self) -> None:
        self.fill(self.usual)
        self.fill_usual()
        self.assertEqual(delete_data(), [])
        self.assertFalse(self.usual.exists())
        self.assertFalse(self.roaming.exists())

    def test_downloads_beside_the_app_go_and_the_app_stays(self) -> None:
        # Its own files are for the uninstaller, which is still to come.
        program = [self.app / "Slidelogue.exe", self.app / "_internal" / "python313.dll"]
        self.write(*program)
        self.fill(self.app)
        self.fill_usual()
        self.assertEqual(delete_data(), [])
        self.assertEqual(sorted(entry.name for entry in self.app.iterdir()),
                         ["Slidelogue.exe", "_internal"])
        self.assertTrue(program[1].is_file())
        self.assertFalse(self.roaming.exists())

    def test_downloads_from_when_the_app_was_in_another_folder_go_too(self) -> None:
        downloads._claim(settings.data_directory())
        self.fill(self.app)
        with patch.object(sys, "executable", str(self.base / "new" / "Slidelogue.exe")):
            self.assertEqual(delete_data(), [])
        self.assertFalse(self.app.exists())
        self.assertFalse(self.roaming.exists())

    def test_downloads_are_found_where_the_user_put_them(self) -> None:
        self.fill(self.usual)  # left behind when the other place was chosen
        self.fill_usual()
        chosen = self.base / "D" / "Slidelogue"
        downloads.change_location(chosen)
        self.fill(chosen)
        self.assertEqual(delete_data(), [])
        for place in (chosen, self.usual, self.roaming):
            self.assertFalse(place.exists(), place)
        self.assertTrue(chosen.parent.is_dir())

    def test_every_place_used_before_is_cleared_too(self) -> None:
        places = [self.base / name / "Slidelogue" for name in ("D", "E", "F")]
        for place in places:
            downloads.change_location(place)
            self.fill(place)
        stopped = self.base / "G" / "Slidelogue"
        with self.assertRaises(downloads.DownloadCancelled):
            downloads.move_location(
                stopped, lambda *_: None,
                lambda: (stopped / "models" / "turbo" / "config.json").is_file())
        self.assertTrue(stopped.is_dir())
        self.assertEqual(delete_data(), [])
        for place in (*places, stopped, self.roaming):
            self.assertFalse(place.exists(), place)

    def test_a_place_emptied_by_a_move_is_forgotten(self) -> None:
        first, second = self.base / "D" / "Slidelogue", self.base / "E" / "Slidelogue"
        downloads.change_location(first)
        self.fill(first)
        downloads.move_location(second, lambda *_: None, lambda: False)
        self.assertEqual(list(settings.download_places()), [second, self.app, self.usual])

    def test_a_place_set_from_outside_is_found_once_it_is_not(self) -> None:
        with patch.dict("os.environ", {"SLIDELOGUE_DATA": str(self.base / "set")}):
            downloads._claim(settings.data_directory())
        self.fill(self.base / "set")
        self.assertEqual(delete_data(), [])
        self.assertFalse((self.base / "set").exists())

    def test_a_disk_that_is_not_connected_is_named_and_can_be_tried_again(self) -> None:
        self.fill_usual()
        away, back = self.base / "D" / "Slidelogue", self.base / "E" / "Slidelogue"
        for place in (away, back):
            downloads.change_location(place)
            self.fill(place)
        said = self.base / "left.txt"
        with unplugged(away):
            self.assertEqual(main([str(said)]), 1)
        self.assertEqual(said.read_bytes(), b"\xef\xbb\xbf" + str(away).encode())
        self.assertFalse(back.exists())
        self.assertEqual([file.name for file in self.roaming.iterdir()], ["downloads.json"])

        said.unlink()
        self.assertEqual(main([str(said)]), 0)
        self.assertFalse(said.exists())
        for place in (away, self.roaming):
            self.assertFalse(place.exists(), place)

    def test_a_network_folder_that_cannot_be_reached_does_not_stop_the_rest(self) -> None:
        # Windows has many errors for this, and Path.is_file() raises most of them.
        for error in (53, 64, 121, 1231, 1326):
            for at_once in (True, False):
                with self.subTest(error=error, at_once=at_once):
                    away = self.base / "nas" / "Slidelogue"
                    downloads.change_location(away)
                    self.fill(away)
                    self.fill(self.usual)
                    self.fill_usual()
                    with unplugged(away, error, at_once):
                        self.assertEqual(delete_data(), [away])
                    self.assertFalse(self.usual.exists())
                    self.assertEqual(
                        [file.name for file in self.roaming.iterdir()], ["downloads.json"])
                    self.assertEqual(delete_data(), [])
                    self.assertFalse(away.exists())

    def test_disks_that_cannot_be_connected_together_are_cleared_in_turn(self) -> None:
        first, second = self.base / "D" / "Slidelogue", self.base / "E" / "Slidelogue"
        for place, other in ((first, second), (second, first)):  # the one in use too
            with self.subTest(cleared_first=place.parent.name):
                for either in (first, second):
                    downloads.change_location(either)
                    self.fill(either)
                with unplugged(other):
                    self.assertEqual(delete_data(), [other])
                with unplugged(place):
                    self.assertEqual(delete_data(), [])
                self.assertFalse(self.roaming.exists())

    def test_another_disk_with_the_same_letter_is_not_taken_for_it(self) -> None:
        place = self.base / "E" / "Slidelogue"
        downloads.change_location(place)
        self.fill(place)
        place.rename(self.base / "unplugged")
        recorded = self.roaming / "downloads.json"
        this_disk = str(os.stat(self.base).st_dev)
        self.assertIn(this_disk, recorded.read_text(encoding="utf-8"))
        recorded.write_text(
            recorded.read_text(encoding="utf-8").replace(this_disk, "1"), encoding="utf-8")
        self.assertEqual(delete_data(), [place])
        self.assertTrue(recorded.is_file())
        # Whatever its number, once it has the app's folder it is the one.
        (self.base / "unplugged").rename(place)
        self.assertEqual(delete_data(), [])
        self.assertFalse(place.exists())
        self.assertFalse(self.roaming.exists())

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_a_folder_known_only_by_its_mark_can_be_tried_again(self) -> None:
        place = self.base / "E" / "Slidelogue"
        downloads.change_location(place)
        self.fill(place)
        recorded = self.roaming / "downloads.json"
        recorded.write_text(recorded.read_text(encoding="utf-8").replace(
            str(os.stat(place).st_dev), "1"), encoding="utf-8")
        with downloads.hold_downloads("turbo"):
            self.assertEqual(delete_data(), [place])
        self.assertEqual(delete_data(), [])
        self.assertFalse(place.exists())

    def test_places_that_cannot_be_read_just_now_are_not_forgotten(self) -> None:
        place = self.base / "D" / "Slidelogue"
        downloads.change_location(place)
        for held in (place, self.usual):
            self.fill(held)
        self.fill_usual()
        recorded, read = self.roaming / "downloads.json", Path.read_text

        def locked(path: Path, *arguments, **options) -> str:
            if path == recorded:
                raise PermissionError(13, "in use")
            return read(path, *arguments, **options)

        with patch.object(Path, "read_text", locked), patch("slidelogue.settings.time.sleep"):
            self.assertEqual(delete_data(), [self.roaming])
        self.assertFalse(self.usual.exists())
        self.assertEqual([file.name for file in self.roaming.iterdir()], ["downloads.json"])
        self.assertEqual(delete_data(), [])
        self.assertFalse(place.exists())
        self.assertFalse(self.roaming.exists())

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_a_place_that_was_not_recorded_is_once_another_is_chosen(self) -> None:
        place = self.base / "D" / "Slidelogue"
        for moved in (False, True):
            with self.subTest(moved=moved):
                self.fill(place)
                # As if the list of places could not be written then.
                settings.save_settings(
                    {"data_directory": str(place)}, self.roaming / "downloads.json")
                other = self.base / "E" / "Slidelogue"
                if moved:
                    with downloads.hold_downloads("turbo"), \
                            patch.object(downloads, "_in_use", return_value=False):
                        self.assertTrue(downloads.move_location(
                            other, lambda *_: None, lambda: False))
                else:
                    downloads.change_location(other)
                self.assertEqual(delete_data(), [])
                for folder in (place, other, self.roaming):
                    self.assertFalse(folder.exists(), folder)

    def test_a_folder_the_user_deleted_is_not_missed(self) -> None:
        place = self.base / "E" / "Slidelogue"
        downloads.change_location(place)
        shutil.rmtree(place.parent)
        self.assertEqual(delete_data(), [])
        self.assertFalse(self.roaming.exists())

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_a_file_in_use_is_told_and_can_be_tried_again(self) -> None:
        chosen = self.base / "D" / "Slidelogue"
        downloads.change_location(chosen)
        self.fill(chosen)
        with downloads.hold_downloads("turbo"):
            self.assertEqual(delete_data(), [chosen])
        self.assertEqual(delete_data(), [])
        self.assertFalse(chosen.exists())
        self.assertFalse(self.roaming.exists())

    def test_nothing_is_left_when_everything_is_in_one_folder(self) -> None:
        with patch.dict("os.environ", {"APPDATA": str(self.base / "local")}):
            self.fill(self.usual)
            self.fill_usual()
            self.write(self.usual / "settings.json")
            self.assertEqual(delete_data(), [])
        self.assertFalse(self.usual.exists())

    def test_what_else_is_in_the_folder_stays(self) -> None:
        shared = self.base / "shared"
        self.fill(shared)
        theirs = [shared / name for name in (
            "thesis.docx", "models/ship.stl", "gpu/notes.txt", "logs/2026-12-12_101500.log",
            "programs/mine.exe")] + [self.usual / "logs" / "mine.log"]
        self.write(*theirs)
        with patch.dict("os.environ", {"SLIDELOGUE_DATA": str(shared)}):
            self.assertEqual(delete_data(), [])
        self.assertEqual(sorted(file for file in shared.rglob("*") if file.is_file()),
                         sorted(theirs[:-1]))
        self.assertTrue(theirs[-1].is_file())

    def test_with_nothing_there_it_is_done_at_once(self) -> None:
        self.assertEqual(delete_data(), [])

    def test_every_settings_file_is_known(self) -> None:
        # All are named in settings.py, each as "<name>.json".
        source = Path(settings.__file__).read_text(encoding="utf-8")
        named = set(re.findall(r'"(\w+\.json)"', source))
        self.assertEqual(named, set(SETTINGS_FILES))
