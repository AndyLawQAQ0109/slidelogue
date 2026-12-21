# Slidelogue

**Turn lecture videos into their slides, each with what was said on it.**

Slidelogue is an app for Windows and Linux that watches a lecture for you. It saves an image of every
slide, transcribes the speech, and puts the two together: each slide, followed by the
words spoken while it was on screen. Everything is done on your own computer.

Read the lecture instead of sitting through it, search a whole course at once, or
give the handout to Claude, ChatGPT or NotebookLM and ask about it.

![A folder of three lectures is added and started; then the notes for the whole course
show each slide with what was said on it, and a search finds a phrase in two
lectures](docs/demo.gif)

## What you get

For every lecture:

- **A PDF handout**: each slide with its words and their times. The text is
  selectable, so an AI model reads the words as well as the slides.
- **The same handout in Markdown**, with the slide images beside it, for Obsidian or
  any Markdown viewer.
- **The transcript** as plain text, and as `.srt` subtitles for a video player.

And for the whole course, **one searchable page** that works offline. Click a time to
open the video at that second.

In the Markdown handout, a slide looks like this:

```markdown
## Slide 2 · 00:09–00:18

![Slide 2](frames/02%2000m09s-00m18s.jpg)

`00:09` When supply rises and demand stays the same, the price usually falls.
```

## Why use it

- **Slides and speech together.** A slide that builds up line by line is saved once,
  complete. A webcam picture in the corner does not count as a new slide.
- **Whole courses at once.** Add a folder of recordings, or a playlist, and leave it
  running. If it stops, start it again and it carries on where it left off.
- **Private.** Your recordings and transcripts are never uploaded. There is no
  account and no API key. The internet is used only for the links you add, for what
  the app downloads to work (speech models, graphics card support and the programs
  that fetch links), and to ask GitHub at each start whether there is a newer
  version. The [privacy policy](docs/PRIVACY.md) has the details.
- **Fast with a graphics card, fine without one.** With the default model, an hour of
  audio takes a few minutes on a recent NVIDIA card, and well under an hour on a
  desktop processor without one.
- **Any language Whisper knows.** The language is detected for you, or you can pick
  it.

## Install

### Windows

Slidelogue runs on 64-bit Windows 11, and Windows 10 version 22H2.

1. Download `Slidelogue-<version>-setup.exe` from the [latest release](../../releases/latest).
2. Compare the installer’s SHA-256 with its entry in `SHA256SUMS` from the same release.
   In PowerShell, run `Get-FileHash .\Slidelogue-<version>-setup.exe` with the actual file name.
   Stop if the hashes differ. A matching checksum alone cannot verify the publisher's identity.
3. The installer is unsigned. If Microsoft Defender SmartScreen says “Windows
   protected your PC”, **More info** shows the file name and publisher. Windows
   may also offer **Run anyway**. Only proceed if you trust the source and have
   checked the download. If Smart App Control or an administrator blocks installation,
   keep those protections enabled. Slidelogue installs for your account without
   administrator access or a separate Python installation.

The installer is about 47 MB. The app downloads the rest when you first ask for it: a
speech model (`turbo` is 1.6 GB), support for an NVIDIA card (0.6 GB), and the programs
that fetch videos from links.

When there is a newer version, a button at the top of the window says so and opens its
download page. Install it over the old one: your models and settings stay.

### Linux

Slidelogue runs on 64-bit Linux with a desktop, from Ubuntu 22.04, Debian 12 or Fedora 36
on. It needs the system OpenMP runtime (`libgomp1` on Ubuntu and Debian, `libgomp`
on Fedora) and no separate Python installation. PDF export requires Chrome, Edge
or Chromium installed outside Flatpak. Other features work without a browser.

1. Download `Slidelogue-<version>-linux-x86_64.tar.gz` from the
   [latest release](../../releases/latest).
2. Download `SHA256SUMS` from the same release and check the archive with
   `sha256sum --ignore-missing --check SHA256SUMS`. Confirm it reports **OK** for the
   Linux archive before unpacking it in your home folder and starting the app.

   ```sh
   tar -xzf Slidelogue-*-linux-x86_64.tar.gz
   Slidelogue/Slidelogue
   ```

3. To add the app to the applications menu, run `Slidelogue/install.sh`. It checks
   the runtime before adding the launcher. If `libgomp.so.1` is missing, install
   `libgomp1` (Ubuntu or Debian) or `libgomp` (Fedora) with your package manager
   and retry. Run the script again if you move the folder.

The downloads go into that folder too. For a newer version, unpack it over the old
folder: your models and settings stay. To remove the app, run
`Slidelogue/install.sh --remove`, which also offers to delete the downloads, settings and
logs, then delete the folder.

## Get started

1. Open **Slidelogue** from the Start menu, or on Linux from the applications menu.
2. Press **Download…** beside **Whisper model** and get `turbo`, the default. With an
   NVIDIA card, tick its support in the same window too.
3. Add recordings with **Add files…** or **Add folder…**, or paste links, one per
   line.
4. Choose where to save, then press **Start**.

Links can be to YouTube, Bilibili, Vimeo and the many other sites that
[yt-dlp](https://github.com/yt-dlp/yt-dlp) supports.

**Use with AI…** in the window has ready-made prompts for study notes, summaries,
flashcards and practice quizzes, to paste next to the PDF in the AI app you already
use.

The [user guide](docs/USER_GUIDE.md) covers everything else: queues and playlists,
videos that need signing in, teachers who stand in front of the slides, choosing a
model, and where files are kept.

## Known limitations

Slides are found by comparing pictures, and some videos fool it:

- **Spreadsheets and tables with a moving highlight**: each newly selected row is
  saved as another slide.
- **Videos inside a slide**: a large video saves a picture each time its shot
  changes, and one that pauses for a few seconds can add one more.
- **Slow fades**: when every slide fades in and out over 3 seconds or more and stays
  still for only about 3, about half the slides are missed. 5 seconds still is fine.
- **Tiny changes**: two slides that differ only by a stroke of one small letter, such as
  c and e in 20-point type, can be saved as one.
- **Presenter in front of the slides** is for a teacher standing before the slides.
  On videos with a webcam picture in a corner, or that cut to a full-screen speaker,
  leave it off: it can drop parts of slides that build up step by step.

And elsewhere:

- Graphics card support needs an NVIDIA card, and Windows: on Linux, and with other
  cards, the processor transcribes.
- On Linux, moving the downloads while a video is transcribed is not stopped as it is on
  Windows. Wait for the run to end first.
- Bilibili sometimes refuses a download (HTTP 403). The app says so; yt-dlp on its
  own is refused too.

Something else wrong? Please [open an issue](../../issues/new/choose) with the
relevant error lines. **Review them first.** Remove private titles, links, paths,
tokens and cookies. Never post an entire log or a sign-in file. The Activity log names
the run log in `%LOCALAPPDATA%\Slidelogue\logs` on Windows or
`~/.local/share/Slidelogue/logs` on Linux. Unexpected errors go to `errors.log` there.

## Run from source

Install what the app needs, as in [Requirements](#requirements), then double-click
`Slidelogue.bat`, or run this in the project folder:

```powershell
.venv\Scripts\python app.py
```

On Linux, run `.venv/bin/python app.py`.

### Requirements

To run the app from its source:

- Python 3.10+
- `yt-dlp` at the version required by [requirements.txt](requirements.txt) or newer
- `faster-whisper`, which runs the Whisper models without PyTorch
- FFmpeg available on `PATH`
- A JavaScript runtime: Deno, Node.js 22 or newer, or Bun. YouTube hides its streams behind a
  JavaScript challenge that yt-dlp solves with one; without it every video fails
  with "Requested format is not available". yt-dlp only looks for Deno by itself,
  so the app passes `--js-runtimes node` (or `bun`) when that is what is installed.
  Keep yt-dlp current too (`.venv\Scripts\python -m pip install -U "yt-dlp[default]"`):
  YouTube changes often, and an old version fails with errors such as "The page
  needs to be reloaded".
- `sv-ttk` for the Windows 11 look (optional: without it the app runs on the stock
  theme and suggests installing it)
- On Linux, Tk for Python, such as Ubuntu's `python3-tk`. Python's standalone builds,
  such as those uv installs, come with a Tk that cannot show the system's fonts.

Install the Python packages into a virtual environment of their own, in the
project folder, so they cannot change the Python packages other programs on the
computer use:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

The app then uses everything in `.venv`, its `yt-dlp` included; there is no need to
activate it. Plain `python` and `pip` belong to the Python of the whole computer, and
change nothing for the app. Without a `.venv`, `Slidelogue.bat` starts the app
with that one instead.

After moving or renaming the project folder, delete `.venv` and make it again: the
programs in it, such as `yt-dlp`, remember where they were.

FFmpeg is installed separately. Confirm setup with:

```powershell
.venv\Scripts\python -m yt_dlp --version
ffmpeg -version
```

## Building the installer

`python installer/build.py` makes `dist/Slidelogue-<version>-setup.exe`. It installs for
the current user, needs no administrator and no Python, and brings its own FFmpeg. The
installed app gets the rest from **Download…** when it is wanted: a speech model,
support for an NVIDIA card and, for links, yt-dlp and Deno.

Run on Linux, it makes `dist/Slidelogue-<version>-linux-x86_64.tar.gz` instead. Build that
on Ubuntu 22.04 with Python 3.13, `libtk8.6`, `libgomp1` and `patchelf`. Build on the
oldest supported system. The build collects licence texts for bundled system libraries
from their Ubuntu packages.

That FFmpeg is our own build, with few other libraries in it, and has to be in
`build/ffmpeg` first. Take it from the latest run of the **Build installer** workflow,
under Artifacts, or with the GitHub CLI. Delete an earlier `build/ffmpeg` before that: it
will not be overwritten.

```powershell
gh run download --name ffmpeg --dir build/ffmpeg
```

For Linux, the artifact is `ffmpeg-linux`. To make it yourself, run
`installer/ffmpeg.sh build/ffmpeg` on Ubuntu 24.04, or `installer/ffmpeg.sh build/ffmpeg
linux` on Ubuntu 22.04 for Linux; the script names the packages it needs.

The build checks pinned wheel hashes for Python 3.13 and uses the system OpenMP
runtime on Linux. It checks for known unwanted libraries and tests that the bundled
app loads with only system programs on PATH. The version is in `slidelogue/__init__.py`.

## Responsible use

Start with your own recordings. Only use a link when the site and the rights holder
allow the download and automated access. Being able to watch a recording, including
through a subscription, does not by itself grant permission to download it. Follow
applicable law and the site's terms, including [YouTube's terms](https://www.youtube.com/static?template=terms).
Slidelogue is independent of these sites.

## Tests

```powershell
.venv\Scripts\python -m unittest discover -s tests -v
```

On Linux the window's tests need a screen: `xvfb-run -a .venv/bin/python -m unittest
discover -s tests -v` gives them one without showing anything.

They also run on GitHub for every pull request, on Windows and Linux.
[CONTRIBUTING.md](CONTRIBUTING.md) says what else to know before changing something.

## License

Slidelogue is free to use, change and pass on under the [Apache License 2.0](LICENSE).
Copyright 2026 The Slidelogue [Authors](AUTHORS). The installer and the Linux package
also hold software of others, whose licences they list in `THIRD-PARTY-LICENSES.txt`.

## Built with

[faster-whisper](https://github.com/SYSTRAN/faster-whisper) and OpenAI's Whisper
models for speech, [FFmpeg](https://ffmpeg.org) for video,
[yt-dlp](https://github.com/yt-dlp/yt-dlp) for links, and
[sv-ttk](https://github.com/rdbende/Sun-Valley-ttk-theme) for the look of the window.
