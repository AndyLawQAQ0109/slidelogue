"""Putting the downloads in another place, and moving the ones already there."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from small_models import put_model, use_small_models
from slidelogue import downloads
from slidelogue.downloads import (
    DownloadCancelled,
    DownloadError,
    change_location,
    downloaded_bytes,
    hold_downloads,
    installed_models,
    location_for,
    move_location,
)
from slidelogue.settings import (
    data_directory,
    forget_place,
    record_place,
    remember_data_directory,
    remember_save_directory,
    save_settings,
)


def never() -> bool:
    return False


class LocationTestCase(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        home = patch.dict("os.environ", {
            "APPDATA": str(self.base / "roaming"), "LOCALAPPDATA": str(self.base / "local")})
        home.start()
        self.addCleanup(home.stop)
        os.environ.pop("SLIDELOGUE_DATA", None)
        self.first = self.base / "local" / "Slidelogue"
        self.other = self.base / "D" / "Slidelogue"
        use_small_models(self)

    def fill(self, place: Path) -> None:
        put_model(place, "turbo")
        for file, content in (("models/medium.partial/model.bin.part", b"half"),
                              ("gpu/cublas64_12.dll", b"MZ"),
                              (f"programs/{downloads.YT_DLP.name}", b"MZ"),
                              (f"programs/{downloads.DENO}", b"MZ")):
            (place / file).parent.mkdir(parents=True, exist_ok=True)
            (place / file).write_bytes(content)


class LocationTests(LocationTestCase):
    def test_the_choice_is_remembered_beside_the_other_settings(self) -> None:
        self.assertEqual(data_directory(), self.first)
        change_location(self.other)
        self.assertEqual(data_directory(), self.other)
        remember_save_directory(self.base, picked=True)
        self.assertEqual(data_directory(), self.other)

    def test_the_environment_comes_first(self) -> None:
        change_location(self.other)
        with patch.dict("os.environ", {"SLIDELOGUE_DATA": str(self.base / "set")}):
            self.assertEqual(data_directory(), self.base / "set")

    def test_downloads_get_a_folder_of_their_own(self) -> None:
        plain = self.base / "Slidelogue"  # such as a copy of the source
        (plain / "models").mkdir(parents=True)
        self.assertEqual(location_for(plain), plain / "Slidelogue")
        change_location(self.other)
        change_location(self.base / "E")
        self.assertEqual(location_for(self.other), self.other)  # used before, so used again

    def test_a_folder_is_not_the_apps_for_the_names_in_it(self) -> None:
        theirs = self.base / "ml"
        self.fill(theirs)  # the very files, but never chosen
        (theirs / "gpu" / "my notes.txt").write_text("mine", encoding="utf-8")
        self.assertEqual(location_for(theirs), theirs / "Slidelogue")

    def link(self, name: Path, to: Path) -> None:
        name.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["cmd", "/c", "mklink", "/J", str(name), str(to)],
                       check=True, capture_output=True)

    @skipUnless(os.name == "nt", "the links are made with cmd")
    def test_moving_to_the_same_folder_under_another_name_deletes_nothing(self) -> None:
        self.fill(self.other)
        self.link(self.first, self.other)
        before = downloaded_bytes()
        self.assertEqual(move_location(self.other, lambda *_: None, never), [])
        self.assertEqual((data_directory(), downloaded_bytes()), (self.other, before))
        self.assertEqual(len(installed_models()), 1)
        change_location(self.base / "E")
        self.assertEqual(location_for(self.other), self.other)  # still known as the app's

    @skipUnless(os.name == "nt", "the links are made with cmd")
    def test_nor_when_only_a_folder_in_it_is_the_same(self) -> None:
        self.fill(self.other)
        self.link(self.first / "models", self.other / "models")
        move_location(self.other, lambda *_: None, never)
        self.assertEqual(len(installed_models()), 1)

    @skipUnless(os.name == "nt", "the links are made with cmd")
    def test_a_link_to_a_folder_with_more_in_it_stays(self) -> None:
        real = self.base / "real"
        self.fill(real)
        (real / "my notes.txt").write_text("mine", encoding="utf-8")
        self.link(self.first, real)
        move_location(self.other, lambda *_: None, never)
        self.assertEqual([path.name for path in self.first.iterdir()], ["my notes.txt"])

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_what_is_in_use_is_not_moved(self) -> None:
        self.fill(self.first)
        with hold_downloads("turbo"), self.assertRaisesRegex(DownloadError, "in use"):
            move_location(self.other, lambda *_: None, never)
        self.assertEqual(data_directory(), self.first)
        self.assertEqual(move_location(self.other, lambda *_: None, never), [])

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_a_model_taken_into_use_during_the_move_stays_for_who_uses_it(self) -> None:
        self.fill(self.first)
        held = hold_downloads("turbo")
        started = []

        def progress(done: int, total: int) -> None:
            if not started:
                started.append(held.__enter__())

        left = move_location(self.other, progress, never)
        self.addCleanup(held.__exit__, None, None, None)
        self.assertEqual(started, [self.first])
        self.assertTrue((self.first / "models" / "turbo" / "model.bin").is_file())
        self.assertEqual({file.parent.name for file in left}, {"turbo", "gpu"})
        self.assertEqual(installed_models()[0].path, self.other / "models" / "turbo")

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_a_model_moved_away_just_then_is_looked_for_again(self) -> None:
        self.fill(self.first)
        find, moves = downloads.downloads_in, []

        def moved_meanwhile(place: Path) -> list[Path]:
            files = find(place)
            if not moves:
                moves.append(1)
                move_location(self.other, lambda *_: None, never)
            return files

        with patch.object(downloads, "downloads_in", moved_meanwhile), \
                hold_downloads("turbo") as place:
            self.assertEqual(place, self.other)
            with self.assertRaises(PermissionError):
                (place / "models" / "turbo" / "model.bin").unlink()

    def test_copies_are_on_the_disk_before_the_originals_go(self) -> None:
        self.fill(self.first)
        with patch.object(downloads.os, "fsync", side_effect=OSError("unplugged")), \
                self.assertRaisesRegex(DownloadError, "stay in.*unplugged"):
            move_location(self.other, lambda *_: None, never)
        self.assertEqual((data_directory(), len(installed_models())), (self.first, 1))

    def test_a_move_that_stopped_half_way_leaves_no_model_that_looks_whole(self) -> None:
        self.fill(self.first)
        with self.assertRaises(DownloadCancelled):
            move_location(self.other, lambda *_: None,
                          lambda: (self.other / "models" / "turbo" / "config.json").is_file())
        change_location(self.other)
        self.assertEqual(installed_models(), [])

    def test_the_place_outlives_damage_to_the_other_settings(self) -> None:
        change_location(self.other)
        (self.base / "roaming" / "Slidelogue" / "app.json").write_text("", encoding="utf-8")
        remember_save_directory(self.base, picked=True)
        self.assertEqual(data_directory(), self.other)

    def test_settings_that_cannot_be_written_keep_what_they_were(self) -> None:
        change_location(self.other)
        file = self.base / "roaming" / "Slidelogue" / "downloads.json"
        with patch("slidelogue.settings.os.fsync", side_effect=OSError("full")):
            save_settings({"data_directory": "x"}, file)
        self.assertEqual(data_directory(), self.other)
        self.assertEqual([path.name for path in file.parent.iterdir()], ["downloads.json"])

    def test_nothing_is_forgotten_while_another_program_has_the_file(self) -> None:
        change_location(self.base / "E" / "Slidelogue")
        change_location(self.other)
        file = self.base / "roaming" / "Slidelogue" / "downloads.json"
        before = file.read_bytes()
        read = Path.read_text
        # Held for so many tries to read it, and free again after that.
        for tries in range(1, 25):
            left = tries

            def held(path: Path, *arguments, **options) -> str:
                nonlocal left
                if path == file and left:
                    left -= 1
                    raise PermissionError(13, "in use")
                return read(path, *arguments, **options)

            with patch.object(Path, "read_text", held), \
                    patch("slidelogue.settings.time.sleep"):
                record_place(self.other)
                forget_place(self.base / "F" / "Slidelogue")
                try:
                    remember_data_directory(self.other)
                except OSError:
                    pass  # told, as when it cannot be written
            self.assertEqual(file.read_bytes(), before, tries)

    def test_a_change_in_another_window_is_not_undone(self) -> None:
        change_location(self.other)
        new, third = self.base / "E" / "Slidelogue", self.base / "F" / "Slidelogue"
        third.mkdir(parents=True)
        stat, waiting = os.stat, [third]

        def slow(path, *arguments, **options):
            if waiting and path == waiting[0]:
                waiting.clear()
                change_location(new)  # while the disk is being looked at
            return stat(path, *arguments, **options)

        with patch("os.stat", slow):
            record_place(third)
        self.assertEqual(waiting, [])
        self.assertEqual(data_directory(), new)

    def test_move_replaces_a_wrong_copy_of_the_right_length(self) -> None:
        self.fill(self.first)
        self.fill(self.other)
        target = self.other / "programs" / downloads.DENO
        target.write_bytes(b"XX")
        move_location(self.other, lambda *_: None, never)
        self.assertEqual(target.read_bytes(), b"MZ")

    def test_moving_takes_everything_along_and_leaves_nothing(self) -> None:
        self.fill(self.first)
        seen = []
        move_location(self.other, lambda done, total: seen.append((done, total)), never)

        self.assertEqual(seen[-1], (downloaded_bytes(), downloaded_bytes()))
        self.assertEqual([model.path for model in installed_models()],
                         [self.other / "models" / "turbo"])
        self.assertEqual((self.other / "models" / "medium.partial" / "model.bin.part")
                         .read_bytes(), b"half")  # to be carried on with
        self.assertFalse(self.first.exists())

    @skipUnless(os.name != "nt", "Windows has no mark for programs that can run")
    def test_the_programs_can_still_run_where_they_went(self) -> None:
        self.fill(self.first)
        for name in (downloads.YT_DLP.name, downloads.DENO):
            (self.first / "programs" / name).chmod(0o755)
        move_location(self.other, lambda *_: None, never)
        for name in (downloads.YT_DLP.name, downloads.DENO):
            self.assertTrue(os.access(self.other / "programs" / name, os.X_OK), name)

    def test_what_is_not_the_apps_stays(self) -> None:
        self.fill(self.first)
        mine = self.first / "models" / "somebody elses" / "model.bin"
        mine.parent.mkdir()
        mine.write_bytes(b"mine")
        move_location(self.other, lambda *_: None, never)
        self.assertEqual(mine.read_bytes(), b"mine")
        self.assertFalse((self.first / "models" / "turbo").exists())
        self.assertFalse((self.other / "models" / "somebody elses").exists())

    def test_stopping_part_way_keeps_the_old_place_whole(self) -> None:
        self.fill(self.first)
        before = downloaded_bytes()
        asked = []
        with self.assertRaises(DownloadCancelled):
            move_location(self.other, lambda *_: None,
                          lambda: asked.append(1) or len(asked) > 2)
        self.assertEqual((data_directory(), downloaded_bytes()), (self.first, before))
        self.assertEqual(list(self.other.rglob("*.moving")), [])

        move_location(self.other, lambda *_: None, never)  # and it can be done again
        self.assertEqual((data_directory(), downloaded_bytes()), (self.other, before))

    def test_a_failing_disk_keeps_the_old_place_whole(self) -> None:
        self.fill(self.first)
        with patch.object(Path, "replace", side_effect=OSError("disk gone")), \
                self.assertRaisesRegex(DownloadError, "stay in"):
            move_location(self.other, lambda *_: None, never)
        self.assertEqual(data_directory(), self.first)
        self.assertEqual(len(installed_models()), 1)

    def test_a_full_disk_is_noticed_first(self) -> None:
        self.fill(self.first)
        with patch.object(downloads.shutil, "disk_usage",
                          return_value=type("Usage", (), {"free": 5})()), \
                self.assertRaisesRegex(DownloadError, "Not enough room"):
            move_location(self.other, lambda *_: None, never)
        self.assertEqual(data_directory(), self.first)

    def test_a_folder_that_cannot_be_used_is_refused(self) -> None:
        self.fill(self.first)
        blocker = self.base / "file"
        blocker.write_text("", encoding="utf-8")
        for place, said in ((blocker / "x", "Could not write"),
                            (self.first / "models" / "x", "somewhere else")):
            with self.assertRaisesRegex(DownloadError, said):
                change_location(place)
        self.assertEqual(data_directory(), self.first)


class DeleteTests(LocationTestCase):
    def test_only_what_was_asked_for_goes(self) -> None:
        self.fill(self.first)
        mine = self.first / "models" / "turbo" / "my notes.txt"
        mine.write_text("mine", encoding="utf-8")
        self.assertGreater(downloads.downloaded_size("models/turbo"), 0)
        downloads.delete_download("models/turbo")
        self.assertEqual(downloads.downloaded_size("models/turbo"), 0)
        self.assertEqual(installed_models(), [])
        self.assertTrue(mine.is_file())
        self.assertTrue((self.first / "gpu" / "cublas64_12.dll").is_file())

        # What is left of a download that was stopped.
        downloads.delete_download("models/medium")
        self.assertFalse((self.first / "models" / "medium.partial").exists())
        for folder in ("gpu", "programs"):
            downloads.delete_download(folder)
            self.assertFalse((self.first / folder).exists())

    @skipUnless(os.name == "nt", "only Windows keeps open files")
    def test_what_is_in_use_stays_whole(self) -> None:
        self.fill(self.first)
        with hold_downloads("turbo"), self.assertRaisesRegex(DownloadError, "in use"):
            downloads.delete_download("models/turbo")
        self.assertEqual(len(installed_models()), 1)


class InstalledTests(LocationTestCase):
    """Where the installed app keeps downloads if the user never said."""

    def setUp(self) -> None:
        super().setUp()
        self.app = self.base / "E" / "Slidelogue"
        self.install(self.app)

    def install(self, folder: Path) -> None:
        (folder / "_internal").mkdir(parents=True, exist_ok=True)
        (folder / "Slidelogue.exe").write_bytes(b"MZ")
        installed = patch.multiple(
            sys, create=True, frozen=True, executable=str(folder / "Slidelogue.exe"))
        installed.start()
        self.addCleanup(installed.stop)

    def download(self) -> None:
        """As a download does it, without the internet."""
        downloads._claim(data_directory())
        self.fill(data_directory())

    def test_beside_the_app_in_a_folder_called_models(self) -> None:
        self.assertEqual(downloads.models_directory(), self.app / "models")
        self.download()
        self.assertEqual([model.path for model in installed_models()],
                         [self.app / "models" / "turbo"])

    def test_downloads_a_run_from_the_source_kept_are_still_used(self) -> None:
        self.fill(self.first)
        (self.first / downloads.MARKER).touch()
        self.assertEqual(data_directory(), self.first)
        # Until they are moved, for which the folder of the app can be picked.
        move_location(location_for(self.app), lambda *_: None, never)
        self.assertEqual(data_directory(), self.app)
        self.assertEqual(len(installed_models()), 1)

    def test_stopping_their_move_to_the_app_leaves_them_in_use(self) -> None:
        self.fill(self.first)
        (self.first / downloads.MARKER).touch()
        with self.assertRaises(DownloadCancelled):
            move_location(self.app, lambda *_: None,
                          lambda: (self.app / "models" / "turbo" / "config.json").is_file())
        self.assertEqual(data_directory(), self.first)
        self.assertEqual(len(installed_models()), 1)

    def test_a_logs_folder_alone_does_not_make_it_the_place(self) -> None:
        (self.first / "logs").mkdir(parents=True)
        self.assertEqual(data_directory(), self.app)

    def test_those_kept_by_an_uninstall_are_found_from_another_folder(self) -> None:
        self.download()
        self.install(self.base / "F" / "Slidelogue")
        self.assertEqual(data_directory(), self.app)
        self.assertEqual(len(installed_models()), 1)

    def test_but_not_once_the_user_deleted_them(self) -> None:
        self.download()
        shutil.rmtree(self.app)
        new = self.base / "F" / "Slidelogue"
        self.install(new)
        self.assertEqual(data_directory(), new)

    def test_moving_them_away_leaves_the_app(self) -> None:
        self.download()
        move_location(self.other, lambda *_: None, never)
        self.assertEqual(sorted(entry.name for entry in self.app.iterdir()),
                         ["Slidelogue.exe", "_internal"])
        self.assertEqual(data_directory(), self.other)

    def test_the_folder_of_the_app_is_taken_as_it_is(self) -> None:
        change_location(self.other)
        for picked in (self.app, self.app / "models", self.app.parent):
            self.assertEqual(location_for(picked), self.app)
        # The folder the window shows, of a place used before.
        self.assertEqual(location_for(self.other / "models"), self.other)
        theirs = self.base / "other app" / "models"
        self.assertEqual(location_for(theirs), theirs / "Slidelogue")

    def test_a_folder_that_cannot_be_written_to_is_told_with_the_way_out(self) -> None:
        with patch.object(downloads, "_claim", side_effect=PermissionError(13, "denied")), \
                self.assertRaisesRegex(DownloadError, "denied.*Change…"):
            downloads._prepare(self.app / "models" / "turbo.partial", 1)
