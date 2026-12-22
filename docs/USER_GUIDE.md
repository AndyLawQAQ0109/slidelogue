# Slidelogue user guide

Everything the app does, in detail. To install it, see [Install](../README.md#install) in the README.

The examples are from Windows. [On Linux](#on-linux) says what is different there.

## A first run

Paste one or more links, one per line, or add files with **Add files…**
and **Add folder…**. Choose a base destination folder, pick what the audio is
under **Content**, then select **Start**. Each video gets its own subfolder holding
the video, the transcript and the link.

For example, filename `My lesson` with base folder `D:\Videos` produces:

```text
D:\Videos\My lesson\My lesson.mp4
D:\Videos\My lesson\My lesson.txt
D:\Videos\My lesson\My lesson.srt
D:\Videos\My lesson\My lesson.notes.md
D:\Videos\My lesson\My lesson.notes.pdf
D:\Videos\My lesson\My lesson.url
```

The `.srt` file holds the same words with their timings, as subtitles any video
player can show; slide notes are built from it. Each line of the `.txt` is one
subtitle: it ends at punctuation, or after about eight seconds without any.

The `.url` file holds the link the transcript came from. It is a Windows
internet shortcut, so double-clicking it reopens the original video, and it is
plain text if you would rather read it. It is written before the download starts,
so the link is kept even if the run is cancelled or fails.

## Files on this computer

**Add files…** and **Add folder…** put one full path per line in the videos box,
so you can still remove a file or name it with `| name` before starting. A folder
adds the audio and video files directly inside it, in Explorer's order (`Lesson 2`
before `Lesson 10`); folders inside it are not searched. You can also paste paths
yourself, including Explorer's **Copy as path** with its quotes, or a folder path,
which stands for its files. Links and files can share one queue.

A file is read where it is, not copied, and its folder is named after the file:

```text
D:\Videos\Lecture 1\Lecture 1.txt
D:\Videos\Lecture 1\Lecture 1.srt
D:\Videos\Lecture 1\Lecture 1.url
D:\Videos\Lecture 1\frames\        (with Save slide images on)
```

Here the `.url` points at the original file, so double-clicking it plays the
recording, and it is how a later run recognises the file and skips it. If you move
or rename the original, slide images can no longer be made from it later; the
transcript is unaffected. yt-dlp is only needed when the queue has links.

## Queueing several videos

One link per line. A line can name its own folder with `| name`; otherwise the
folder is named after the video's title, with the characters Windows forbids
stripped out. Blank lines and `#` comments are ignored, so a list kept in a file
can be pasted in whole:

```text
# Monday
https://www.youtube.com/watch?v=aaa
https://youtu.be/bbb | Week 3 review
https://youtu.be/ccc
```

Links are matched by video id, so the same video written two ways counts once,
and a line that names it wins over a bare one.

A link can be to any site yt-dlp knows, such as Bilibili, Vimeo or archive.org. A
playlist stands for its videos: it is taken apart when the run starts, and the
queue then lists each one. Their folders keep the playlist's order: titles that
count themselves ("Lecture 2") stay as they are, others get a number in front
(`01 Supply`). Private and deleted videos are left out. Adding the same playlist
again later only does what is new. For a YouTube video opened from a playlist, only
that video is taken; on Bilibili, the link of a course stands for all its parts
unless it names one (`?p=2`). A YouTube channel is refused, so add its playlists
instead.

Two videos can want the same folder — a daily show reuses its title, and long
titles get truncated to the same prefix. The `.url` file records which video a
folder belongs to, so the app can tell the cases apart across runs: the same
video coming back reuses its folder (that is what makes skipping a resume), while
a different video with the same title gets `Title (2)`. A folder with no `.url`,
one made by hand say, is taken as the video's own only when it already holds a
transcript under that title and skipping is on; otherwise it is left untouched
and the video gets its own. Comparison ignores case, since Windows does too.

A name you give inline is taken as an instruction and used as it stands.

Videos run one at a time. A link that fails is reported, with whatever reason
yt-dlp gave, and the queue carries on, so one dead link does not cost you the
rest of the list. **Cancel** stops the current video and abandons the rest; the
video that was interrupted is listed as cancelled, so the report accounts for
every link that was started.

**Skip videos that already have a transcript** is on by default, which makes a
re-run a resume: finished videos are left alone and only the ones that failed or
were never reached are attempted again. Turn it off to redo everything.

A finished video is recognised by the id in its `.url`, before anything is asked
of YouTube, so resuming a long queue costs no network calls and cannot report a
failure for a video that is already saved. It also still finds the video after
the uploader renames it, and a link you named inline is judged on which video the
folder holds, not on the name alone — a new video is never mistaken for an older
one that happens to share a folder name.

The **Saved filename** box applies to a single link only. With several links,
name them inline instead.

The **Queue** tab lists every link with its live status (downloading with a
percentage, transcribing, done, failed). Double-click a finished row to open its
folder, or a failed row to read why it failed. The **Activity log** shows the original
messages. The app keeps the latest 50 run logs in `%LOCALAPPDATA%\Slidelogue\logs`
on Windows or `~/.local/share/Slidelogue/logs` on Linux. The saved logs mask links,
common credential headers and absolute paths. Check for private details before
sharing an excerpt. Avoid sharing screenshots of the raw messages.

**Save to** starts at the folder used last. **Add folder…** moves it to the course
folder, so the notes end up beside the videos, unless you picked a folder yourself
or the queue already holds something.

## Videos that need signing in

Use links only when the site and the rights holder allow downloading. Signing in
does not change those permissions. Leave **Not signed in** selected unless needed.

For authorized downloads, [sign-in help](SIGN_IN.md) explains how cookies are used.
**Paste cookies…** saves `youtube_cookies.txt` in `%LOCALAPPDATA%\Slidelogue` or
`~/.local/share/Slidelogue`, including when running from source. Earlier source builds
may have left a copy in the checkout. Review the selected path before use. Pasting
again uses the new location and does not remove the older copy.

**Sign in with** also offers:

| Choice | When to use it |
| --- | --- |
| Not signed in | Public and unlisted videos. The default. |
| cookies.txt file | A file from **Paste cookies…**, `tools/cookies_from_header.py`, or any cookies.txt export. |
| Firefox | Reads the signed-in Firefox profile directly; Firefox can stay open. |
| Chrome, Edge, Brave… | Usually fails on Windows (see below). |

Chrome and Edge lock their cookie database while running, and from Chrome 127
encrypt cookies so that only the browser itself can read them, in which case no
amount of closing helps. When that happens the app says so and points at
**Paste cookies…**.

YouTube rotates cookies in a tab that stays open, which makes a copied set stop
working within a day or so. Copy them from a private window and close it
afterwards, as yt-dlp's own documentation advises.

The sign-in is used for the title lookup as well as the download, since a
members-only video will not even report its title to a guest. Before a run, the
cookies file is checked for a signed-in YouTube session that has not expired. A
copy made while signed out, or a JSON export, is otherwise accepted silently by
yt-dlp, which then downloads as a guest and fails with a members-only error that
points at the wrong cause.

When a video still fails, the message names the reason and what to do about it:
not signed in, signed in with an account that has not joined the channel (or
whose cookies have expired), or a browser that would not share its cookies.

The sign-in choice, the cookies file path and the theme are remembered in
`%APPDATA%\Slidelogue\settings.json`. The cookies file itself is a login: anyone
holding it is signed in as you, so keep it out of shared folders and out of git.

## Appearance

The window follows Windows' light or dark app setting on first launch; the
**Dark mode** switch in the corner overrides it.

## Content

Whisper applies one language to the whole file. With **Detect the language** the
app listens in five places spread over the recording and takes the language most
of it is in, so music or an intro in another language does not decide it. Naming
the language is still surer, above all for recordings that mix two.

**Chinese (中文)**, also used when Chinese is detected, adds a prompt that holds
the output in Simplified Chinese and keeps English terms untranslated.

## Slide images

With **Save slide images (lecture videos)** on (the default), the app writes one
image per slide after each transcript, to a `frames` folder next to the video, at
the video's own resolution (up to 1920 wide), so small text and formulas stay
readable:

```text
D:\Videos\Lecture 1\frames\14 15m04s-16m23s.jpg
D:\Videos\Lecture 1\frames\frames.json
```

A new image is saved whenever the slide changes. A slide that builds up (lines
or pictures added one at a time, everything earlier left in place) is saved
once, complete, and one shown again later is folded into its first appearance.
A live webcam picture in a corner or subtitles along the bottom do not count as a
change of slide, and neither does the movement in a video clip inside a slide, though a clip that cuts to
another scene, or stops for a while, gets one more image. The same goes for a
software demonstration: one image for each view that stays up for a moment.
Each name says when the slide was on screen, so it can be matched to the
transcript, and `frames.json` lists every time it was shown.

**Presenter in front of the slides or board** is for videos where a teacher
stands in front of what is being read: keyed in front of slides, or filmed at a
whiteboard. The teacher is found by face, not
clothes, and removed wherever they moved out of the way at some point, so text
they were standing or pointing in front of is readable; `frames.json` then also
says how much of each slide was never uncovered. Leave it off for screen
recordings and slide decks: it takes warm colours (red, orange, tan) for the
teacher, so it would miss the changes between slides in those colours.

Either way it runs on the CPU, at roughly 4 to 12 seconds per minute of video;
the presenter switch is the slower of the two.

The choice is remembered for each folder you make it in. It is for images still
to be made: finished ones are never replaced by themselves. To have a video's
images made again, delete its `frames` folder and start the queue again.

With **Skip videos that already have a transcript** on, finished videos that have
no slide images yet get them from the saved video, with nothing downloaded again.
For a whole folder without opening the app:

```powershell
.venv\Scripts\python tools/extract_keyframes.py "D:\Videos\French course" --presenter
```

(`--presenter` or `--no-presenter` as for the switch above; `tools/run_queue.py`
takes them too. Without either, both go by what you chose for the folder in the
window, else by how its finished videos were done, and say which. Both keep
finished images, even those made the other way; `--redo` on
`extract_keyframes.py` replaces them and updates the notes that show them,
leaving out lectures whose notes you edited.)

**Save slide images** is remembered for each folder: switch it off for a channel
without slides. Where you never touched it, only new videos get images; videos
finished earlier get them once you switch it on there yourself. Images that were
cut short are finished on the next run either way. Recordings of sound alone are
left out.

Only one run works in a folder at a time. The window, `tools/run_queue.py` and
`tools/extract_keyframes.py` all hold a `.slidelogue.lock` file there while they
work, and the others refuse to start until it is released. A lock left by a
run that has died is taken over automatically.

## Slide notes

Every transcribed video also gets `<name>.notes.md`, a handout built from its
`.srt` and, if slide images were saved, its `frames` folder: each slide image
followed by what was said while it was on screen, in paragraphs that start with
their time.

```markdown
## Slide 2 · 00:09–00:18

![Slide 2](frames/02%2000m09s-00m18s.jpg)

`00:09` When supply rises and demand stays the same, the price usually falls.
```

A slide the teacher goes back to gets a second section marked *(again)*, and
anything said before the first slide has its own section. Without slide images,
the notes are the timed paragraphs in numbered parts of five minutes. The file is
plain Markdown with relative image links, so it opens in Obsidian, VS Code or any
Markdown viewer, and it is ready to give to an AI model as it is.

With **Save notes as PDF** on (the default), the same handout is also saved as
`<name>.notes.pdf`, ready to drag into a chat with Claude, ChatGPT or NotebookLM:
the text stays selectable, so the model reads the words as well as the slides. It
is printed by Edge, which every Windows 10 and 11 has (Chrome is used if Edge is
missing), running hidden with a profile of its own, so a browser you have open is
not disturbed. Each PDF takes a few seconds. The PDF is made from the transcript
and slides, not from the `.md`, so edits to the Markdown do not reach it, nor the
course notes page.

Notes are rebuilt after every transcription. A video skipped as already
transcribed gets notes (and a PDF) if it has none, or new ones when slide images
were just made for it. Notes you edited are left alone: rename them if you
want new ones written. The PDF holds slightly smaller copies of the slide
images, so it stays small enough to upload. Turning off skipping re-transcribes
the video and replaces its notes.

## Course notes page

After every run, `Course notes.html` in the base folder is rebuilt from every
video folder in it that has notes, in Explorer's order (`Lesson 2` before
`Lesson 10`): a contents list down the side, and each lecture's slides with what
was said on them. The search box filters the whole course as you type, down to
the paragraphs that contain every word, and dims the lectures without a match.

A time beside a paragraph opens the video at that second: the saved or original
file if it is there and the browser can play it (mp4, webm, mp3 and the like), else
YouTube. **Course notes** in the window opens the page.

It is one file that links to the slide images where they are, so it opens from
disk in any browser, works offline and sends nothing anywhere. Keep it in the base
folder: moved elsewhere, its images no longer resolve. A folder that cannot be
read is left out rather than failing the page, and a page that cannot be written
is reported in the log without failing the run.

## Using the notes with an AI model

The app runs no AI model itself, and needs no API key. **Use with AI…** opens a
short guide and ready-made prompts to paste next to a `.notes.pdf` in the Claude,
ChatGPT, Gemini or NotebookLM you already use:

| Prompt | For |
| --- | --- |
| Study notes | Notes for one lecture, organised by topic, citing slide and time |
| Summary | A paragraph and the main takeaways |
| Flashcards | Question and answer cards as CSV, ready to import into Anki |
| Practice quiz | Multiple-choice and short-answer questions, answers at the end |
| Whole course | An outline, glossary and links between lectures, for every lecture's PDF added to one project or notebook |

Each prompt tells the model what the handout is and that speech recognition can
mishear names, so it uses the slides to correct them, and asks for the lecture's
own language. The text can be edited in the window before **Copy prompt**.

## Model choice

Press **Download…** beside **Whisper model** to get a speech model. The window
opens by itself when you press **Start** without one. Each is downloaded once,
checked, and then works without the internet; a download that is stopped carries
on from there next time. The dropdown lists only the models on this computer.

`turbo` is the default and the better choice for both Chinese and English: it is
distilled from `large-v3`, and is both more accurate and faster than `medium`.

Switch to `medium` only when `turbo` visibly breaks down: a sentence repeating
without stopping, invented lines during silence, or Simplified and Traditional
Chinese mixed in one transcript. Those are `turbo`'s known weak spots, and they
ruin a whole transcript rather than degrading it slightly.

### Graphics card

With an NVIDIA card, tick **Support for …** in the same window (0.6 GB, from
NVIDIA); its driver has to be from 2023 or later. The app then uses the card, and falls
back to the processor if the card runs out of memory. To keep the card free for
something else, set **Transcribe on** to **Processor**; `tools/run_queue.py` follows
that too, unless told otherwise with `--device`. The Activity log says which one is
used. With `turbo`, a recent NVIDIA card transcribes an hour in a few minutes, and a
desktop processor without one in well under an hour.

### Where they are kept

In the folder the app is installed in, so on the disk you chose for it: speech models in
`models`, graphics card support in `gpu`, and the programs for links in `programs`.
Installing a newer version leaves them alone, and uninstalling asks whether to delete
them. If you keep them, the app uses them again once it is installed, also in another
folder. Run from its source, the app uses `%LOCALAPPDATA%\Slidelogue` instead.

To keep them elsewhere, press **Change…** in the same window. It makes a folder
`Slidelogue` inside the one you pick, and offers to move what is already downloaded,
unless another window or `tools/run_queue.py` is using it just then. `SLIDELOGUE_DATA`
overrides it, for anyone who would rather set it outside the app.

To free the space of a model you no longer use, press **Delete** beside it in the same
window. Graphics card support, the programs for links and downloads that were stopped
part way can be deleted there too. Anything can be downloaded again later.

Each model has a folder of its own under `models`. Names that end in `.partial` are
downloads that were stopped: the app carries on from them. Models in `.pt` files, made
for OpenAI's own `whisper` program, do not work in the app.

### Support for links

For links, the installed app needs its own copy of yt-dlp, even when another
copy is on PATH. Select **Download…** and **Support for links** to get yt-dlp
and Deno. Local recordings need neither. When used, the app's yt-dlp checks for
updates at most once a day.

Running from source prefers your virtual environment or PATH. Keep that copy
up to date with [requirements.txt](../requirements.txt). Older versions may
reject `--no-plugin-dirs`. Slidelogue isolates yt-dlp from external configuration
and plugin directories to respect your sign-in choice.

## On Linux

The app works the same on Linux, but for this:

- **OpenMP.** If the app reports a missing `libgomp.so.1`, install `libgomp1` on
  Ubuntu or Debian, or `libgomp` on Fedora, and restart Slidelogue.
- **Folders.** Settings are in `~/.config/Slidelogue`; logs and pasted cookies are in
  `~/.local/share/Slidelogue`, where the app run from its source also keeps its
  downloads.
- **PDFs** are printed by Chrome, Edge or Chromium, whichever is found. Those installed
  as a Flatpak are not, and Ubuntu's own Chromium, a Snap, can only print videos kept in
  your home folder. Without a browser there is no PDF, and the rest is made as usual.
- **Graphics cards** are not used; the processor does the transcribing.
- **`.url` files** still say where each transcript came from, but most file managers do
  not open the recording when you double-click them. The times in the course notes page do.
- **Moving and removing** goes by the folder you unpacked. Run `Slidelogue/install.sh`
  again if you move it. To uninstall, run `Slidelogue/install.sh --remove` and then
  delete the folder.

## Updating and uninstalling

At each start, the installed app asks GitHub for the number of the latest release. If
it is newer, a button such as **Version 0.2.0 is available** appears at the top of the
window. Nothing is downloaded or installed by itself, and without an answer, offline for
example, nothing is said. Run from its source, the app does not ask.
[PRIVACY.md](PRIVACY.md) lists everything the app uses the internet for.

The button opens a window. **Download** saves the new version in your Downloads folder and
checks it against the release's `SHA256SUMS`; a file that does not match is deleted. A
matching checksum shows that the file arrived as it was released, not who released it.
**Install** waits until the queue has ended. Then:

- **On Windows** it closes the app and opens the installer, which works as it did the
  first time, so Windows may warn about it again.
- **On Linux** it unpacks the new version and tries whether it runs on your system. Only
  then does it replace the app's own files in the folder you unpacked, and open the new
  version. If anything fails, the version you have stays. You can also close the app and
  unpack a newer version over the old one yourself, which is how to update from 0.1.1.

Installing a newer version over the old one keeps models, settings, cookies and logs.
Uninstalling asks whether to delete those too, in every folder you have used for
downloads. If one is on a disk that is not connected, it says which, so that you can
connect the disk and try again. Videos, transcripts and notes are never touched.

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

Something else wrong? Please [open an issue](https://github.com/AndyLawQAQ0109/slidelogue/issues/new/choose) with the
relevant error lines. **Review them first.** Remove private titles, links, paths,
tokens and cookies. Never post an entire log or a sign-in file. The Activity log names
the run log in `%LOCALAPPDATA%\Slidelogue\logs` on Windows or
`~/.local/share/Slidelogue/logs` on Linux. Unexpected errors go to `errors.log` there.

## Responsible use

Start with your own recordings. Only use a link when the site and the rights holder
allow the download and automated access. Being able to watch a recording, including
through a subscription, does not by itself grant permission to download it. Follow
applicable law and the site's terms, including [YouTube's terms](https://www.youtube.com/static?template=terms).
Slidelogue is independent of these sites.
