"""Downloads, against a small web server on this computer."""

import hashlib
import http.server
import os
import threading
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from small_models import SIZE, put_model, use_small_models
from slidelogue import downloads
from slidelogue.downloads import (
    MODELS,
    DownloadCancelled,
    DownloadError,
    InstalledModel,
    Model,
    RemoteFile,
    fetch,
    gpu_support_installed,
    install_gpu_support,
    install_link_programs,
    install_model,
    installed_models,
)

CONTENT = bytes(range(256)) * 40


def never() -> bool:
    return False


class _Server(http.server.BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}
    ranges: list[str] = []
    drop_after: list[int] = []  # for each request in turn, close after this many bytes
    understands_ranges = True

    def do_GET(self) -> None:
        body = self.files.get(self.path)
        asked = self.headers.get("Range", "bytes=0-")
        self.ranges.append(asked)
        if body is None:
            self.send_error(404)
            return
        start = int(asked.removeprefix("bytes=").rstrip("-")) if self.understands_ranges else 0
        self.send_response(206 if self.understands_ranges else 200)
        self.send_header("Content-Length", str(len(body) - start))
        self.end_headers()
        rest = body[start:]
        self.wfile.write(rest[:self.drop_after.pop(0)] if self.drop_after else rest)

    def log_message(self, *args) -> None:
        pass


class DownloadTestCase(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        _Server.files, _Server.ranges, _Server.drop_after = {"/f": CONTENT}, [], []
        _Server.understands_ranges = True
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.address = f"http://127.0.0.1:{server.server_port}"
        for patcher in (
            patch.dict("os.environ", {
                "APPDATA": str(self.base / "settings"), "SLIDELOGUE_DATA": str(self.base / "data")}),
            patch.object(downloads, "_PAUSE_SECONDS", 0),
            patch.object(downloads, "_CHUNK", 1000),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def remote(self, name: str = "f", content: bytes = CONTENT) -> RemoteFile:
        _Server.files[f"/{name}"] = content
        return RemoteFile(name, f"{self.address}/{name}", len(content),
                          hashlib.sha256(content).hexdigest())


class FetchTests(DownloadTestCase):
    def test_a_file_arrives_whole(self) -> None:
        seen = []
        fetch(self.remote(), self.base / "f", lambda done, total: seen.append((done, total)),
              never)
        self.assertEqual((self.base / "f").read_bytes(), CONTENT)
        self.assertEqual(seen[-1], (len(CONTENT), len(CONTENT)))
        self.assertFalse((self.base / "f.part").exists())

    def test_stopping_keeps_what_was_fetched_and_the_next_try_carries_on(self) -> None:
        done = [0]
        with self.assertRaises(DownloadCancelled):
            fetch(self.remote(), self.base / "f",
                  lambda now, total: done.__setitem__(0, now), lambda: done[0] >= 3000)
        self.assertFalse((self.base / "f").exists())

        fetch(self.remote(), self.base / "f", lambda *_: None, never)

        self.assertEqual((self.base / "f").read_bytes(), CONTENT)
        self.assertEqual(_Server.ranges, ["bytes=0-", "bytes=3000-"])

    def test_a_valid_cache_hit_needs_no_network(self) -> None:
        target = self.base / "f"
        target.write_bytes(CONTENT)
        fetch(self.remote(), target, lambda *_: None, never)
        self.assertEqual(_Server.ranges, [])

    def test_same_length_corrupt_cache_is_replaced_from_verified_download(self) -> None:
        target = self.base / "f"
        target.write_bytes(b"x" * len(CONTENT))
        fetch(self.remote(), target, lambda *_: None, never)
        self.assertEqual(target.read_bytes(), CONTENT)
        self.assertEqual(_Server.ranges, ["bytes=0-"])

    def test_stopping_verification_preserves_the_cache(self) -> None:
        target = self.base / "f"
        target.write_bytes(CONTENT)
        with self.assertRaises(DownloadCancelled):
            fetch(self.remote(), target, lambda *_: None, lambda: True)
        self.assertEqual(target.read_bytes(), CONTENT)
        self.assertEqual(_Server.ranges, [])

    def test_a_dropped_connection_is_picked_up_by_itself(self) -> None:
        _Server.drop_after = [2500, 1000]
        fetch(self.remote(), self.base / "f", lambda *_: None, never)
        self.assertEqual((self.base / "f").read_bytes(), CONTENT)
        self.assertEqual(len(_Server.ranges), 3)

    def test_a_server_that_starts_over_does_not_spoil_the_file(self) -> None:
        _Server.understands_ranges = False
        (self.base / "f.part").write_bytes(CONTENT[:4000])
        fetch(self.remote(), self.base / "f", lambda *_: None, never)
        self.assertEqual((self.base / "f").read_bytes(), CONTENT)

    def test_a_changed_file_is_refused_and_not_kept(self) -> None:
        file = self.remote()
        _Server.files["/f"] = CONTENT[:-1] + b"!"
        with self.assertRaisesRegex(DownloadError, "damaged"):
            fetch(file, self.base / "f", lambda *_: None, never)
        self.assertEqual(list(self.base.glob("f*")), [])

    def test_a_leftover_longer_than_the_file_starts_again(self) -> None:
        (self.base / "f.part").write_bytes(CONTENT * 2)
        with self.assertRaisesRegex(DownloadError, "damaged"):
            fetch(self.remote(), self.base / "f", lambda *_: None, never)
        fetch(self.remote(), self.base / "f", lambda *_: None, never)
        self.assertEqual((self.base / "f").read_bytes(), CONTENT)

    def test_no_connection_gives_up_with_advice(self) -> None:
        file = RemoteFile("x", f"{self.address}/missing", 10, "")
        with self.assertRaisesRegex(DownloadError, "Check the internet"):
            fetch(file, self.base / "x", lambda *_: None, never)


class InstallTests(DownloadTestCase):
    def test_a_model_is_only_there_once_all_of_it_is(self) -> None:
        model = Model("turbo", "", (self.remote("config.json", b"{}"),
                                    self.remote("model.bin")))
        offered = patch.object(downloads, "MODELS", (model,))
        offered.start()
        self.addCleanup(offered.stop)
        _Server.files.pop("/model.bin")
        with self.assertRaises(DownloadError):
            install_model(model, lambda *_: None, never)
        self.assertEqual(installed_models(), [])

        _Server.files["/model.bin"] = CONTENT
        seen = []
        install_model(model, lambda done, total: seen.append((done, total)), never)

        self.assertEqual([found.name for found in installed_models()], ["turbo"])
        self.assertEqual(seen[-1], (model.size, model.size))
        self.assertEqual([path.name for path in (self.base / "data" / "models").iterdir()],
                         ["turbo"])

    def test_graphics_card_support_is_unpacked_with_its_licence_only(self) -> None:
        package = self.base / "package.whl"
        with zipfile.ZipFile(package, "w") as archive:
            for name in ("nvidia/cublas/bin/cublas64_12.dll",
                         "nvidia/cublas/bin/cublasLt64_12.dll",
                         "nvidia/cublas/bin/nvblas64_12.dll",
                         "nvidia_cublas.dist-info/licenses/License.txt"):
                archive.writestr(name, name)
        with patch.object(downloads, "GPU_PACKAGE",
                          self.remote("package.whl", package.read_bytes())):
            self.assertFalse(gpu_support_installed())
            install_gpu_support(lambda *_: None, never)

        self.assertTrue(gpu_support_installed())
        data = self.base / "data"
        self.assertEqual(sorted(path.name for path in (data / "gpu").iterdir()),
                         ["License.txt", "cublas64_12.dll", "cublasLt64_12.dll"])
        self.assertEqual(sorted(path.name for path in data.iterdir()), [".slidelogue", "gpu"])

    def test_a_folder_of_that_name_keeps_what_the_user_has_in_it(self) -> None:
        # SLIDELOGUE_DATA can point at a folder with a "models" or "gpu" already.
        mine = self.base / "data" / "models" / "turbo" / "my notes.txt"
        mine.parent.mkdir(parents=True)
        mine.write_text("mine", encoding="utf-8")
        (mine.parent / "model.bin").write_bytes(b"damaged")
        install_model(Model("turbo", "", (self.remote("model.bin"),)), lambda *_: None, never)
        self.assertEqual(mine.read_text(encoding="utf-8"), "mine")
        self.assertEqual((mine.parent / "model.bin").read_bytes(), CONTENT)
        self.assertFalse((mine.parents[1] / "turbo.partial").exists())

    def test_the_programs_for_links_are_set_up_without_replacing_a_newer_one(self) -> None:
        package = self.base / "deno.zip"
        yt_dlp, deno = downloads.YT_DLP.name, downloads.DENO
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(deno, b"deno")
        folder = self.base / "data" / "programs"
        with patch.object(downloads, "YT_DLP", self.remote(yt_dlp, b"first")), \
                patch.object(downloads, "DENO_PACKAGE",
                             self.remote("deno.zip", package.read_bytes())):
            install_link_programs(lambda *_: None, never)
            self.assertEqual((folder / yt_dlp).read_bytes(), b"first")
            self.assertEqual((folder / deno).read_bytes(), b"deno")
            if os.name != "nt":
                for program in (yt_dlp, deno):
                    self.assertTrue(os.access(folder / program, os.X_OK), program)

            (folder / yt_dlp).write_bytes(b"updated itself")
            (folder / deno).unlink()
            install_link_programs(lambda *_: None, never)

        self.assertEqual((folder / yt_dlp).read_bytes(), b"updated itself")
        self.assertTrue((folder / deno).is_file())
        self.assertEqual(sorted(path.name for path in (self.base / "data").iterdir()),
                         [".slidelogue", "programs"])

    def test_a_full_disk_is_noticed_before_downloading(self) -> None:
        with patch.object(downloads.shutil, "disk_usage",
                          return_value=type("Usage", (), {"free": 5})()), \
                self.assertRaisesRegex(DownloadError, "Not enough room"):
            install_model(MODELS[0], lambda *_: None, never)
        self.assertEqual(_Server.ranges, [])


class InstalledModelTests(TestCase):
    def test_reports_only_models_present_on_disk_best_first(self) -> None:
        use_small_models(self)
        with TemporaryDirectory() as directory:
            for name in ("medium", "turbo"):
                put_model(Path(directory), name)
            for name in ("unknown", "small.partial"):
                (Path(directory) / "models" / name).mkdir()
                (Path(directory) / "models" / name / "model.bin").write_bytes(b"x" * SIZE)
            found = installed_models(Path(directory) / "models")
        self.assertEqual([model.name for model in found], ["turbo", "medium"])
        self.assertEqual(found[0].size_bytes, SIZE * len(MODELS[0].files))

    def test_a_model_with_a_file_missing_or_cut_short_is_not_there(self) -> None:
        use_small_models(self)
        with TemporaryDirectory() as directory:
            (put_model(Path(directory), "turbo") / "tokenizer.json").unlink()
            (put_model(Path(directory), "medium") / "model.bin").write_bytes(b"x")
            self.assertEqual(installed_models(Path(directory) / "models"), [])

    def test_missing_directory_reports_nothing(self) -> None:
        self.assertEqual(installed_models(Path("C:/no/such/place")), [])

    def test_label_shows_size_in_gigabytes(self) -> None:
        model = InstalledModel(name="medium", path=Path("medium"), size_bytes=1_528_008_539)
        self.assertEqual(model.label, "medium (1.4 GB)")

    def test_every_model_on_offer_is_pinned_and_complete(self) -> None:
        for model in MODELS:
            names = {file.name for file in model.files}
            self.assertLessEqual({"config.json", "tokenizer.json", "model.bin"}, names)
            for file in model.files:
                self.assertRegex(file.url, r"/resolve/[0-9a-f]{40}/")
                self.assertRegex(file.sha256, r"^[0-9a-f]{64}$")
