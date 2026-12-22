# <img src="slidelogue/slidelogue.png" width="38" alt=""> Slidelogue

**Turn lecture videos into searchable notes, slide by slide.**

**Paste a YouTube video or playlist link**, or add recordings from your computer.
Slidelogue pairs each slide with what the lecturer said. Search a whole course
and jump to the moment a diagram was explained.

Whisper runs locally. No account or API key is needed for local recordings.

[![Download for Windows](docs/windows.svg)][windows] [![Download for Linux](docs/linux.svg)][linux]

[v0.1.2 release notes][release] · [Latest release](https://github.com/AndyLawQAQ0109/slidelogue/releases/latest) · [Install](#install) · [User guide](docs/USER_GUIDE.md)

**Preview the notes** · [PDF handout](docs/samples/pitch.notes.pdf) · [Markdown notes](docs/samples/pitch.notes.md)

![Slidelogue in dark mode. Paste a YouTube link, add an MP4 and an MP3, choose a model, then view the transcript, timed notes and slide PDF. Search across lectures and copy a flashcard prompt.](docs/demo.gif)

The demo uses a sample link, original slides and scripted captions. Queue
progress is simulated. The file preview shows the generated notes and PDF.
**Use with AI…** lets you copy a prompt for your own AI chat.

## What you get

**A PDF handout for every lecture.** Each slide, the time it was on screen, and
what was said while it was there. The text is selectable.

<img src="docs/samples/pdf-handout.png" width="560" alt="Two pages of a PDF handout. Each page shows a slide image with its time range, such as 00:14–00:29, and the timestamped words spoken during it.">

**One page for the whole course.** Search every lecture as you type, offline.
Click a time to open the video at that second.

![The course page in a browser. Lectures are listed on the left. A search for "pitch" finds 2 paragraphs, and the matching paragraph is highlighted under its slide.](docs/samples/course-search.png)

Both images use the Sound Lab sample with scripted captions.

## Your first lecture

1. Open **Download…** and get the **turbo** speech model (about 1.6 GB).
   For online videos, also get **Support for links**.
2. Add your lectures in the **Videos** box.
   - **YouTube and other sites** · Paste one video or playlist URL per line.
     For one lecture, use `https://www.youtube.com/watch?v=VIDEO_ID`.
     For the whole playlist, use `https://www.youtube.com/playlist?list=PLAYLIST_ID`.
   - **Local recordings** · Choose **Add files…** or **Add folder…**.
3. Turn on **Save slide images** and **Save notes as PDF**, then press **Start**.
4. Choose **Open folder** for the PDF, Markdown, transcript and subtitles,
   or **Course notes** to search across lectures.

Your recordings and transcripts stay local. The app checks GitHub for updates at startup.
[What connects to the internet?](docs/PRIVACY.md)

Links also work with Bilibili, Vimeo and other sites supported by yt-dlp.
Use links only when the site and rights holder allow downloading and automated access.
[Videos and playlists](docs/USER_GUIDE.md#queueing-several-videos) · [Responsible use](docs/USER_GUIDE.md#responsible-use) · [Signing in](docs/SIGN_IN.md)

## Install

Check your download against [SHA256SUMS][checksums] from the [same release][release].
Stop if the hashes differ. A matching checksum alone cannot verify the publisher’s identity.

### Windows

Windows 11 or Windows 10 22H2, 64-bit. [Download the installer][windows].
In PowerShell, run `Get-FileHash .\Slidelogue-0.1.2-setup.exe` in the download folder.

The installer is unsigned. If SmartScreen says “Windows protected your PC”,
**More info** shows the publisher and may offer **Run anyway**. Proceed only
if you trust the source and checked the file. If Smart App Control or an
administrator blocks installation, keep those protections enabled.

### Linux

[Download the x86-64 archive][linux] and [SHA256SUMS][checksums] to the same folder.
Use Ubuntu 22.04+, Debian 12+ or Fedora 36+ with a desktop and system OpenMP
(`libgomp1` on Ubuntu and Debian, `libgomp` on Fedora).

Run `sha256sum --ignore-missing --check SHA256SUMS`. Once the Linux archive
reports **OK**, unpack it in your home folder and start the app.

```sh
tar -xzf Slidelogue-0.1.2-linux-x86_64.tar.gz
Slidelogue/Slidelogue
```

Run `Slidelogue/install.sh` to add a menu entry. [Linux setup and removal](docs/USER_GUIDE.md#on-linux)

## Known limitations

- Moving highlights can produce extra slides. Slow fades and tiny edits can
  cause Slidelogue to miss a slide.
- PDF export needs Edge or Chrome on Windows, or Chrome, Edge or Chromium
  installed outside Flatpak on Linux. GPU transcription requires NVIDIA on Windows.

[More limitations](docs/USER_GUIDE.md#known-limitations) · [Report a bug](https://github.com/AndyLawQAQ0109/slidelogue/issues/new/choose) · [Report a security issue privately](SECURITY.md)

## Run from source

### Requirements

Python 3.10+, FFmpeg on PATH, Tk and the packages in [requirements.txt](requirements.txt).
For YouTube links, install Deno, Node.js 22+ or Bun.
[Set up a development environment](docs/DEVELOPMENT.md#run-from-source)

### Building the installer

[Get FFmpeg and build the app](docs/DEVELOPMENT.md#building-the-installer) ·
[Tests](docs/DEVELOPMENT.md#tests) · [Contributing](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md)

[Apache 2.0](LICENSE) · [Authors](AUTHORS) · [Third-party software](docs/DEVELOPMENT.md#built-with)

[release]: https://github.com/AndyLawQAQ0109/slidelogue/releases/tag/v0.1.2
[windows]: https://github.com/AndyLawQAQ0109/slidelogue/releases/download/v0.1.2/Slidelogue-0.1.2-setup.exe
[linux]: https://github.com/AndyLawQAQ0109/slidelogue/releases/download/v0.1.2/Slidelogue-0.1.2-linux-x86_64.tar.gz
[checksums]: https://github.com/AndyLawQAQ0109/slidelogue/releases/download/v0.1.2/SHA256SUMS
