# Security

## Reporting a problem

Please do not open a public issue for something that could harm users. Report it
privately instead: on the repository's **Security** tab, press **Report a
vulnerability**, or use
[this link](https://github.com/AndyLawQAQ0109/slidelogue/security/advisories/new). Only you
and the maintainers can read it.

Say what can happen, how to make it happen, and which version and system you used. Do
not include real cookies, not even your own.

Slidelogue is looked after in spare time, so an answer can take some days. Once a fix is
released, the report is published, with your name if you like.

## Which versions are looked after

Only the [latest release](https://github.com/AndyLawQAQ0109/slidelogue/releases/latest).
Fixes come as a new version, which the app tells its users about.

## What matters most here

- **Cookies.** For videos that need signing in, the app keeps a cookies file on the
  computer, and that file is a login. Anything that shows it to others, writes it to a
  log or sends it to a site it does not belong to is serious.
- **Downloads.** The app fetches speech models, graphics card support, yt-dlp and Deno,
  and runs some of them. A way to make it accept something else is serious.
- **Files.** Links, titles and recordings come from strangers. None of them should be
  able to write outside the folder that was chosen, or run anything.

A problem in yt-dlp, Deno or FFmpeg itself is best reported to that project. If it
reaches Slidelogue's users, please tell us as well.
