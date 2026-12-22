from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import traceback
import webbrowser
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from . import APP_NAME, __version__
from .course_site import site_path
from .downloads import (
    GPU_PACKAGE,
    GPU_SUPPORT_OFFERED,
    LINK_PROGRAMS_SIZE,
    MODELS,
    DownloadCancelled,
    DownloadError,
    change_location,
    delete_download,
    downloaded_bytes,
    downloaded_size,
    gpu_support_found,
    gpu_support_installed,
    install_gpu_support,
    install_link_programs,
    install_model,
    installed_models,
    location_for,
    models_directory,
    move_location,
    nvidia_gpu,
)
from .linux_update import (
    UpdateError,
    app_folder,
    open_elsewhere,
    prepare,
    put_in_place,
    start_again,
)
from .notes import BROWSER_NAMES
from .pipeline import (
    COOKIE_BROWSERS,
    MEDIA_EXTENSIONS,
    SCENARIOS,
    TERMINAL,
    BatchItem,
    BatchReport,
    ItemOutcome,
    ItemStatus,
    PipelineError,
    PipelineOptions,
    PipelineRunner,
    SignIn,
    cookie_file_problem,
    describe_transcription,
    folder_owners,
    has_youtube_links,
    has_transcripts,
    pasted_cookies_to_netscape,
    is_youtube,
    local_path,
    media_files_in,
    missing_dependencies,
    needs_downloader,
    normalize_filename,
    other_video_in,
    parse_batch_input,
    pip_command,
    sanitize_filename,
    scenario_for_label,
    source_id,
)
from .programs import (
    hold_running_mark,
    open_installer,
    openmp_problem,
    packaged,
    use_own_programs,
)
from .prompts import HOW_TO_USE, PROMPTS, prompt_named
from .run_lock import QueueLock, busy_message, take_lock
from .run_log import RunLog, record_error
from .settings import (
    PresenterFolders,
    SlidesFolders,
    chosen_device,
    data_directory,
    data_directory_is_fixed,
    last_save_directory,
    load_settings,
    pasted_cookies_path,
    remember_save_directory,
    same_folder,
    save_settings,
    secure_pasted_cookies,
    write_private,
)
from .updates import (
    DOWNLOAD_PAGE,
    download_version,
    downloads_folder,
    newer_version,
)

try:
    import sv_ttk
except ImportError:  # The app still works on the stock theme, it just looks dated.
    sv_ttk = None


# How often a running window renews its folder lock (see run_lock).
LOCK_REFRESH_MS = 60_000

_SPI_GETWORKAREA = 48
# What the queue always gets of the window's height: its tabs, headings and a few videos.
_RESULTS_HEIGHT = 150
# The title bar and the border of a dialog, which come on top of its own height.
_DIALOG_FRAME = 40

SIGN_IN_NONE = "Not signed in"
SIGN_IN_FILE = "cookies.txt file"
SIGN_IN_CHOICES = (SIGN_IN_NONE, SIGN_IN_FILE, *(b.capitalize() for b in COOKIE_BROWSERS))

_SIGN_IN_HINTS = {
    SIGN_IN_NONE: (
        "Only download when the site and rights holder allow it. Signing in does "
        "not grant download permission. Keep cookies private."
    ),
    SIGN_IN_FILE: (
        "Signed in with this cookies file. When those videos start failing, "
        "the cookies have expired: click Paste cookies… and paste fresh ones. The "
        "file is a login, so keep it private."
    ),
    "Firefox": "Reads the signed-in Firefox profile directly. Firefox can stay open.",
}
_CHROMIUM_HINT = (
    "Usually fails on Windows: the browser locks its cookies while open, and "
    "Chrome 127+ and Edge encrypt them so other programs cannot read them. "
    "Click Paste cookies… instead."
)

_STATUS_LABELS = {
    ItemStatus.DONE: "✓  Done",
    ItemStatus.SKIPPED: "–  Already saved",
    ItemStatus.FAILED: "✕  Failed",
    ItemStatus.CANCELLED: "■  Cancelled",
}

# Colours that ttk themes do not reach: tk.Text widgets and Treeview row tags.
_PALETTES = {
    "light": {
        "field": "#ffffff",
        "text": "#1c1c1c",
        "muted": "#5f5f5f",
        "border": "#d6d6d6",
        "focus": "#005fb8",
        "select": "#cce4f7",
        "success": "#0f7b0f",
        "danger": "#c42b1c",
        "active": "#005fb8",
    },
    "dark": {
        "field": "#2b2b2b",
        "text": "#f3f3f3",
        "muted": "#a6a6a6",
        "border": "#3f3f3f",
        "focus": "#57c8ff",
        "select": "#264f78",
        "success": "#6ccb5f",
        "danger": "#ff99a4",
        "active": "#57c8ff",
    },
}


def system_prefers_dark() -> bool:
    """Follow Windows' own app theme, so the window matches everything around it."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


# What to transcribe on, by the name the window has for it. Without graphics card
# support to download, there is nothing to choose.
DEVICES = ({"Graphics card": "auto", "Processor": "cpu"} if GPU_SUPPORT_OFFERED
           else {"Processor": "cpu"})


class ScrolledForm(ttk.Frame):
    """Holds the form, in `inside`, and scrolls it when there is no room for all of it.

    Where there is, it is as tall as the form and looks like any other frame.
    """

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self._canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, height=1)
        self._canvas.grid(row=0, column=0, sticky="nsew")
        # In the margin beside the form, which so keeps its width.
        self._scrollbar = ttk.Scrollbar(parent, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._scrollbar.set)
        self.inside = ttk.Frame(self._canvas)
        # Of about the right width from the start. With none, the hints and the cards
        # around them size each other, round after round: seconds before it is shown.
        window = self._canvas.create_window(0, 0, anchor="nw", window=self.inside, width=950)
        self._canvas.bind(
            "<Configure>", lambda event: self._canvas.itemconfigure(window, width=event.width))

    def fit(self, room: int, width: int | None = None) -> None:
        """Take as much of `room`, in pixels, as the form needs. And ask for this
        width, in a window that is as wide as what is in it."""
        if width is not None:
            self._canvas.configure(width=width)
        needed = self.inside.winfo_reqheight()
        scrolls = needed > room
        # What is cut off must not touch what is below. Shown whole, it ends in a margin.
        gap = 10 if scrolls else 0
        self._canvas.grid_configure(pady=(0, gap))
        self._canvas.configure(
            height=max(1, min(needed, room - gap)),
            scrollregion=(0, 0, self.inside.winfo_reqwidth(), needed))
        if scrolls:
            self._scrollbar.place(in_=self._canvas, relx=1, x=6, relheight=1)
        else:
            self._scrollbar.place_forget()
            self._canvas.yview_moveto(0)

    @property
    def scrolls(self) -> bool:
        return bool(self._scrollbar.winfo_manager())

    def follow_wheel_and_keys(self) -> None:
        """To be called once the form is filled."""
        wheel = ["<MouseWheel>"]
        if self.tk.call("tk", "windowingsystem") == "x11":
            wheel += ["<Button-4>", "<Button-5>"]  # what it is on Linux before Tk 9
        widgets: list[tk.Misc] = [self.inside]
        for widget in widgets:
            widgets += widget.winfo_children()
            for turned in wheel:
                widget.bind(turned, self._on_wheel, add="+")
            # What Tk sends to the field that the Tab key leads to.
            widget.bind("<<TraverseIn>>", lambda event: self.show(event.widget), add="+")

    def _on_wheel(self, event: tk.Event) -> str | None:
        if not self.scrolls:
            return None
        if isinstance(event.widget, tk.Text) and event.widget.yview() != (0.0, 1.0):
            return None  # it has lines of its own to scroll
        # By how far it was turned: a touchpad sends many small steps, a wheel 120 each.
        delta = {4: 120, 5: -120}.get(event.num, event.delta)
        self._scroll_to(self._canvas.canvasy(0) - delta / 2)
        # A list, such as that of the models, would otherwise change its choice.
        return "break"

    def show(self, widget: tk.Misc) -> None:
        """Scroll to this part of the form, if it cannot be seen."""
        if not self.scrolls:
            return
        top = widget.winfo_rooty() - self.inside.winfo_rooty()
        bottom = top + widget.winfo_height()
        shown, height = self._canvas.canvasy(0), self._canvas.winfo_height()
        if top < shown or bottom > shown + height:
            self._scroll_to(top - 8 if top < shown else bottom + 8 - height)

    def _scroll_to(self, top: float) -> None:
        self._canvas.yview_moveto(max(0, top) / self.inside.winfo_reqheight())


class SlidelogueApp:
    POLL_INTERVAL_MS = 75

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        try:
            # For its dialogs too.
            if os.name == "nt":
                self.root.iconbitmap(default=str(Path(__file__).with_name("slidelogue.ico")))
            else:
                self.root.iconphoto(
                    True, tk.PhotoImage(master=self.root,
                                        file=str(Path(__file__).with_name("slidelogue.png"))))
        except tk.TclError:
            pass  # the window does without
        self._fit_to_screen()

        # Read again when the Downloads window changes something; a model deleted outside
        # it mid-session surfaces as a Whisper error.
        self._models = installed_models()
        secure_pasted_cookies()
        self._settings = load_settings()

        self.filename_var = tk.StringVar()
        directory, picked = self._default_output_directory()
        self.directory_var = tk.StringVar(value=str(directory))
        # What the app put in Save to. While it is still there, the user has not
        # picked a folder, and it may follow the course folder they add. None once
        # they have, today or the last time.
        self._own_save_to = None if picked else str(directory)
        self.model_var = tk.StringVar(value=self._models[0].label if self._models else "")
        device = chosen_device(self._settings)
        self.device_var = tk.StringVar(
            value=next((label for label, value in DEVICES.items() if value == device),
                       next(iter(DEVICES))))
        labels = [scenario.label for scenario in SCENARIOS]
        saved_scenario = self._settings.get("scenario", "")
        self.scenario_var = tk.StringVar(
            value=saved_scenario if saved_scenario in labels else SCENARIOS[0].label
        )
        self.skip_existing_var = tk.BooleanVar(value=True)
        # Remembered for each folder: a course has slides, a channel may not.
        # The folder last used with slide images on, kept in settings.json.
        self._slides_folder = self._settings.get("save_slides_folder", "")
        self._slides_folders = SlidesFolders(self._settings)
        self._slides_folders.start()
        self.save_slides_var = tk.BooleanVar(
            value=self._slides_folders.default(self.directory_var.get())
        )
        # Follows the folder: as it was left when the user comes back to a course.
        self.directory_var.trace_add("write", lambda *_: self._follow_folder())
        # Off unless chosen: most lecture videos show the slides on their own.
        # Remembered for each folder it was chosen in, since it is about the
        # videos in it, and forgetting it would remake their images wrongly.
        self._presenter_folders = PresenterFolders(self._settings)
        self._presenter_folders.start()
        self.slides_presenter_var = tk.BooleanVar(
            value=self._presenter_folders.default(self.directory_var.get())
        )
        # On unless turned off: the PDF is what most people hand to an AI model.
        self.save_pdf_var = tk.BooleanVar(value=self._settings.get("save_pdf", "1") != "0")
        saved_sign_in = self._settings.get("sign_in", SIGN_IN_NONE)
        self.sign_in_var = tk.StringVar(
            value=saved_sign_in if saved_sign_in in SIGN_IN_CHOICES else SIGN_IN_NONE
        )
        self.cookie_file_var = tk.StringVar(value=self._settings.get("cookie_file", ""))
        theme = self._settings.get("theme") or ("dark" if system_prefers_dark() else "light")
        self.dark_var = tk.BooleanVar(value=theme == "dark")
        self.status_var = tk.StringVar(value="Ready")
        self.queue_var = tk.StringVar(value="")
        self.progress_var = tk.IntVar(value=0)
        self.queue_progress_var = tk.IntVar(value=0)

        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._runner: PipelineRunner | None = None
        self._last_output: Path | None = None
        self._lock: QueueLock | None = None
        self._lock_timer: str | None = None
        # For main: a newer version is in place, to be opened once this window is gone.
        self.start_again = False
        self._working = False
        self._current_row: str | None = None
        self._row_outcomes: dict[str, ItemOutcome] = {}
        self._run_directory: Path | None = None
        self._run_log: RunLog | None = None  # set before _build_ui, which logs
        self._fonts_ready = False

        self._build_ui()
        self._apply_theme()
        self._show_sign_in_choice()
        self._report_dependencies()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(self.POLL_INTERVAL_MS, self._process_events)

    @staticmethod
    def _default_output_directory() -> tuple[Path, bool]:
        """The folder used last when it is reachable, else somewhere that always is;
        and whether the user picked it.

        It may be on a drive that is not there today; starting on a dead path
        would fail only once the user has filled in the rest of the form.
        """
        last = last_save_directory()
        if last is not None:
            return last
        downloads = Path.home() / "Downloads"
        return (downloads if downloads.is_dir() else Path.home()), False

    def _screen_area(self) -> tuple[int, int, int, int]:
        """The screen without the taskbar: left, top, right, bottom."""
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            area = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(
                    _SPI_GETWORKAREA, 0, ctypes.byref(area), 0):
                return area.left, area.top, area.right, area.bottom
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _screen_around(self, window: tk.Misc) -> tuple[int, int, int, int]:
        """The same for the screen that this window is on, if there are several."""
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [("size", wintypes.DWORD), ("whole", wintypes.RECT),
                            ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

            user32 = ctypes.WinDLL("user32")
            user32.MonitorFromWindow.restype = wintypes.HMONITOR
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
            info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
            nearest = 2  # MONITOR_DEFAULTTONEAREST
            monitor = user32.MonitorFromWindow(window.winfo_id(), nearest)
            if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                area = info.work
                return area.left, area.top, area.right, area.bottom
        return self._screen_area()

    def _fit_to_screen(self) -> None:
        """As large as the form likes, but never under the taskbar."""
        left, top, right, bottom = self._screen_area()
        # The title bar and borders come on top of what geometry() asks for.
        width = min(1000, right - left - 16)
        height = min(940, bottom - top - 40)
        x = left + (right - left - width) // 2 - 8
        y = top + max(0, (bottom - top - 40 - height) // 3)
        self.root.geometry(f"{width}x{height}+{max(x, left)}+{y}")
        self.root.minsize(min(880, width), min(800, height))

    # ------------------------------------------------------------------ theme

    def _apply_theme(self) -> None:
        theme = "dark" if self.dark_var.get() else "light"
        palette = _PALETTES[theme]
        style = ttk.Style(self.root)
        if sv_ttk is not None:
            sv_ttk.set_theme(theme, self.root)
            self._fit_theme_fonts()
        elif "vista" in style.theme_names():
            style.theme_use("vista")

        body = self._font("SunValleyBodyFont", ("Segoe UI", 10))
        strong = self._font("SunValleyBodyStrongFont", ("Segoe UI Semibold", 10))
        caption = self._font("SunValleyCaptionFont", ("Segoe UI", 9))
        title = self._font("SunValleyTitleFont", ("Segoe UI Semibold", 20))
        style.configure("Title.TLabel", font=title)
        style.configure("Subtitle.TLabel", font=body, foreground=palette["muted"])
        style.configure("Section.TLabel", font=strong)
        style.configure("Hint.TLabel", font=caption, foreground=palette["muted"])
        style.configure("Status.TLabel", font=strong)
        style.configure("Treeview", rowheight=30)

        self._paint_text_widgets()
        # sv-ttk recolours every classic Tk widget with tk_setPalette when the
        # theme changes, and that event lands after this call, so paint again
        # once it has been handled.
        self.root.after_idle(self._paint_text_widgets)
        self.queue_tree.tag_configure("done", foreground=palette["success"])
        self.queue_tree.tag_configure("failed", foreground=palette["danger"])
        self.queue_tree.tag_configure("skipped", foreground=palette["muted"])
        self.queue_tree.tag_configure("cancelled", foreground=palette["muted"])
        self.queue_tree.tag_configure("active", foreground=palette["active"])
        self._style_title_bar()

    def _paint_text_widgets(self) -> None:
        palette = _PALETTES["dark" if self.dark_var.get() else "light"]
        for widget in (self.links_text, self.log_text):
            widget.configure(
                background=palette["field"],
                foreground=palette["text"],
                insertbackground=palette["text"],
                selectbackground=palette["select"],
                selectforeground=palette["text"],
                highlightbackground=palette["border"],
                highlightcolor=palette["focus"],
            )
        self.log_text.tag_configure("error", foreground=palette["danger"])
        self.log_text.tag_configure("success", foreground=palette["success"])

    def _toggle_theme(self) -> None:
        self._apply_theme()
        self._save_settings()

    def _font(self, name: str, fallback: tuple[str, int]) -> str | tuple[str, int]:
        return name if name in tkfont.names(self.root) else fallback

    def _fit_theme_fonts(self) -> None:
        """Swap in Segoe UI where Windows 10 lacks the theme's Segoe UI Variable.

        Tk substitutes some default face for a missing family, which on a Chinese
        system is a bitmap-looking one that undoes the point of the theme. Linux has
        neither, and gets its own default face, made bold where Semibold was meant.
        """
        if self._fonts_ready:
            return
        self._fonts_ready = True
        families = set(tkfont.families(self.root))
        for name in tkfont.names(self.root):
            if not name.startswith("SunValley"):
                continue
            font = tkfont.nametofont(name, root=self.root)
            family = font.actual("family")
            wanted = font.cget("family")
            if wanted in families or family == wanted:
                continue
            semibold = "Semibold" in wanted
            if os.name == "nt":
                font.configure(family="Segoe UI Semibold" if semibold else "Segoe UI")
            elif semibold:
                font.configure(weight="bold")

    def _style_title_bar(self, window: tk.Misc | None = None) -> None:
        """Darken the Windows title bar too, or it glares white above a dark window."""
        window = window or self.root
        if os.name != "nt" or not window.winfo_exists():
            return
        if not window.winfo_ismapped():
            # The frame that owns the title bar only exists once the window is
            # shown, so the first call (from __init__) has to wait for that.
            window.after(50, lambda: self._style_title_bar(window))
            return
        try:
            import ctypes

            hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
            value = ctypes.c_int(1 if self.dark_var.get() else 0)
            # 20 is DWMWA_USE_IMMERSIVE_DARK_MODE; builds before 20H1 used 19.
            for attribute in (20, 19):
                result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
                )
                if result == 0:
                    break
        except (AttributeError, OSError):
            return
        # Windows 10 only repaints the title bar on its next redraw of the frame;
        # a momentary opacity change is the cheapest way to force one.
        window.attributes("-alpha", 0.99)
        window.update_idletasks()
        window.attributes("-alpha", 1.0)

    # ------------------------------------------------------------------ layout

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        page = ttk.Frame(self.root, padding=(24, 16, 24, 18))
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)

        self._form = ScrolledForm(page)
        self._form.grid(row=0, column=0, sticky="nsew")
        form = self._form.inside
        form.columnconfigure(0, weight=1, uniform="half")
        form.columnconfigure(1, weight=1, uniform="half")
        self._build_header(form)
        self._build_videos_card(form)
        self._build_settings_card(form)
        # One above the other: the card beside them is as tall as both.
        side = ttk.Frame(form)
        side.grid(row=2, column=1, sticky="nsew", padx=(7, 0))
        side.columnconfigure(0, weight=1)
        side.rowconfigure(0, weight=1)
        self._build_sign_in_card(side)
        self._build_device_card(side)
        bar = self._build_actions(page)
        self._build_results(page)
        self._form.follow_wheel_and_keys()

        # On a small screen it is the form that gives way: Start, the progress and the
        # queue can always be seen.
        def fit(_event: object = None) -> None:
            if page.winfo_height() > 1:  # it is, once the window is laid out
                margins = 16 + 18 + 2 + 14  # of the page, and around the bar
                self._form.fit(page.winfo_height() - margins - bar.winfo_reqheight()
                               - _RESULTS_HEIGHT)

        page.bind("<Configure>", fit)
        form.bind("<Configure>", fit)  # a line more or less in it, after a choice
        self.links_text.focus_set()

    def _card(self, parent: ttk.Frame, title: str, **grid: object) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=(18, 14, 18, 16))
        card.grid(sticky="nsew", pady=(0, 14), **grid)
        card.columnconfigure(1, weight=1)
        ttk.Label(card, text=title, style="Section.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 10)
        )
        return card

    def _build_header(self, page: ttk.Frame) -> None:
        header = ttk.Frame(page)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 14))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text=APP_NAME, style="Title.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            header,
            text="Turn lecture videos into their slides, each with what was said on it. "
            "Everything is done on this computer.",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
        # Shown only once there is a newer version.
        self.update_button = ttk.Button(header)
        ttk.Checkbutton(
            header,
            text="Dark mode",
            style="Switch.TCheckbutton",
            variable=self.dark_var,
            command=self._toggle_theme,
        ).grid(row=0, column=2, sticky="ne")

    def _build_videos_card(self, page: ttk.Frame) -> None:
        card = self._card(page, "Videos", row=1, column=0, columnspan=2)
        links = ttk.Frame(card)
        links.grid(row=1, column=0, columnspan=3, sticky="ew")
        links.columnconfigure(0, weight=1)
        self.links_text = tk.Text(
            links,
            height=4,
            wrap="none",
            font=("Consolas", 10),
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            padx=10,
            pady=8,
            undo=True,
        )
        self.links_text.grid(row=0, column=0, sticky="ew")
        links_scroll = ttk.Scrollbar(links, orient="vertical", command=self.links_text.yview)
        links_scroll.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.links_text.configure(yscrollcommand=links_scroll.set)

        adders = ttk.Frame(card)
        adders.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        adders.columnconfigure(2, weight=1)
        self.add_files_button = ttk.Button(adders, text="Add files…", command=self._add_files)
        self.add_files_button.grid(row=0, column=0, sticky="w")
        self.add_folder_button = ttk.Button(adders, text="Add folder…", command=self._add_folder)
        self.add_folder_button.grid(row=0, column=1, sticky="w", padx=(8, 0))
        adders_hint = ttk.Label(
            adders,
            text="One link, playlist or file path per line. Add “ | name” to name its "
            "folder; otherwise the title or file name is used. # starts a comment.",
            style="Hint.TLabel",
        )
        adders_hint.grid(row=0, column=2, sticky="ew", padx=(14, 0))
        # Onto two lines where the font is wider than Segoe UI, as on Linux.
        adders_hint.bind(
            "<Configure>", lambda event: adders_hint.configure(wraplength=max(200, event.width)))

        ttk.Label(card, text="Saved filename").grid(
            row=3, column=0, sticky="w", padx=(0, 14), pady=(12, 0)
        )
        self.filename_entry = ttk.Entry(card, textvariable=self.filename_var)
        self.filename_entry.grid(row=3, column=1, sticky="ew", pady=(12, 0))
        ttk.Label(card, text="Optional · single video only", style="Hint.TLabel").grid(
            row=3, column=2, sticky="w", padx=(12, 0), pady=(12, 0)
        )

    def _build_settings_card(self, page: ttk.Frame) -> None:
        card = self._card(page, "Transcription", row=2, column=0, padx=(0, 7))

        ttk.Label(card, text="Content").grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.scenario_combo = ttk.Combobox(
            card,
            textvariable=self.scenario_var,
            values=[scenario.label for scenario in SCENARIOS],
            state="readonly",
        )
        self.scenario_combo.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)

        ttk.Label(card, text="Whisper model").grid(row=2, column=0, sticky="w", padx=(0, 14))
        self.model_combo = ttk.Combobox(
            card,
            textvariable=self.model_var,
            values=[model.label for model in self._models],
            state="readonly",
        )
        self.model_combo.grid(row=2, column=1, sticky="ew", pady=4)
        self.download_button = ttk.Button(card, text="Download…", command=self._show_downloads)
        self.download_button.grid(row=2, column=2, sticky="ew", padx=(8, 0), pady=4)

        ttk.Label(card, text="Save to").grid(row=3, column=0, sticky="w", padx=(0, 14))
        self.directory_entry = ttk.Entry(card, textvariable=self.directory_var)
        self.directory_entry.grid(row=3, column=1, sticky="ew", pady=4)
        self.browse_button = ttk.Button(card, text="Browse…", command=self._choose_directory)
        self.browse_button.grid(row=3, column=2, sticky="ew", padx=(8, 0), pady=4)

        self.skip_existing_check = ttk.Checkbutton(
            card,
            text="Skip videos that already have a transcript",
            style="Switch.TCheckbutton",
            variable=self.skip_existing_var,
        )
        self.skip_existing_check.grid(row=4, column=0, columnspan=3, sticky="w", pady=(10, 0))

        self.save_slides_check = ttk.Checkbutton(
            card,
            text="Save slide images (lecture videos)",
            style="Switch.TCheckbutton",
            variable=self.save_slides_var,
            command=self._choose_slides,
        )
        self.save_slides_check.grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))

        self.slides_presenter_check = ttk.Checkbutton(
            card,
            text="Presenter in front of the slides or board (remove)",
            variable=self.slides_presenter_var,
            command=self._choose_presenter,
        )
        self.slides_presenter_check.grid(
            row=6, column=0, columnspan=3, sticky="w", padx=(46, 0), pady=(2, 0)
        )

        self.save_pdf_check = ttk.Checkbutton(
            card,
            text=f"Save notes as PDF (uses {BROWSER_NAMES})",
            style="Switch.TCheckbutton",
            variable=self.save_pdf_var,
            command=self._save_settings,
        )
        self.save_pdf_check.grid(row=7, column=0, columnspan=3, sticky="w", pady=(6, 0))

    def _build_sign_in_card(self, side: ttk.Frame) -> None:
        card = self._card(side, "Videos that need signing in", row=0, column=0)

        ttk.Label(card, text="Sign in with").grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.sign_in_combo = ttk.Combobox(
            card, textvariable=self.sign_in_var, values=SIGN_IN_CHOICES, state="readonly"
        )
        self.sign_in_combo.grid(row=1, column=1, sticky="ew", pady=4)
        self.sign_in_combo.bind("<<ComboboxSelected>>", lambda _event: self._show_sign_in_choice())
        # Always visible: pasting is how expired cookies get replaced, whatever
        # the dropdown currently says.
        self.paste_button = ttk.Button(card, text="Paste cookies…", command=self._paste_cookies)
        self.paste_button.grid(row=1, column=2, sticky="ew", padx=(8, 0), pady=4)

        self.cookie_label = ttk.Label(card, text="Cookies file")
        self.cookie_label.grid(row=2, column=0, sticky="w", padx=(0, 14))
        self.cookie_entry = ttk.Entry(card, textvariable=self.cookie_file_var)
        self.cookie_entry.grid(row=2, column=1, sticky="ew", pady=4)
        self.cookie_button = ttk.Button(card, text="Browse…", command=self._choose_cookie_file)
        self.cookie_button.grid(row=2, column=2, sticky="ew", padx=(8, 0), pady=4)

        self.sign_in_hint = ttk.Label(card, style="Hint.TLabel", justify="left")
        self.sign_in_hint.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        # Wrap to the card's width rather than a fixed guess, so it reflows on resize.
        card.bind(
            "<Configure>",
            lambda event: self.sign_in_hint.configure(wraplength=max(200, event.width - 40)),
        )

    def _build_device_card(self, side: ttk.Frame) -> None:
        card = self._card(side, "Speed", row=1, column=0)
        ttk.Label(card, text="Transcribe on").grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.device_combo = ttk.Combobox(
            card, textvariable=self.device_var, values=list(DEVICES),
            state="readonly" if len(DEVICES) > 1 else "disabled")
        self.device_combo.grid(row=1, column=1, sticky="ew", pady=4)
        self.device_combo.bind("<<ComboboxSelected>>", lambda _event: self._choose_device())
        self.device_hint = ttk.Label(card, style="Hint.TLabel", justify="left")
        self.device_hint.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        card.bind(
            "<Configure>",
            lambda event: self.device_hint.configure(wraplength=max(200, event.width - 40)))
        self._show_device_hint()

    def _build_actions(self, page: ttk.Frame) -> ttk.Frame:
        bar = ttk.Frame(page)
        bar.grid(row=1, column=0, sticky="ew", pady=(2, 14))
        bar.columnconfigure(2, weight=1)
        self.start_button = ttk.Button(
            bar, text="Start", style="Accent.TButton", command=self._start
        )
        self.start_button.grid(row=0, column=0, sticky="w", ipadx=10, ipady=3)
        self.cancel_button = ttk.Button(bar, text="Cancel", command=self._cancel, state="disabled")
        self.cancel_button.grid(row=0, column=1, padx=(8, 0), ipady=3)
        self.ai_button = ttk.Button(bar, text="Use with AI…", command=self._show_prompts)
        self.ai_button.grid(row=0, column=3, sticky="e", ipady=3)
        self.notes_button = ttk.Button(bar, text="Course notes", command=self._open_course_notes)
        self.notes_button.grid(row=0, column=5, sticky="e", padx=(8, 0), ipady=3)
        self.open_button = ttk.Button(bar, text="Open folder", command=self._open_directory)
        self.open_button.grid(row=0, column=4, sticky="e", padx=(8, 0), ipady=3)

        status = ttk.Frame(bar)
        status.grid(row=1, column=0, columnspan=6, sticky="ew", pady=(14, 0))
        status.columnconfigure(0, weight=1)
        ttk.Label(status, textvariable=self.status_var, style="Status.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(status, textvariable=self.queue_var, style="Hint.TLabel").grid(
            row=0, column=1, sticky="e"
        )
        # Two bars: the queue overall, then the video being worked on.
        self.queue_progress = ttk.Progressbar(status, variable=self.queue_progress_var, maximum=100)
        self.queue_progress.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.progress = ttk.Progressbar(status, variable=self.progress_var, maximum=100)
        self.progress.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        return bar

    def _build_results(self, page: ttk.Frame) -> None:
        self.notebook = ttk.Notebook(page)
        self.notebook.grid(row=2, column=0, sticky="nsew")

        queue_tab = ttk.Frame(self.notebook, padding=(0, 8, 0, 0))
        queue_tab.columnconfigure(0, weight=1)
        queue_tab.rowconfigure(0, weight=1)
        self.queue_tree = ttk.Treeview(
            queue_tab, columns=("number", "video", "status"), show="headings", selectmode="browse"
        )
        self.queue_tree.heading("number", text="#")
        self.queue_tree.heading("video", text="Video", anchor="w")
        self.queue_tree.heading("status", text="Status", anchor="w")
        self.queue_tree.column("number", width=44, stretch=False, anchor="center")
        self.queue_tree.column("video", width=520, anchor="w")
        self.queue_tree.column("status", width=200, stretch=False, anchor="w")
        self.queue_tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll = ttk.Scrollbar(queue_tab, orient="vertical", command=self.queue_tree.yview)
        tree_scroll.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.queue_tree.configure(yscrollcommand=tree_scroll.set)
        self.queue_tree.bind("<Double-1>", self._open_row)
        ttk.Label(
            queue_tab,
            text="Double-click a finished video to open its folder, or a failed one to see why.",
            style="Hint.TLabel",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.notebook.add(queue_tab, text="Queue")

        log_tab = ttk.Frame(self.notebook, padding=(0, 8, 0, 0))
        log_tab.columnconfigure(0, weight=1)
        log_tab.rowconfigure(0, weight=1)
        self.log_text = tk.Text(
            log_tab,
            height=8,
            wrap="word",
            state="disabled",
            font=("Consolas", 9),
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_tab, orient="vertical", command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns", padx=(4, 0))
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.notebook.add(log_tab, text="Activity log")

    # ------------------------------------------------------------------ new version

    def look_for_update(self) -> None:
        """Find out in the background whether there is a newer version. Only good
        news is shown: the app works the same without an answer."""
        def ask() -> None:
            if version := newer_version():
                self._events.put(("update", version))

        threading.Thread(target=ask, daemon=True).start()

    def _show_update(self, version: str) -> None:
        self.update_button.configure(
            text=f"Version {version} is available",
            command=lambda: self._show_new_version(version))
        self.update_button.grid(row=0, column=1, sticky="ne", padx=(0, 16))

    def _open_download_page(self) -> None:
        if not webbrowser.open(DOWNLOAD_PAGE):
            messagebox.showinfo(
                "Could not open the browser",
                f"The new version is at:\n\n{DOWNLOAD_PAGE}", parent=self.root)

    def _show_new_version(self, version: str) -> None:
        """Download a newer version, and install it once the user says so: with its
        installer, or on Linux by the app itself (see linux_update)."""
        folder, linux = downloads_folder(), sys.platform == "linux"
        dialog = tk.Toplevel(self.root)
        dialog.title("New version")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=(22, 18, 22, 18))
        body.grid(sticky="nsew")
        ttk.Label(body, text=f"{APP_NAME} {version} is available", style="Section.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(
            body,
            text=f"You have {__version__}. Download gets the {'package' if linux else 'installer'} "
            f"from GitHub, saves it in {folder} and checks it against the checksum of the "
            "release. Your models and settings stay.",
            style="Hint.TLabel", wraplength=460, justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))
        # Two lines from the start, so that the buttons stay where they are.
        status = ttk.Label(body, text="\n", style="Hint.TLabel", wraplength=460, justify="left")
        status.grid(row=2, column=0, sticky="w", pady=(16, 0))
        bar = ttk.Progressbar(body, maximum=100, length=460)
        bar.grid(row=3, column=0, sticky="ew", pady=(6, 0))

        stop = threading.Event()
        messages: queue.Queue[tuple[str, object]] = queue.Queue()

        def fetch() -> tuple[str, object]:
            return "ready", download_version(
                version, folder,
                lambda done, total: messages.put(("progress", (done, total))), stop.is_set)

        def work(task: Callable[[], tuple[str, object]]) -> None:
            try:
                messages.put(task())
            except DownloadCancelled:
                messages.put(("failed", "Stopped. It carries on from here next time."))
            except UpdateError as error:
                messages.put(("failed", f"{error} You still have {__version__}."))
            except DownloadError as error:
                messages.put(("failed", str(error)))
            except Exception as error:  # noqa: BLE001 - or the dialog would wait forever
                messages.put(("failed", unexpected(error)))

        def download() -> None:
            stop.clear()
            act_button.configure(state="disabled")
            close_button.configure(text="Stop")
            status.configure(text="Starting…")
            threading.Thread(target=work, args=(fetch,), daemon=True).start()
            follow()

        def follow() -> None:
            """Show what the thread at work reports; only this thread may touch Tk."""
            ended = False
            try:
                while True:
                    kind, payload = messages.get_nowait()
                    if kind == "progress":
                        done, total = payload  # type: ignore[misc]
                        bar.configure(value=done / total * 100)
                        status.configure(text=f"{done / 1e6:.0f} of {total / 1e6:.0f} MB")
                        continue
                    ended = True
                    close_button.configure(text="Close", state="normal")
                    act_button.configure(state="normal")
                    if kind == "ready":
                        self._append_log(f"Downloaded: {payload}")
                        status.configure(
                            text="Downloaded and checked. Install puts it in place of this "
                            f"version in {app_folder()} and opens it." if linux else
                            f"Downloaded and checked. Install closes {APP_NAME} and opens "
                            "the installer. Windows may ask about it first.")
                        act_button.configure(
                            text="Install", command=lambda: install(payload))  # type: ignore
                    elif kind == "prepared":
                        change_over()
                        return
                    else:
                        bar.configure(value=0)
                        status.configure(text=str(payload))
            except queue.Empty:
                pass
            if not ended and dialog.winfo_exists():
                dialog.after(self.POLL_INTERVAL_MS, follow)

        def install(file: Path) -> None:
            if self._working:
                status.configure(text="The queue is still running. Press Install when it has "
                                      "ended.")
                return
            if linux:
                unpack(file)
                return
            try:
                opened = open_installer(file)
            except OSError as error:
                status.configure(text=f"Could not open {file}: {error.strerror or error}")
                return
            if opened:
                self._on_close()

        def unpack(package: Path) -> None:
            app = app_folder()
            if open_elsewhere(app):
                status.configure(text=f"{APP_NAME} is open in another window too. Close that "
                                      "one, then press Install.")
                return

            def try_it() -> tuple[str, object]:
                prepare(package, app)
                return "prepared", None

            act_button.configure(state="disabled")
            close_button.configure(state="disabled")
            status.configure(text="Unpacking the new version and trying it…")
            threading.Thread(target=work, args=(try_it,), daemon=True).start()
            follow()

        def change_over() -> None:
            try:
                put_in_place(app_folder())
            except OSError as error:
                status.configure(text=f"Could not replace the app in {app_folder()}: "
                                      f"{error.strerror or error}. You still have {__version__}.")
                return
            self.start_again = True
            self._on_close()

        def close() -> None:
            if close_button.instate(["disabled"]):
                return  # it is stopping, or being unpacked
            if str(close_button.cget("text")) == "Stop":
                stop.set()
                close_button.configure(state="disabled")
                status.configure(text="Stopping…")
            else:
                dialog.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=4, column=0, sticky="ew", pady=(14, 0))
        buttons.columnconfigure(0, weight=1)
        ttk.Button(buttons, text="What is new", command=self._open_download_page).grid(
            row=0, column=0, sticky="w")
        close_button = ttk.Button(buttons, text="Close", command=close)
        close_button.grid(row=0, column=1)
        act_button = ttk.Button(
            buttons, text="Download", style="Accent.TButton", command=download)
        act_button.grid(row=0, column=2, padx=(8, 0))
        dialog.protocol("WM_DELETE_WINDOW", close)
        self._show_dialog(dialog, act_button)
        dialog.bind("<Escape>", lambda _event: close())

    # ------------------------------------------------------------------ form

    def _report_dependencies(self) -> None:
        if problem := openmp_problem():
            self.status_var.set("OpenMP required")
            self._append_log(problem, "error")
            return
        missing = missing_dependencies(include_downloader=False)
        if missing:
            self._append_log(
                f"Missing: {', '.join(missing)}. See Requirements in README.md.", "error")
            self.status_var.set("Setup required")
        else:
            self._append_log("Ready: faster-whisper and FFmpeg were found.")
        for_links = [name for name in missing_dependencies() if name not in missing]
        if for_links:
            self._append_log(
                f"Links need {' and '.join(for_links)}: press Download… to get them. "
                "Files on this computer work without.")
        if sv_ttk is None:
            self._append_log(f"Tip: `{pip_command('sv-ttk')}`, in {TERMINAL}, gives this "
                             "window a modern look.")

        if self._models:
            names = ", ".join(model.name for model in self._models)
            self._append_log(f"Whisper models found: {names}")
        else:
            # Start stays available: pressing it offers the download.
            self.status_var.set("Download a speech model to begin")
            self._append_log(
                f"No Whisper model in {models_directory()} yet. Press Download… to get one.")

    def _show_sign_in_choice(self) -> None:
        choice = self.sign_in_var.get()
        uses_file = choice == SIGN_IN_FILE
        for widget in (self.cookie_label, self.cookie_entry, self.cookie_button):
            if uses_file:
                widget.grid()
            else:
                widget.grid_remove()
        self.sign_in_hint.configure(text=_SIGN_IN_HINTS.get(choice, _CHROMIUM_HINT))

    def _add_files(self) -> None:
        patterns = " ".join(f"*{extension}" for extension in sorted(MEDIA_EXTENSIONS))
        if os.name != "nt":  # elsewhere *.mp4 does not show the .MP4 of many cameras
            patterns += f" {patterns.upper()}"
        selected = filedialog.askopenfilenames(
            title="Choose audio or video files",
            filetypes=[("Audio and video", patterns), ("All files", "*.*")],
            parent=self.root,
        )
        self._append_lines([str(Path(name)) for name in selected])

    def _add_folder(self) -> None:
        selected = filedialog.askdirectory(
            title="Choose a folder of audio or video files", parent=self.root
        )
        if not selected:
            return
        try:
            files = media_files_in(Path(selected))
        except ValueError as error:
            messagebox.showerror("Could not read the folder", str(error), parent=self.root)
            return
        if not files:
            messagebox.showinfo(
                "No media files",
                f"{Path(selected)} holds no audio or video files. Folders inside it "
                "are not searched.",
                parent=self.root,
            )
            return
        # A course is kept together: its notes go where its videos are, unless the
        # user picked another place or is adding to a queue that has one.
        if (self.directory_var.get() == self._own_save_to
                and not self.links_text.get("1.0", "end").strip()):
            self._own_save_to = str(Path(selected))
            self.directory_var.set(self._own_save_to)
        # One line per file, so a single lesson can still be removed or named.
        self._append_lines([str(file) for file in files])

    def _append_lines(self, lines: list[str]) -> None:
        """Add lines to the end of the videos box, on lines of their own."""
        if not lines:
            return
        current = self.links_text.get("1.0", "end-1c")
        prefix = "\n" if current and not current.endswith("\n") else ""
        self.links_text.insert("end", prefix + "\n".join(lines) + "\n")
        self.links_text.see("end")

    def _choose_directory(self) -> None:
        selected = filedialog.askdirectory(
            title="Choose a folder for the video and transcript",
            initialdir=self.directory_var.get() or None,
        )
        if selected:
            self.directory_var.set(selected)

    def _show_downloads(self, for_links: bool = False) -> None:
        """Pick what to download: speech models, graphics card support, and the
        programs for links, ticked already when a link is waiting for them. What is
        there already can be deleted."""
        dialog = tk.Toplevel(self.root)
        dialog.title("Downloads")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=(22, 18, 22, 18))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        # What there is to download scrolls on a low screen, and the buttons stay.
        form = ScrolledForm(body)
        form.grid(row=0, column=0, sticky="nsew")
        offers = form.inside
        offers.columnconfigure(0, weight=1)

        ttk.Label(offers, text="Speech models", style="Section.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(
            offers,
            text="Downloaded once, then used without the internet. One is enough.",
            style="Hint.TLabel",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 6))

        controls: list[ttk.Widget] = []  # not to be touched during a download
        shown: list[Callable[[], None]] = []
        wanted: list[tuple[tk.BooleanVar, str, Callable]] = []

        def in_words(size: int) -> str:
            return f"{size / 1e9:.1f} GB" if size >= 1e8 else f"{size / 1e6:.0f} MB"

        def offer(row: int, name: str, detail: str, size: int, is_installed: Callable[[], bool],
                  ticked: bool, install: Callable, folder: str) -> ttk.Label:
            """A box to tick for something to download or, once it is there, a button
            to delete it."""
            choice = tk.BooleanVar(value=ticked)
            check = ttk.Checkbutton(offers, text=f"{name} · {in_words(size)}", variable=choice)
            there = ttk.Label(offers)
            remove = ttk.Button(offers, text="Delete", command=lambda: delete(name, folder))
            hint = ttk.Label(offers, text=detail, style="Hint.TLabel")
            hint.grid(row=row + 1, column=0, sticky="w", padx=(28, 0))

            def show() -> None:
                # Without a download of ours, yt-dlp can still be there: the user's own.
                # And with one there can be nothing usable yet, if it was stopped.
                kept = downloaded_size(folder)
                if is_installed():
                    choice.set(False)  # nothing left to do for it
                    check.grid_remove()
                    there.configure(
                        text=f"✓  {name} · {'downloaded' if kept else 'already installed'}")
                    there.grid(row=row, column=0, sticky="w", padx=(6, 0), pady=(4, 0))
                else:
                    there.grid_remove()
                    check.grid(row=row, column=0, sticky="w", pady=(4, 0))
                if kept:
                    remove.grid(row=row, column=1, rowspan=2, sticky="e", padx=(12, 0))
                else:
                    remove.grid_remove()

            show()
            shown.append(show)
            controls.extend((check, remove))
            wanted.append((choice, name, install))
            return hint

        def delete(name: str, folder: str) -> None:
            if not messagebox.askyesno(
                    f"Delete {name}?",
                    f"This frees {in_words(downloaded_size(folder))}. To use it again, it has to "
                    "be downloaded again.", icon="warning", default="no", parent=dialog):
                return
            try:
                delete_download(folder)
            except DownloadError as error:
                status.configure(text=str(error))
            else:
                status.configure(text=f"{name} was deleted.")
                self._append_log(f"Deleted: {name}")
            self._refresh_models()
            for show in shown:
                show()
            fit()

        def have(name: str) -> bool:
            return any(model.name == name for model in self._models)

        for number, model in enumerate(MODELS):
            offer(2 + 2 * number, model.name, model.note, model.size,
                  lambda name=model.name: have(name),
                  not self._models and number == 0,
                  lambda progress, stopped, model=model: install_model(model, progress, stopped),
                  f"models/{model.name}")

        row = 2 + 2 * len(MODELS)
        ttk.Label(offers, text="Graphics card", style="Section.TLabel").grid(
            row=row, column=0, sticky="w", pady=(16, 2))
        card = nvidia_gpu() if GPU_SUPPORT_OFFERED else None
        if card:
            offer(row + 1, f"Support for {card}",
                  "Transcribes many times faster. Comes from NVIDIA, under its own licence.",
                  GPU_PACKAGE.size, gpu_support_installed, self._device() != "cpu",
                  install_gpu_support, "gpu")
        else:
            ttk.Label(
                offers,
                text="No NVIDIA card was found, or its driver is from before 2023. "
                "Transcribing uses the processor, which works too but takes longer."
                if GPU_SUPPORT_OFFERED else
                "Graphics card support is offered on Windows only, for now. "
                "Transcribing uses the processor, which works too but takes longer.",
                style="Hint.TLabel", wraplength=460, justify="left",
            ).grid(row=row + 1, column=0, columnspan=2, sticky="w")

        ttk.Label(offers, text="Links", style="Section.TLabel").grid(
            row=row + 3, column=0, sticky="w", pady=(16, 2))
        links = offer(
            row + 4, "Support for links",
            "The programs yt-dlp and Deno. Not needed for files on this computer.",
            LINK_PROGRAMS_SIZE,
            lambda: not {"yt-dlp", "Deno"} & set(missing_dependencies()),
            for_links, install_link_programs, "programs")

        place = ttk.Frame(body)
        place.grid(row=1, column=0, sticky="ew", pady=(16, 0))
        place.columnconfigure(0, weight=1)
        ttk.Label(place, text="Saved in", style="Section.TLabel").grid(
            row=0, column=0, sticky="w")
        ttk.Label(
            place,
            text=f"{models_directory()}\nOther downloads go into folders beside it." + (
                "\nSet by SLIDELOGUE_DATA." if data_directory_is_fixed() else ""),
            style="Hint.TLabel", wraplength=350, justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(2, 0))
        change_button = ttk.Button(
            place, text="Change…", command=lambda: change(),
            state="disabled" if data_directory_is_fixed() else "normal")
        change_button.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        status = ttk.Label(body, style="Hint.TLabel", wraplength=460, justify="left")
        status.grid(row=2, column=0, sticky="w", pady=(16, 0))
        bar = ttk.Progressbar(body, maximum=100, length=460)
        bar.grid(row=3, column=0, sticky="ew", pady=(6, 0))

        def fit(on_screen_of: tk.Misc = dialog) -> None:
            """After anything that can change how high or wide the window is."""
            dialog.update_idletasks()
            _, top, _, bottom = self._screen_around(on_screen_of)
            others = body.winfo_reqheight() - form.winfo_reqheight()
            form.fit(bottom - top - _DIALOG_FRAME - others, offers.winfo_reqwidth())
            dialog.update_idletasks()
            lowest = max(top, bottom - dialog.winfo_height() - _DIALOG_FRAME)
            if dialog.winfo_y() > lowest:
                dialog.geometry(f"+{dialog.winfo_x()}+{lowest}")

        stop = threading.Event()
        messages: queue.Queue[tuple[str, object]] = queue.Queue()

        def work(chosen: list[tuple[str, Callable]]) -> None:
            try:
                for name, install in chosen:
                    install(lambda done, total, name=name: messages.put(
                        ("progress", (name, done, total))), stop.is_set)
                    messages.put(("installed", name))
                messages.put(("finished", "Everything is downloaded."))
            except DownloadCancelled:
                messages.put(("finished", "Stopped. It carries on from here next time."))
            except DownloadError as error:
                messages.put(("failed", str(error)))
            except Exception as error:  # noqa: BLE001 - or the dialog would wait forever
                messages.put(("failed", unexpected(error)))

        def change() -> None:
            selected = filedialog.askdirectory(
                title="Choose a folder for downloads",
                initialdir=str(data_directory()), parent=dialog)
            if not selected:
                return
            target = location_for(Path(selected))
            if same_folder(str(target), str(data_directory())):
                return
            size = downloaded_bytes()
            move = size and messagebox.askyesnocancel(
                "Move what is there?",
                f"New downloads will go to {target}.\n\nMove the {size / 1e9:.1f} GB "
                "already downloaded there too? Otherwise they stay where they are, and "
                "the app no longer uses them.", parent=dialog)
            if move is None:
                return
            if move:
                begin(lambda: move_location(
                    target, lambda done, total: messages.put(
                        ("progress", ("Moving", done, total))), stop.is_set))
                return
            try:
                change_location(target)
            except DownloadError as error:
                messagebox.showerror("Cannot use this folder", str(error), parent=dialog)
                return
            reopen()

        def reopen() -> None:
            """Afresh, since another place can hold other models."""
            use_own_programs()  # yt-dlp and Deno are among them
            self._append_log(f"Speech models are kept in {models_directory()}")
            self._refresh_models()
            dialog.destroy()
            self._show_downloads()

        def begin(task: Callable[[], list[Path]]) -> None:
            def run() -> None:
                try:
                    messages.put(("moved", task()))
                except DownloadCancelled:
                    messages.put(("finished", "Stopped. Everything is where it was."))
                except DownloadError as error:
                    messages.put(("failed", str(error)))
                except Exception as error:  # noqa: BLE001 - as in work
                    messages.put(("failed", unexpected(error)))

            busy()
            threading.Thread(target=run, daemon=True).start()
            follow()

        def busy() -> None:
            stop.clear()
            for control in controls:
                control.configure(state="disabled")
            start_button.configure(state="disabled")
            change_button.configure(state="disabled")
            close_button.configure(text="Stop")
            status.configure(text="Starting…")

        def start() -> None:
            chosen = [(name, install) for choice, name, install in wanted if choice.get()]
            if not chosen:
                status.configure(text="Tick what to download first.")
                return
            busy()
            threading.Thread(target=work, args=(chosen,), daemon=True).start()
            follow()

        def follow() -> None:
            """Show what the download thread reports; only this thread may touch Tk."""
            ended = False
            try:
                while True:
                    kind, payload = messages.get_nowait()
                    if kind == "progress":
                        name, done, total = payload  # type: ignore[misc]
                        bar.configure(value=done / total * 100)
                        status.configure(
                            text=f"{name}: {done / 1e9:.2f} of {total / 1e9:.2f} GB"
                            if done < total else f"{name}: finishing…")
                    elif kind == "installed":
                        self._append_log(f"Downloaded: {payload}")
                        self._refresh_models()
                    elif kind == "moved":
                        reopen()
                        if payload:
                            folders = sorted({str(file.parent) for file in payload})  # type: ignore
                            messagebox.showinfo(
                                "Moved, but still in use",
                                "The downloads are in the new place. These folders were "
                                "in use, so they are still in the old one too. Delete them "
                                "there when nothing is running:\n\n" + "\n".join(folders),
                                parent=self.root)
                        return
                    else:
                        ended = True
                        finish(str(payload))
            except queue.Empty:
                pass
            if not ended and dialog.winfo_exists():
                dialog.after(self.POLL_INTERVAL_MS, follow)

        def finish(text: str) -> None:
            bar.configure(value=0)
            status.configure(text=text)
            close_button.configure(text="Close", state="normal")
            start_button.configure(state="normal")
            change_button.configure(state="disabled" if data_directory_is_fixed() else "normal")
            for control in controls:
                control.configure(state="normal")
            for show in shown:
                show()
            fit()

        def close() -> None:
            if str(close_button.cget("text")) == "Stop":
                stop.set()
                close_button.configure(state="disabled")
                status.configure(text="Stopping…")
            else:
                dialog.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=4, column=0, sticky="e", pady=(14, 0))
        close_button = ttk.Button(buttons, text="Close", command=close)
        close_button.grid(row=0, column=0)
        start_button = ttk.Button(buttons, text="Download", style="Accent.TButton", command=start)
        start_button.grid(row=0, column=1, padx=(8, 0))
        dialog.protocol("WM_DELETE_WINDOW", close)
        form.follow_wheel_and_keys()
        fit(self.root)  # which it is put over next
        self._show_dialog(dialog, start_button)
        dialog.bind("<Escape>", lambda _event: close())
        if for_links:
            form.show(links)  # the last in the list, and what the window was opened for

    def _device(self) -> str:
        return DEVICES[self.device_var.get()]

    def _choose_device(self) -> None:
        self._show_device_hint()
        self._save_settings()

    def _show_device_hint(self) -> None:
        """Say so if it will be the processor although the graphics card is chosen.

        Not whether there is a card: asking loads NVIDIA's driver into the window, to
        stay there. The Downloads window asks, and says.
        """
        if not GPU_SUPPORT_OFFERED:
            hint = "Graphics cards are used on Windows only, for now."
        elif self._device() == "cpu":
            hint = "Works on any computer, but takes many times longer than an NVIDIA card."
        elif gpu_support_found():
            hint = "If the card cannot do it, the processor takes over."
        else:
            hint = ("Press Download… to get graphics card support. Until then, the processor "
                    "is used.")
        self.device_hint.configure(text=hint)

    def _refresh_models(self) -> None:
        """Offer what is there after a download, a move or a deletion, keeping the
        model already chosen if it still is."""
        self._show_device_hint()
        self._models = installed_models()
        labels = [model.label for model in self._models]
        self.model_combo.configure(values=labels)
        if self.model_var.get() not in labels:
            self.model_var.set(labels[0] if labels else "")
            self.status_var.set("Ready" if labels else "Download a speech model to begin")

    def _paste_cookies(self) -> None:
        """Take the `cookie` header straight from DevTools and sign in with it."""
        dialog = tk.Toplevel(self.root)
        dialog.title("Paste YouTube cookies")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=(22, 18, 22, 18))
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)

        ttk.Label(body, text="Paste the cookie from Chrome", style="Section.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        steps = (
            "1.  In Chrome, open youtube.com signed in with the member account.\n"
            "2.  Press F12 → Network, and click the  log_event?alt=json  request\n"
            "     (check that :authority is www.youtube.com; press F5 if it is missing).\n"
            "3.  Headers → Request Headers → right-click  cookie  → Copy value.\n"
            "4.  Paste it below and choose Save and use."
        )
        ttk.Label(body, text=steps, style="Hint.TLabel", justify="left").grid(
            row=1, column=0, sticky="w", pady=(6, 10)
        )
        text = self._dialog_text(body, width=72, height=7, wrap="char", font=("Consolas", 9))
        text.grid(row=2, column=0, sticky="ew")
        ttk.Label(
            body,
            text=f"Saved to {pasted_cookies_path()}. It is a login: keep it private.",
            style="Hint.TLabel",
            wraplength=560,
        ).grid(row=3, column=0, sticky="w", pady=(6, 0))

        def save() -> None:
            try:
                netscape = pasted_cookies_to_netscape(text.get("1.0", "end"))
                target = pasted_cookies_path()
                write_private(target, netscape)
            except (ValueError, OSError) as error:
                messagebox.showerror("Cannot use these cookies", str(error), parent=dialog)
                return
            count = sum(1 for line in netscape.splitlines() if line and not line.startswith("#"))
            self.cookie_file_var.set(str(target))
            self.sign_in_var.set(SIGN_IN_FILE)
            self._show_sign_in_choice()
            self._save_settings()
            # Never the values themselves: the log is on screen and in screenshots.
            self._append_log(f"Saved {count} pasted cookies; signed in with the cookies file.")
            dialog.destroy()

        buttons = ttk.Frame(body)
        buttons.grid(row=4, column=0, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).grid(row=0, column=0)
        ttk.Button(buttons, text="Save and use", style="Accent.TButton", command=save).grid(
            row=0, column=1, padx=(8, 0)
        )
        self._show_dialog(dialog, text)

    def _dialog_text(self, parent: tk.Misc, **options: object) -> tk.Text:
        """A text box coloured for the current theme, which ttk cannot reach."""
        palette = _PALETTES["dark" if self.dark_var.get() else "light"]
        return tk.Text(
            parent,
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            padx=8,
            pady=6,
            background=palette["field"],
            foreground=palette["text"],
            insertbackground=palette["text"],
            selectbackground=palette["select"],
            selectforeground=palette["text"],
            highlightbackground=palette["border"],
            highlightcolor=palette["focus"],
            **options,
        )

    def _show_dialog(self, dialog: tk.Toplevel, focus: tk.Misc) -> None:
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        # Centre over the main window rather than wherever Windows puts it, but with
        # the buttons at the bottom above the taskbar.
        dialog.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - dialog.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - dialog.winfo_height()) // 3
        left, top, _, bottom = self._screen_around(self.root)
        y = min(y, bottom - dialog.winfo_height() - _DIALOG_FRAME)
        dialog.geometry(f"+{max(x, left)}+{max(y, top)}")
        self._style_title_bar(dialog)
        focus.focus_set()
        dialog.grab_set()

    def _show_prompts(self) -> None:
        """Prompts to paste next to a notes PDF in the user's own AI chat."""
        dialog = tk.Toplevel(self.root)
        dialog.title("Use with an AI model")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=(22, 18, 22, 18))
        body.grid(sticky="nsew")
        body.columnconfigure(1, weight=1)

        ttk.Label(body, text="Turn notes into study material", style="Section.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(body, text=HOW_TO_USE, style="Hint.TLabel", justify="left",
                  wraplength=600).grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 12))

        ttk.Label(body, text="Prompt").grid(row=2, column=0, sticky="w", padx=(0, 14))
        choice = tk.StringVar(value=PROMPTS[0].name)
        combo = ttk.Combobox(body, textvariable=choice, state="readonly",
                             values=[prompt.name for prompt in PROMPTS])
        combo.grid(row=2, column=1, sticky="ew")
        use = ttk.Label(body, style="Hint.TLabel")
        use.grid(row=3, column=1, sticky="w", pady=(4, 8))

        # Editable, so a prompt can be adjusted before it is copied.
        text = self._dialog_text(body, width=80, height=16, wrap="word",
                                 font=("Segoe UI", 10), undo=True)
        text.grid(row=4, column=0, columnspan=2, sticky="ew")

        def show(_event: object = None) -> None:
            prompt = prompt_named(choice.get())
            use.configure(text=prompt.use)
            text.delete("1.0", "end")
            text.insert("1.0", prompt.text)
            copied.configure(text="")

        def copy() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(text.get("1.0", "end-1c"))
            # Kept on the clipboard after this window, or the app, closes.
            self.root.update()
            copied.configure(text="Copied. Paste it into your AI chat.")

        buttons = ttk.Frame(body)
        buttons.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        buttons.columnconfigure(0, weight=1)
        copied = ttk.Label(buttons, style="Hint.TLabel")
        copied.grid(row=0, column=0, sticky="w")
        ttk.Button(buttons, text="Open folder", command=self._open_directory).grid(
            row=0, column=1
        )
        ttk.Button(buttons, text="Close", command=dialog.destroy).grid(
            row=0, column=2, padx=(8, 0)
        )
        ttk.Button(buttons, text="Copy prompt", style="Accent.TButton", command=copy).grid(
            row=0, column=3, padx=(8, 0)
        )

        combo.bind("<<ComboboxSelected>>", show)
        show()
        self._show_dialog(dialog, combo)

    def _choose_cookie_file(self) -> None:
        current = Path(self.cookie_file_var.get().strip() or Path.home() / "Downloads")
        selected = filedialog.askopenfilename(
            title="Choose an exported cookies.txt file",
            initialdir=str(current.parent if current.suffix else current),
            filetypes=(("Cookies file", "*.txt"), ("All files", "*.*")),
        )
        if selected:
            self.cookie_file_var.set(selected)

    def _selected_sign_in(self, youtube: bool = True) -> SignIn:
        choice = self.sign_in_var.get()
        if choice == SIGN_IN_NONE:
            return SignIn()
        if choice == SIGN_IN_FILE:
            text = self.cookie_file_var.get().strip()
            if not text:
                raise ValueError("Choose the cookies.txt file to sign in with.")
            path = Path(text).expanduser()
            problem = cookie_file_problem(path, youtube=youtube)
            if problem:
                raise ValueError(problem)
            return SignIn(cookie_file=path)
        return SignIn(browser=choice.lower())

    def _validated_batch(self) -> tuple[list[BatchItem], PipelineOptions]:
        """Turn the form into a queue plus the settings shared by every item."""
        items = parse_batch_input(self.links_text.get("1.0", "end"))

        override = self.filename_var.get().strip()
        if override:
            if len(items) > 1:
                raise ValueError(
                    "Saved filename applies to a single video only. Clear it, or name "
                    "each line with “| name”."
                )
            if items[0].name is not None:
                raise ValueError(
                    "That line already names itself with “| name”. Clear the Saved "
                    "filename box, or drop the name from the line."
                )
            items = [replace(items[0], name=normalize_filename(override))]

        directory_text = self.directory_var.get().strip()
        if not directory_text:
            raise ValueError("Choose a save folder.")
        save_directory = Path(directory_text).expanduser()
        if save_directory.exists() and not save_directory.is_dir():
            raise ValueError("The save path must be a folder.")

        scenario = scenario_for_label(self.scenario_var.get())
        template = PipelineOptions(
            url="",
            filename="",
            save_directory=save_directory,
            model=self._selected_model_name(),
            language=scenario.language,
            initial_prompt=scenario.initial_prompt,
            device=self._device(),
            sign_in=self._selected_sign_in(any(is_youtube(item.url) for item in items)),
            save_slides=self.save_slides_var.get(),
            slides_presenter=self.slides_presenter_var.get(),
            save_pdf=self.save_pdf_var.get(),
        )
        return items, template

    def _selected_model_name(self) -> str:
        """Translate the dropdown label back into the name Whisper expects."""
        label = self.model_var.get()
        for model in self._models:
            if model.label == label:
                return model.name
        raise ValueError("Choose a Whisper model.")

    # ------------------------------------------------------------------ run

    def _start(self) -> None:
        if self._working:
            return
        if problem := openmp_problem():
            messagebox.showerror("OpenMP required", problem, parent=self.root)
            return
        if not self._models:
            self._show_downloads()
            return
        try:
            items, template = self._validated_batch()
        except ValueError as error:
            messagebox.showerror("Check your input", str(error), parent=self.root)
            return
        # yt-dlp only matters when there is something to download, Deno from YouTube.
        missing = missing_dependencies(needs_downloader(items), has_youtube_links(items))
        if {"yt-dlp", "Deno"} & set(missing):
            self._show_downloads(for_links=True)
            return
        if missing:
            messagebox.showerror(
                "Missing tools",
                f"Missing: {', '.join(missing)}. See Requirements in README.md.",
                parent=self.root,
            )
            return

        skip_existing = self.skip_existing_var.get()
        if not skip_existing and not self._confirm_replacing(items, template):
            return
        # One run per folder, shared with tools/run_queue.py: two would download
        # and transcribe the same videos into the same folders at once.
        try:
            template.save_directory.mkdir(parents=True, exist_ok=True)
            lock = take_lock(template.save_directory)
        except OSError as error:
            messagebox.showerror("Could not use the folder", str(error), parent=self.root)
            return
        if lock is None:
            messagebox.showerror(
                "Folder in use", busy_message(template.save_directory), parent=self.root
            )
            return
        self._lock = lock
        self._lock_timer = self.root.after(LOCK_REFRESH_MS, self._renew_lock)
        self._save_settings()
        self._remember_save_to(template.save_directory,
                               picked=self.directory_var.get() != self._own_save_to)
        template = replace(template, fill_in_slides=self._slides_for_finished(template))

        # Built before Cancel is enabled, so a cancel can never reach a stale
        # runner or land in the gap before the worker starts.
        self._runner = PipelineRunner()
        # Open folder should point into this run, not at what an earlier one made.
        self._last_output = None
        self._set_working(True)
        self._clear_log()
        self._fill_queue(items)
        self._run_directory = template.save_directory
        self.notebook.select(0)
        self._close_run_log()
        self._run_log = RunLog()
        if self._run_log.path:
            self._append_log(f"Log file: {self._run_log.path}")
        self._append_log(f"Base folder: {template.save_directory}")
        self._append_log(f"Sign-in: {template.sign_in.description}")
        self._append_log(f"Content: {self.scenario_var.get()}")
        self._append_log(describe_transcription(template))
        slides = "off"
        if template.save_slides:
            slides = "on, presenter taken out" if template.slides_presenter else "on"
            if not template.fill_in_slides:
                slides += (" for new videos. To add them to finished ones too, switch Save "
                           "slide images off and on")
        self._append_log(f"Slide images: {slides}")
        self._append_log(f"PDF notes: {'on' if template.save_pdf else 'off'}")
        self._append_log(f"Queued {len(items)} video(s).")
        self.status_var.set("Starting")
        self.progress.configure(mode="determinate")
        self.progress_var.set(0)
        self.queue_progress_var.set(0)
        worker = threading.Thread(
            target=self._run_batch, args=(items, template, skip_existing), daemon=True
        )
        worker.start()

    def _confirm_replacing(self, items: list[BatchItem], template: PipelineOptions) -> bool:
        """Warn before overwriting, being honest about what can be checked yet."""
        # Decided with the runner's own rules (folder_owners, other_video_in), so
        # the two cannot drift apart. Names claimed earlier in the batch are not
        # modelled here, so a repeated name can be listed although the runner will
        # give it a fresh folder.
        owners = folder_owners(template.save_directory)
        existing: list[str] = []
        clashing: list[str] = []
        unnamed = 0
        for item in items:
            video_id = source_id(item.url)
            path = local_path(item.url)
            # A file is named after itself, so its folder is known up front.
            name = item.name or owners.get(video_id or "") or (
                sanitize_filename(path.stem) if path else None
            )
            if not name:
                unnamed += 1  # named from its title mid-run
                continue
            options = replace(template, url=item.url, filename=name)
            if item.name and other_video_in(options.output_directory, name, video_id):
                clashing.append(name)  # the runner refuses these; nothing is replaced
            elif (options.output_directory / f"{name}.txt").is_file():
                existing.append(name)

        if not existing and not clashing and not unnamed:
            return True

        def listed(names: list[str]) -> str:
            return ", ".join(names[:5]) + ("…" if len(names) > 5 else "")

        lines = []
        if existing:
            lines.append(
                f"Up to {len(existing)} already have a transcript that will be "
                f"replaced ({listed(existing)})."
            )
        if clashing:
            lines.append(
                f"{len(clashing)} name(s) belong to another video's folder and will "
                f"fail without touching it ({listed(clashing)})."
            )
        if unnamed:
            # These are named from their video title mid-run, so they cannot be
            # checked here, and nothing re-checks them once skipping is off.
            lines.append(
                f"{unnamed} link(s) are named from their video title, so whether "
                "they already exist cannot be checked in advance."
            )
        lines.append("\nSkipping is off, so any existing transcript will be replaced. Continue?")
        return messagebox.askyesno(
            "Replace existing transcripts?", "\n".join(lines), parent=self.root
        )

    def _run_batch(
        self, items: list[BatchItem], template: PipelineOptions, skip_existing: bool
    ) -> None:
        assert self._runner is not None
        try:
            report = self._runner.run_batch(
                items,
                template,
                on_log=lambda line: self._events.put(("log", line)),
                on_stage=lambda stage, percent: self._events.put(("stage", (stage, percent))),
                on_item=lambda index, total, item: self._events.put(
                    ("item", (index, total, item))
                ),
                skip_existing=skip_existing,
                on_outcome=lambda index, outcome: self._events.put(
                    ("outcome", (index, outcome))
                ),
                on_queue=lambda items: self._events.put(("queue", items)),
            )
        except (PipelineError, OSError) as error:
            self._events.put(("error", str(error)))
        except Exception as error:
            # The traceback goes into the run's log, for a bug report.
            self._events.put(("log", traceback.format_exc().rstrip()))
            self._events.put(("error", f"Unexpected error: {error}"))
        else:
            self._events.put(("complete", report))

    def _cancel(self) -> None:
        """Stop the current video and abandon the rest of the queue."""
        if self._runner:
            self.status_var.set("Cancelling…")
            self.cancel_button.configure(state="disabled")
            self._runner.cancel()

    def _process_events(self) -> None:
        try:
            while True:
                event_name, payload = self._events.get_nowait()
                if event_name == "log":
                    self._append_log(str(payload))
                elif event_name == "stage":
                    stage, percent = payload  # type: ignore[misc]
                    self._show_stage(str(stage), percent)
                elif event_name == "queue":
                    # Playlists have become their videos.
                    if len(payload) != len(self.queue_tree.get_children()):  # type: ignore[arg-type]
                        self._append_log(f"Queued {len(payload)} videos.")  # type: ignore[arg-type]
                    self._fill_queue(payload)  # type: ignore[arg-type]
                elif event_name == "item":
                    index, total, item = payload  # type: ignore[misc]
                    self._show_queue_position(index, total, item)
                elif event_name == "outcome":
                    index, outcome = payload  # type: ignore[misc]
                    self._show_outcome(index, outcome)
                elif event_name == "complete":
                    self._handle_complete(payload)  # type: ignore[arg-type]
                elif event_name == "error":
                    self._handle_error(str(payload))
                elif event_name == "update":
                    self._show_update(str(payload))
        except queue.Empty:
            pass
        finally:
            # Even after an error here: without the next poll the window would
            # wait forever for a run that has already ended.
            self.root.after(self.POLL_INTERVAL_MS, self._process_events)

    # ------------------------------------------------------------------ queue view

    def _fill_queue(self, items: list[BatchItem]) -> None:
        self.queue_tree.delete(*self.queue_tree.get_children())
        self._row_outcomes.clear()
        self._current_row = None
        for number, item in enumerate(items, start=1):
            self.queue_tree.insert(
                "", "end", iid=str(number), values=(number, item.name or item.label, "Waiting")
            )

    def _set_row(self, row: str, status: str, tag: str, video: str | None = None) -> None:
        if not self.queue_tree.exists(row):
            return
        number, current_video, _ = self.queue_tree.item(row, "values")
        self.queue_tree.item(row, values=(number, video or current_video, status), tags=(tag,))

    def _show_stage(self, stage: str, percent: int | None) -> None:
        self.status_var.set(stage)
        if percent is None:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress_var.set(percent)

        if self._current_row:
            if stage.startswith("Downloading"):
                label = f"↓  Downloading {percent or 0}%"
            elif stage.startswith("Transcribing"):
                label = "✎  Transcribing…" if percent is None else f"✎  Transcribing {percent}%"
            elif stage.startswith("Saving slide"):
                label = "▣  Saving slide images…"
            elif stage.startswith("Saving PDF"):
                label = "▤  Saving PDF…"
            else:
                label = stage
            self._set_row(self._current_row, label, "active")

    def _show_queue_position(self, index: int, total: int, item: BatchItem) -> None:
        self.queue_var.set(f"Video {index} of {total}")
        # Fill by items finished, so the bar reflects the queue, not the current video.
        self.queue_progress_var.set(int((index - 1) / total * 100))
        self._current_row = str(index)
        self._set_row(self._current_row, "…  Starting", "active")
        self.queue_tree.see(self._current_row)

    def _show_outcome(self, index: int, outcome: ItemOutcome) -> None:
        row = str(index)
        self._row_outcomes[row] = outcome
        # A failure before the title was read is named by its link; keep the
        # link the row already shows rather than repeating it.
        video = outcome.name if outcome.name != outcome.item.label else None
        self._set_row(row, _STATUS_LABELS[outcome.status], outcome.status.value, video)
        if self._current_row == row:
            self._current_row = None

    def _open_row(self, event: tk.Event) -> None:
        row = self.queue_tree.identify_row(event.y)
        outcome = self._row_outcomes.get(row)
        if outcome is None:
            return
        if outcome.status is ItemStatus.FAILED:
            messagebox.showerror("Why this video failed", outcome.message, parent=self.root)
            return
        if outcome.result:
            self._open_path(outcome.result.transcript_path.parent)
        elif self._run_directory is not None and outcome.status is ItemStatus.SKIPPED:
            self._open_path(self._run_directory / outcome.name)

    # ------------------------------------------------------------------ finish

    def _handle_complete(self, report: BatchReport) -> None:
        self._set_working(False)
        self._release_lock()
        failures = [o for o in report.outcomes if o.status is ItemStatus.FAILED]
        if report.cancelled:
            self._show_stage("Cancelled", 0)
        elif failures:
            # Not "Complete" at 100%: the bar would claim work that never happened.
            succeeded = len(report.outcomes) - len(failures)
            self._show_stage(
                "Finished with errors",
                int(succeeded / len(report.outcomes) * 100) if report.outcomes else 0,
            )
        else:
            self._show_stage("Complete", 100)
        self.queue_progress_var.set(0 if report.cancelled else 100)
        self.queue_var.set("")
        self._current_row = None
        # Rows the queue never reached would otherwise say "Waiting" forever.
        for row in self.queue_tree.get_children():
            if row not in self._row_outcomes:
                self._set_row(row, "Not started", "cancelled")

        for outcome in report.outcomes:
            if outcome.status is ItemStatus.DONE and outcome.result:
                self._append_log(f"  ✓ {outcome.name} -> {outcome.result.transcript_path}")
                self._last_output = outcome.result.transcript_path.parent
            elif outcome.status is ItemStatus.SKIPPED:
                self._append_log(f"  – {outcome.name} (already transcribed)")
                # Open folder shows it too.
                if self._run_directory is not None:
                    self._last_output = self._run_directory / outcome.name
            elif outcome.status is ItemStatus.CANCELLED:
                self._append_log(f"  ■ {outcome.name} (cancelled part-way)")
            else:
                self._append_log(f"  ✗ {outcome.name}: {outcome.message}", "error")
        self._append_log(report.summary())
        self._close_run_log()

        body = report.summary()
        if failures:
            body += "\n\nFailed:\n" + "\n".join(
                f"• {o.name}: {o.message}" for o in failures[:5]
            )
        if report.cancelled:
            messagebox.showwarning("Cancelled", body, parent=self.root)
        elif failures:
            messagebox.showwarning("Finished with errors", body, parent=self.root)
        else:
            messagebox.showinfo("Transcription complete", body, parent=self.root)

    def _handle_error(self, message: str) -> None:
        self._set_working(False)
        self._release_lock()
        self.progress.stop()
        self.progress.configure(mode="determinate")
        # Otherwise "Video 7 of 20" and a part-filled queue bar outlive the run.
        self.queue_var.set("")
        self.queue_progress_var.set(0)
        self.status_var.set("Failed")
        self._append_log(f"ERROR: {message}", "error")
        self._close_run_log()
        self.notebook.select(1)
        messagebox.showerror("Could not complete the task", message, parent=self.root)

    def _release_lock(self) -> None:
        if self._lock_timer is not None:
            self.root.after_cancel(self._lock_timer)
            self._lock_timer = None
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def _remembered_slides_folder(self) -> str:
        """The folder Save slide images is remembered for, after this session.

        Ticked: the current folder. Unticked in that same folder: forgotten.
        Unticked anywhere else says nothing about that folder, so it is kept.
        """
        current = self.directory_var.get().strip()
        if self.save_slides_var.get():
            self._slides_folder = current
        elif self._same_folder(self._slides_folder, current):
            self._slides_folder = ""
        return self._slides_folder

    @staticmethod
    def _remember_save_to(directory: Path, picked: bool) -> None:
        remember_save_directory(directory, picked)

    def _choose_slides(self) -> None:
        # Saved at once, so a later change of folder (or a crash) cannot lose it.
        self._slides_folders.choose(self.directory_var.get(), self.save_slides_var.get())
        self._save_settings()

    def _slides_for_finished(self, template: PipelineOptions) -> bool:
        """Whether videos that are skipped as finished get slide images too.

        Only where the user asked for images: they are on from the start, and in
        a folder of many finished videos that would be hours of work nobody
        expects. A folder with nothing finished in it counts as asked for, so a
        run that is cut short still fills in what it missed.
        """
        chosen = self._slides_folders.chosen(template.save_directory)
        if chosen is None and template.save_slides and not has_transcripts(
                template.save_directory):
            self._slides_folders.choose(template.save_directory, True)
            return True
        return chosen is True

    def _choose_presenter(self) -> None:
        self._presenter_folders.choose(self.directory_var.get(), self.slides_presenter_var.get())

    def _follow_folder(self) -> None:
        """Set both slide switches to what is remembered for the folder now chosen."""
        folder = self.directory_var.get()
        self.save_slides_var.set(self._slides_folders.default(folder))
        self.slides_presenter_var.set(self._presenter_folders.default(folder))

    def _renew_lock(self) -> None:
        """Renew the folder lock while a run holds it, for other computers
        sharing the folder, which can judge it only by its age."""
        if self._lock is None:
            return
        self._lock.refresh()
        self._lock_timer = self.root.after(LOCK_REFRESH_MS, self._renew_lock)

    @staticmethod
    def _same_folder(first: str, second: str) -> bool:
        return same_folder(first, second)

    def _set_working(self, working: bool) -> None:
        self._working = working
        input_state = "disabled" if working else "normal"
        combo_state = "disabled" if working else "readonly"
        for widget in (
            self.links_text,
            self.add_files_button,
            self.add_folder_button,
            self.filename_entry,
            self.directory_entry,
            self.browse_button,
            self.download_button,
            self.cookie_entry,
            self.cookie_button,
            self.paste_button,
            self.skip_existing_check,
            self.save_slides_check,
            self.slides_presenter_check,
            self.save_pdf_check,
        ):
            widget.configure(state=input_state)
        for combo in (self.model_combo, self.device_combo, self.scenario_combo, self.sign_in_combo):
            combo.configure(state=combo_state)
        self.start_button.configure(state=input_state)
        self.cancel_button.configure(state="normal" if working else "disabled")

    def _folder_to_open(self) -> Path:
        """The last video this run finished, else the base folder in the form.

        The finished folder only counts while it still sits in that base folder:
        once the user picks another one, that is what they expect to see.
        """
        base_directory = Path(self.directory_var.get().strip()).expanduser()
        last = self._last_output
        if last and last.parent == base_directory and last.is_dir():
            return last
        return base_directory

    def _open_course_notes(self) -> None:
        """The page with every lecture in the base folder, in the browser."""
        page = site_path(Path(self.directory_var.get().strip()).expanduser())
        if not page.is_file():
            messagebox.showinfo(
                "No course notes yet",
                f"There is no {page.name} in {page.parent}. It is made when a run ends.",
                parent=self.root)
            return
        self._open_file(page)

    def _open_directory(self) -> None:
        self._open_path(self._folder_to_open())

    def _open_path(self, directory: Path) -> None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            messagebox.showerror("Could not open folder", str(error), parent=self.root)
            return
        self._open_file(directory)

    def _open_file(self, path: Path) -> None:
        """Open a file or folder in the program Windows has for it."""
        try:
            if os.name == "nt":
                os.startfile(path)  # type: ignore[attr-defined]
            elif os.uname().sysname == "Darwin":
                subprocess.Popen(("open", str(path)))
            else:
                subprocess.Popen(("xdg-open", str(path)))
        except OSError as error:
            messagebox.showerror("Could not open it", str(error), parent=self.root)

    def _append_log(self, message: str, tag: str | None = None) -> None:
        if tag is None and message.startswith(("ERROR", "  ✗")):
            tag = "error"
        elif tag is None and message.startswith("  ✓"):
            tag = "success"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{message}\n", (tag,) if tag else ())
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        if self._run_log is not None:
            self._run_log.write(message)

    def _close_run_log(self) -> None:
        if self._run_log is not None:
            self._run_log.close()
            self._run_log = None

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _save_settings(self) -> None:
        save_settings(
            {
                "sign_in": self.sign_in_var.get(),
                "cookie_file": self.cookie_file_var.get().strip(),
                "theme": "dark" if self.dark_var.get() else "light",
                "scenario": self.scenario_var.get(),
                "save_slides_folder": self._remembered_slides_folder(),
                "device": self._device(),
                "save_pdf": "1" if self.save_pdf_var.get() else "0",
            }
        )

    def _on_close(self) -> None:
        if self._working:
            should_close = messagebox.askyesno(
                "Cancel current task?",
                "A download or transcription is running. Cancel it and close the app?",
                parent=self.root,
            )
            if not should_close:
                return
            if self._runner:
                self._runner.cancel()
        self._save_settings()
        self._close_run_log()
        self._release_lock()
        self.root.destroy()


def main() -> None:
    use_own_programs()
    hold_running_mark()
    root = tk.Tk()
    root.report_callback_exception = lambda *error: report_unexpected(root, *error)
    app = SlidelogueApp(root)
    if packaged():  # the source is updated with git
        app.look_for_update()
    root.mainloop()
    if app.start_again:
        start_again(app_folder())


def unexpected(error: Exception) -> str:
    """What to say about an error nobody expected, caught in a background
    thread: its traceback is kept in errors.log, and the message says where."""
    path = record_error(traceback.format_exc())
    where = f" (details in {path})" if path is not None else ""
    return f"Unexpected error: {error}{where}"


def report_unexpected(root: tk.Misc, kind: type[BaseException], error: BaseException,
                      trace: object) -> None:
    """Tell the user about an error in the window's own code, and keep its details.

    Tk's default prints them to a console the installed app does not have, so a
    button that failed would just seem to do nothing.
    """
    details = "".join(traceback.format_exception(kind, error, trace))  # type: ignore[arg-type]
    path = record_error(details)
    message = f"{kind.__name__}: {error}"
    if path is not None:
        message += (f"\n\nThe details are in {path}. Review it for private information "
                    "before sharing an excerpt.")
    try:
        messagebox.showerror("Something went wrong", message, parent=root)
    except tk.TclError:  # the window is already gone
        pass
