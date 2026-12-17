"""The folder and the name of a video, as yt-dlp itself reads them from --output."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from yt_dlp import YoutubeDL

from slidelogue.pipeline import PipelineOptions, build_download_command

VIDEO = {"id": "abc123", "title": "Another title", "ext": "mp4"}
NAMES = (
    "My lesson",
    "Why %USERNAME% matters",  # a variable, on Windows
    "Cost is $HOME now",
    "${HOME} x",
    "A %(id)s B",  # a field of yt-dlp's
    "50% off",
    "100%",
    "100%% sure",
    "$",
    "$$ and $1",
    "%$HOME%",
    "100%$",
    "$ 100%%",
    "Don't pay $HOME 100%",  # Windows leaves what is between quotes alone
)


class TemplateNameTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        variables = patch.dict(os.environ, {"USERNAME": "someone", "HOME": "elsewhere"})
        variables.start()
        self.addCleanup(variables.stop)

    def saved_as(self, folder: Path, name: str) -> Path:
        """Where yt-dlp would save the video."""
        command = build_download_command(
            PipelineOptions(url="https://youtu.be/abc", filename=name, save_directory=folder))
        template = command[command.index("--output") + 1]
        with YoutubeDL({"outtmpl": {"default": template}, "quiet": True}) as downloader:
            return Path(downloader.prepare_filename(VIDEO))

    def test_a_name_is_taken_as_it_is(self) -> None:
        for name in NAMES:
            with self.subTest(name=name):
                self.assertEqual(self.saved_as(self.base, name), self.base / name / f"{name}.mp4")

    def test_so_is_the_folder_the_user_chose(self) -> None:
        for name in NAMES:
            with self.subTest(name=name):
                self.assertEqual(self.saved_as(self.base / name, "Talk"),
                                 self.base / name / "Talk" / "Talk.mp4")
