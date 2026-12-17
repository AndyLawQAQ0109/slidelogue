"""The changelog, which the text of each release is taken from."""

import re
from pathlib import Path
from unittest import TestCase

from slidelogue import __version__

_CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"


class ChangelogTests(TestCase):
    def test_it_describes_this_version(self) -> None:
        # The "Build installer" workflow looks for exactly this heading.
        parts = re.split(r"^## (.*)\n", _CHANGELOG.read_text(encoding="utf-8"), flags=re.M)
        described = dict(zip(parts[1::2], parts[2::2]))
        self.assertTrue(described.get(__version__, "").strip(),
                        f"CHANGELOG.md says nothing under '## {__version__}'.")
