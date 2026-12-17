"""Whether a newer version of the app has been released.

Asks GitHub for the number of the latest release, and sends nothing about the user
or their computer, not even which version they have. docs/PRIVACY.md says so too:
change them together.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.request

from . import APP_NAME, __version__

_REPOSITORY = "AndyLawQAQ0109/slidelogue"
_LATEST = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
# Opened rather than the address in GitHub's answer: what is opened stays ours to say.
DOWNLOAD_PAGE = f"https://github.com/{_REPOSITORY}/releases/latest"

_TIMEOUT_SECONDS = 10
_MOST_BYTES = 1024 * 1024  # the answer holds the release notes as well
_VERSION = re.compile(r"v?(\d{1,6}(?:\.\d{1,6}){1,3})")


def newer_version() -> str | None:
    """The number of the latest release if it is newer than this one, else None.

    Also None when that cannot be found out: offline, say, or GitHub is blocked or
    has had too many questions from this address. It is asked again at the next start.
    """
    request = urllib.request.Request(_LATEST, headers={
        # GitHub wants a name. Without the version, which would tell it who has which.
        "User-Agent": APP_NAME, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as reply:
            release = json.loads(reply.read(_MOST_BYTES))
    except (OSError, http.client.HTTPException, ValueError):
        return None
    tag = release.get("tag_name") if isinstance(release, dict) else None
    found = _VERSION.fullmatch(tag) if isinstance(tag, str) else None
    if found is None or _numbers(found[1]) <= _numbers(__version__):
        return None
    return found[1]


def _numbers(version: str) -> tuple[int, ...]:
    """For comparing: 0.10 is newer than 0.9, and 1.0 the same as 1.0.0."""
    numbers = [int(part) for part in version.split(".")]
    return tuple(numbers + [0] * (4 - len(numbers)))
