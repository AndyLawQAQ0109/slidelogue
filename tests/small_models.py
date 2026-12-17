"""Speech models of a few bytes, in place of the real ones of gigabytes."""

from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from slidelogue import downloads

SIZE = 10  # of every file


def use_small_models(test: TestCase) -> None:
    models = tuple(
        replace(model, files=tuple(replace(file, size=SIZE) for file in model.files))
        for model in downloads.MODELS)
    patcher = patch.object(downloads, "MODELS", models)
    patcher.start()
    test.addCleanup(patcher.stop)


def put_model(place: Path, name: str) -> Path:
    """All of a model, in the folder where downloads are kept."""
    folder = place / "models" / name
    folder.mkdir(parents=True, exist_ok=True)
    for file in next(model for model in downloads.MODELS if model.name == name).files:
        (folder / file.name).write_bytes(b"x" * file.size)
    return folder
