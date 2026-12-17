"""Turn a Cookie request header copied from Chrome DevTools into cookies.txt.

The app's "Paste cookies…" button does the same thing without a terminal; this
is for using the cookies with yt-dlp by hand. See docs/SIGN_IN.md.

1. In Chrome, open youtube.com signed in with the member account.
2. F12 -> Network -> click the `log_event?alt=json` request (its :authority is
   www.youtube.com) -> Headers -> Request Headers -> right-click `cookie`
   -> Copy value.
3. Paste it into a text file, e.g. cookie_header.txt, and run:

       python tools/cookies_from_header.py cookie_header.txt youtube_cookies.txt

4. Delete cookie_header.txt.

Both files are a login: anyone holding them is signed in as you.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Run as a plain script, so the package next door is not importable by default.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from slidelogue.pipeline import header_to_netscape  # noqa: E402
from slidelogue.settings import write_private  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    source, target = Path(argv[1]), Path(argv[2])
    try:
        output = header_to_netscape(source.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        print(f"Error: {error}")
        return 1
    write_private(target, output)
    count = output.count("\n") - 1
    print(f"Wrote {count} cookies to {target}. Now delete {source}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
