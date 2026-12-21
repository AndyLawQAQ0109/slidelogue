# Developing Slidelogue

## Run from source

Follow [Requirements](#requirements), then double-click
`Slidelogue.bat`, or run this in the project folder:

```powershell
.venv\Scripts\python app.py
```

On Linux, run `.venv/bin/python app.py`.

### Requirements

To run the app from its source:

- Python 3.10+
- `yt-dlp` at the version required by [requirements.txt](../requirements.txt) or newer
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

On Linux, create the environment with `python3 -m venv .venv` and install with
`.venv/bin/python -m pip install -r requirements.txt` instead.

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

## Tests

```powershell
.venv\Scripts\python -m unittest discover -s tests -v
```

On Linux the window's tests need a screen: `xvfb-run -a .venv/bin/python -m unittest
discover -s tests -v` gives them one without showing anything.

They also run on GitHub for every pull request, on Windows and Linux.
[CONTRIBUTING.md](../CONTRIBUTING.md) says what else to know before changing something.

## License

Slidelogue is free to use, change and pass on under the [Apache License 2.0](../LICENSE).
Copyright 2026 The Slidelogue [Authors](../AUTHORS). The installer and the Linux package
also hold software of others, whose licences they list in `THIRD-PARTY-LICENSES.txt`.

## Built with

[faster-whisper](https://github.com/SYSTRAN/faster-whisper) and OpenAI's Whisper
models for speech, [FFmpeg](https://ffmpeg.org) for video,
[yt-dlp](https://github.com/yt-dlp/yt-dlp) for links, and
[sv-ttk](https://github.com/rdbende/Sun-Valley-ttk-theme) for the look of the window.
