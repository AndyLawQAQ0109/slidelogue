"""One page for a whole folder of lectures: `Course notes.html`.

Every video folder with timed subtitles becomes a chapter, in Explorer's order,
with its slides and what was said on each. A search box filters the whole
course as you type. The page is a single file in the base folder that links to
the slide images where they are, so it opens from disk in any browser, with
nothing to install and nothing sent anywhere.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .notes import Section, introduction, load_sections, sections_html

SITE_NAME = "Course notes.html"


@dataclass(frozen=True)
class Lecture:
    name: str
    sections: list[Section]
    # The lecture's video, up to the second to start at; None when it has none.
    video: str | None = None


def natural_key(name: str) -> list[object]:
    """`Lesson 2` before `Lesson 10`, as Explorer sorts them."""
    return [int(part) if part.isdecimal() else part.casefold()
            for part in re.split(r"(\d+)", name)]


def find_lectures(
    base: Path, video_link: Callable[[Path], str | None] = lambda folder: None
) -> list[Lecture]:
    """The video folders directly in `base` that have subtitles to show."""
    try:
        folders = [entry for entry in base.iterdir() if entry.is_dir()]
    except OSError:
        return []
    lectures = []
    for folder in sorted(folders, key=lambda entry: natural_key(entry.name)):
        try:
            sections = load_sections(folder, folder.name)
        except (OSError, ValueError):
            continue  # one unreadable folder must not cost the whole page
        if not sections:
            continue
        try:
            video = video_link(folder)
        except (OSError, ValueError):  # a recording out of reach: no reason to leave it out
            video = None
        lectures.append(Lecture(folder.name, sections, video))
    return lectures


_STYLE = """
:root { --text: #1c1c1c; --muted: #5f5f5f; --line: #d6d6d6; --page: #ffffff;
        --side: #f5f5f5; --accent: #005fb8; --hit: #fff3b0; }
@media (prefers-color-scheme: dark) {
  :root { --text: #f3f3f3; --muted: #a6a6a6; --line: #3f3f3f; --page: #1e1e1e;
          --side: #252525; --accent: #57c8ff; --hit: #5c4b00; }
}
* { box-sizing: border-box; }
body { margin: 0; font-family: "Segoe UI", "Microsoft YaHei", "Yu Gothic",
       "Malgun Gothic", sans-serif; line-height: 1.55; color: var(--text);
       background: var(--page); }
nav { position: fixed; top: 0; bottom: 0; left: 0; width: 300px; overflow-y: auto;
      padding: 20px 16px; background: var(--side); border-right: 1px solid var(--line); }
nav h1 { font-size: 18px; margin: 0 0 12px; }
nav input { width: 100%; padding: 8px 10px; font: inherit; color: var(--text);
            background: var(--page); border: 1px solid var(--line); border-radius: 6px; }
nav .count { color: var(--muted); font-size: 12px; margin: 6px 0 14px; min-height: 1em; }
nav ol { padding-left: 22px; margin: 0; }
nav li { margin: 4px 0; }
nav a { color: var(--text); text-decoration: none; }
nav a:hover { color: var(--accent); }
nav li.hidden { opacity: .35; }
main { margin-left: 300px; padding: 28px 40px 80px; max-width: 1040px; }
.intro { color: var(--muted); font-size: 13px; }
article { border-top: 1px solid var(--line); padding-top: 8px; margin-top: 28px; }
article > h2 { font-size: 24px; margin: 8px 0 4px; }
section h2 { font-size: 16px; margin: 22px 0 8px; }
img { display: block; max-width: 100%; border: 1px solid var(--line); margin: 0 0 10px; }
.warning { font-style: italic; color: var(--muted); font-size: 13px; }
p { margin: 0 0 8px; }
p.hit { background: var(--hit); }
time { color: var(--muted); font-family: Consolas, monospace; font-size: 12px;
       margin-right: 8px; }
p a { text-decoration: none; }
p a:hover time { color: var(--accent); text-decoration: underline; }
.hidden { display: none; }
@media print { nav { display: none; } main { margin: 0; } }
"""

# Filters paragraphs, then whole slides and lectures, by every word typed.
_SCRIPT = """
const box = document.getElementById("search");
const count = document.getElementById("count");
const lectures = [...document.querySelectorAll("article")];
const links = [...document.querySelectorAll("nav li")];
box.addEventListener("input", () => {
  const words = box.value.toLowerCase().split(/\\s+/).filter(Boolean);
  const matches = (text) => words.every((word) => text.toLowerCase().includes(word));
  let found = 0;
  lectures.forEach((lecture, index) => {
    let any = false;
    lecture.querySelectorAll("section").forEach((section) => {
      let hits = 0;
      section.querySelectorAll("p:not(.warning)").forEach((p) => {
        const hit = words.length > 0 && matches(p.textContent);
        p.classList.toggle("hit", hit);
        if (hit) hits++;
      });
      const show = !words.length || hits > 0 || matches(section.querySelector("h2").textContent);
      section.classList.toggle("hidden", !show);
      found += hits;
      any = any || show;
    });
    lecture.classList.toggle("hidden", !any);
    links[index].classList.toggle("hidden", !any);
  });
  count.textContent = words.length ? `${found} matching paragraph${found === 1 ? "" : "s"}` : "";
});
"""


def render_site(title: str, lectures: list[Lecture]) -> str:
    escape = html.escape
    parts = [
        "<!doctype html>",
        '<html><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{escape(title)}</title>",
        f"<style>{_STYLE}</style></head><body>",
        "<nav>",
        f"<h1>{escape(title)}</h1>",
        '<input id="search" type="search" placeholder="Search the whole course" '
        'autocomplete="off">',
        '<div id="count" class="count"></div>',
        "<ol>",
        *(f'<li><a href="#lecture-{number}">{escape(lecture.name)}</a></li>'
          for number, lecture in enumerate(lectures, start=1)),
        "</ol>",
        "</nav>",
        "<main>",
        f'<p class="intro">{len(lectures)} lecture{"" if len(lectures) == 1 else "s"}. '
        f"{escape(introduction([s for lecture in lectures for s in lecture.sections]))}</p>",
    ]
    for number, lecture in enumerate(lectures, start=1):
        parts.append(f'<article id="lecture-{number}"><h2>{escape(lecture.name)}</h2>')
        parts += sections_html(
            lecture.sections, folder=lecture.name, lazy=True, video=lecture.video)
        parts.append("</article>")
    parts += ["</main>", f"<script>{_SCRIPT}</script>", "</body></html>"]
    return "\n".join(parts) + "\n"


def site_path(base: Path) -> Path:
    return base / SITE_NAME


def write_site(
    base: Path, video_link: Callable[[Path], str | None] = lambda folder: None
) -> Path | None:
    """Write `Course notes.html` into `base`. None, and nothing written, when no
    folder in it has subtitles yet. Written whole or not at all.

    `video_link` says where a folder's video can be opened at a given second."""
    lectures = find_lectures(base, video_link)
    if not lectures:
        return None
    target = site_path(base)
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(render_site(base.name or str(base), lectures), encoding="utf-8")
    partial.replace(target)
    return target
