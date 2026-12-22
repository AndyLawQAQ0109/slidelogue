# Changelog

<!-- One line per paragraph: in a release, GitHub shows every line break as one. -->

What is new in each version, newest first. The part for a version is also the text of its [release](https://github.com/AndyLawQAQ0109/slidelogue/releases).

## 0.1.2

Slidelogue can now update itself, on Windows and on Linux, once you say so.

**What is new**

- When there is a newer version, the button at the top of the window opens a small window instead of the download page. **Download** gets the new version from GitHub and checks it against the checksum of the release. **Install** puts it in place. Nothing is downloaded or installed until you ask for it.
- On Windows, **Install** closes the app and opens the installer.
- On Linux, **Install** first tries whether the new version runs on your system. Then it replaces the app and opens the new version. If anything fails, you keep the version you have.
- **Install** waits until the queue has ended. Models, settings, cookies and logs stay.

**Updating from 0.1.1**

Version 0.1.1 cannot do this yet, so this once, download the new version below. On Windows, run the installer over the old version. On Linux, close the app and unpack the new version over the old folder.

**Which file to download**

- **Windows 10 and 11**: `Slidelogue-0.1.2-setup.exe`
- **Linux** (Ubuntu 22.04, Debian 12, Fedora 36 or later): `Slidelogue-0.1.2-linux-x86_64.tar.gz`
- `SHA256SUMS` lists the SHA-256 checksums of the downloads.
- `ffmpeg-sources.tar` is only the source code of the FFmpeg inside. You do not need it.

How to [install it](https://github.com/AndyLawQAQ0109/slidelogue#install) is in the README. The Windows installer is still unsigned, so Windows may warn about it.

## 0.1.1

The first public release. Slidelogue turns lecture videos into their slides, each with what was said on it, on your own computer.

**What it does**

- Saves an image of every slide. One that builds up line by line is saved once, complete.
- Transcribes the speech with Whisper, in the language it hears or the one you pick.
- Puts the two together in a PDF and a Markdown handout, with the transcript as `.txt` and `.srt`.
- Makes one searchable page for a whole course, which works offline.
- Takes recordings on your computer, and links to YouTube, Bilibili, Vimeo and many other sites. Playlists and folders are worked through in order, and a run that was stopped carries on where it left off.

**Privacy and reliability**

- New logs mask links, common credential headers and absolute paths. Review excerpts before sharing them. Pasted cookies and logs stay outside the source folder.
- Downloads verify cached files before reuse. Moving downloads checks that existing copies match before discarding the originals.
- A failed audio decode stops that recording even if some audio was read. A later run can retry it.
- Uninstalling with data removal also clears the app's error log.

**Which file to download**

- **Windows 10 and 11**: `Slidelogue-0.1.1-setup.exe`
- **Linux** (Ubuntu 22.04, Debian 12, Fedora 36 or later): `Slidelogue-0.1.1-linux-x86_64.tar.gz`
- `SHA256SUMS` lists the SHA-256 checksums of the downloads.
- `ffmpeg-sources.tar` is only the source code of the FFmpeg inside. You do not need it.

How to [install it](https://github.com/AndyLawQAQ0109/slidelogue#install) is in the README. The app then downloads a speech model, 1.6 GB for the default one.

**Good to know**

- The Windows installer is unsigned. See the [Windows instructions](https://github.com/AndyLawQAQ0109/slidelogue#windows) for SmartScreen messages. Keep security protections enabled.
- For links, use **Download…** → **Support for links** in the installed app, even if yt-dlp is already on PATH.
- Linux requires the system OpenMP runtime (`libgomp1` on Ubuntu and Debian, `libgomp` on Fedora).
- Use links only when the site and rights holder allow downloading. Signing in does not grant download permission.
- An NVIDIA card makes transcribing much faster, on Windows only.
- Some videos still give too many slides or too few: see the [known limitations](https://github.com/AndyLawQAQ0109/slidelogue#known-limitations).

Your recordings are never uploaded. The [privacy policy](https://github.com/AndyLawQAQ0109/slidelogue/blob/main/docs/PRIVACY.md) lists everything the app uses the internet for.
