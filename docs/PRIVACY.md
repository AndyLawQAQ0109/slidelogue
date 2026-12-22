# Privacy policy

Slidelogue works on your own computer. Your recordings, transcripts, slides and notes
are never uploaded. There is no account, no advertising and no tracking, and the
authors of Slidelogue receive no data from the app.

## When the app uses the internet

| When | It contacts | For |
| --- | --- | --- |
| Each start of the installed app | GitHub (`api.github.com`) | The number of the latest release, to tell you about a newer version |
| You press **Download** in the window about a newer version | GitHub | Its installer, or its package on Linux, and the list of checksums |
| You download a speech model | Hugging Face | The model |
| You download graphics card support | The Python Package Index (`files.pythonhosted.org`) | NVIDIA's library |
| You download support for links | GitHub | The programs yt-dlp and Deno |
| You start a queue with links in it | The sites the links are to | The videos and their titles, fetched by yt-dlp |
| The same, at most once a day | GitHub | A newer version of yt-dlp, if the app downloaded its own |

Recordings already on your computer are transcribed without the internet, once there is
a speech model.

## What is sent

Only what any download sends: the address of the file or page that is wanted, the name
of a program (Slidelogue, yt-dlp or a common browser), and your IP address, which every
site you contact can see. When
it asks about a newer version, the app does not say which version you have. What these
sites do with a request is up to their own privacy policies.

If you use **Sign in with**, yt-dlp sends your cookies to the site they belong to, as
your browser does. Cookies you paste are kept in a file on your computer.

PDFs are printed by the Edge, Chrome or Chromium on your computer, from a file on your
disk. The browser may make connections of its own, under its maker's privacy policy.

## What is kept on your computer

Settings are in `%APPDATA%\Slidelogue`. Logs and pasted cookies are in
`%LOCALAPPDATA%\Slidelogue`. On Linux these are `~/.config/Slidelogue` and
`~/.local/share/Slidelogue`. Downloads are in the folder the app is installed in, unless
you chose another for them. Both source and installed builds use the same per-user folder for new
logs and pasted cookies. Run logs keep video titles, the app version and operating
system. Saved run and error logs mask web and file links, common credential headers
and absolute paths. Filtering can miss private details. Check every excerpt before
sharing it. The on-screen Activity log shows the original messages.

Each output folder includes a `.url` shortcut containing the original link or file
path. A link may grant access to a private recording. Review shortcuts and course
pages before sharing a folder.

Uninstalling offers to remove app-managed downloads, settings, pasted cookies and
logs, as does `install.sh --remove` on Linux. This leaves recordings, output files,
manually chosen cookie files and copies left in earlier source checkouts alone, and
installers and packages of newer versions, which the app saves in your Downloads folder.
