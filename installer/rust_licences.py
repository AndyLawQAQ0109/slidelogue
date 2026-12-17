"""Collect the licences of the Rust libraries compiled into tokenizers.

    build/venv/Scripts/python.exe installer/rust_licences.py

Run it after changing the version of tokenizers in installer/requirements.txt, and
commit the file it writes: installer/licences/tokenizers-<version>.txt, which build.py
puts into the app. The package lists what it holds but brings no licences, so they are
read from the sources on crates.io, some from the top of a source file. Nothing from
those is unpacked or run.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import json
import re
import tarfile
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LICENCES = Path(__file__).resolve().parent / "licences"
_NAMES = re.compile(r"(un)?licen[cs]e|copying|copyright|notice", re.IGNORECASE)
_SOURCE = (".rs", ".c", ".cpp", ".h", ".hpp", ".hxx", ".py", ".toml")
_NOT_BUILT_IN = re.compile(r"(tests?|benches|examples|src/doc|oniguruma/(test|sample|harnesses))/")
# From the first words of a licence to its last, or to the end of the comment.
_GRANT = re.compile(
    r"^[^\n]*\b(permission (is|to)|redistribution)\b.*?"
    r"(\bSUCH DAMAGE\.|IN THE SOFTWARE\.|notice\s+is preserved\.|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL)


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "licence-collector"})
    with urllib.request.urlopen(request, timeout=60) as answer:
        return answer.read()


def crate(name: str, version: str) -> bytes:
    """The source of a library, checked against the index of crates.io."""
    lower = name.lower()
    folder = {1: "1", 2: "2", 3: f"3/{lower[0]}"}.get(len(lower), f"{lower[:2]}/{lower[2:4]}")
    listed = [json.loads(line) for line in
              fetch(f"https://index.crates.io/{folder}/{lower}").decode("utf-8").splitlines()]
    checksum = next(entry["cksum"] for entry in listed if entry["vers"] == version)
    data = fetch(f"https://static.crates.io/crates/{name}/{name}-{version}.crate")
    if hashlib.sha256(data).hexdigest() != checksum:
        raise SystemExit(f"{name} {version} is not what crates.io says it is.")
    return data


def licence_texts(data: bytes) -> dict[str, str]:
    """The licence files in a library's source, by their path in it."""
    found = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for entry in archive:
            path = entry.name.split("/", 1)[-1]
            name = path.rsplit("/", 1)[-1]
            if entry.isfile() and _NAMES.search(name) and not name.lower().endswith(_SOURCE):
                found[path] = archive.extractfile(entry).read().decode("utf-8", "replace")
    return found


def comments(source: str) -> Iterator[str]:
    """Each comment in C, C++ or Rust source, without the signs that mark it."""
    lines: list[str] = []
    inside = False
    for line in [*source.splitlines(), ""]:
        start = line.strip()
        if inside or start.startswith(("//", "/*")):
            inside = (inside or start.startswith("/*")) and "*/" not in start
            lines.append(re.sub(r"^[\s/*!-]+|[\s*/]+$", "", line))
        elif lines:
            yield "\n".join(lines).strip()
            lines = []


def notices_in_source(data: bytes, known: str) -> dict[str, str]:
    """Licences of code taken from others that stand only at the top of that code, by
    the first file that has them. `known` is what the licence files already say."""
    found: dict[str, tuple[str, list[str], str]] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for entry in archive:
            path = entry.name.split("/", 1)[-1]
            if not (entry.isfile() and path.endswith(_SOURCE)) or _NOT_BUILT_IN.match(path):
                continue
            text = archive.extractfile(entry).read().decode("utf-8", "replace")
            for comment in comments(text):
                grant = _GRANT.search(comment)
                owners = [same(line) for line in comment.splitlines()
                          if line.lower().startswith("copyright (c)")]
                if not (grant and owners):
                    continue
                _, all_owners, _ = found.setdefault(same(grant[0]), (path, [], grant[0].strip()))
                all_owners += [owner for owner in dict.fromkeys(owners)
                               if owner not in all_owners and owner not in known]
    return {path: "\n".join(owners) + "\n\n" + grant
            for path, owners, grant in found.values() if owners}


def same(text: str) -> str:
    """Equal for texts that differ only in how their lines are broken."""
    return " ".join(text.split())


def document(parts: list[tuple[str, str, dict[str, str]]]) -> str:
    """All of it as one text: first the libraries, as (title, licence, texts by file),
    then each text once, with the libraries it belongs to."""
    texts: dict[str, tuple[str, list[str]]] = {}
    for title, _, files in parts:
        for path, text in files.items():
            texts.setdefault(same(text), (text, []))[1].append(f"{title}: {path}")
    lines = ["Compiled into tokenizers are the Rust libraries below, and Rust's standard library",
             "(https://github.com/rust-lang/rust, MIT OR Apache-2.0). Their licences follow.", ""]
    lines += [f"  {title} ({licence})" for title, licence, _ in parts]
    for text, owners in texts.values():
        lines += ["", "-" * 78, *owners, "-" * 78, "", text.replace("\r\n", "\n").strip("\n")]
    return "\n".join(line.rstrip() for line in "\n".join(lines).splitlines()) + "\n"


def main() -> None:
    package = importlib.metadata.distribution("tokenizers")
    listed = next(file for file in package.files or () if file.name.endswith(".cyclonedx.json"))
    libraries = [entry for entry in json.loads(listed.locate().read_text("utf-8"))["components"]
                 if entry.get("scope") != "excluded"]  # those only help to compile it
    with ThreadPoolExecutor(8) as pool:
        sources = list(pool.map(lambda entry: crate(entry["name"], entry["version"]), libraries))

    def repository(entry: dict) -> str:
        return next((place["url"] for place in entry.get("externalReferences", ())
                     if place["type"] == "vcs"), entry["name"])

    texts = [licence_texts(data) for data in sources]
    parts = []
    for entry, data, files in zip(libraries, sources, texts):
        title = f"{entry['name']} {entry['version']}"
        # One of several from the same place may leave its licence to the others.
        files = files or next((other for sibling, other in zip(libraries, texts)
                               if other and repository(sibling) == repository(entry)), {})
        if not files:
            raise SystemExit(f"{title} comes without its licence. Look at {repository(entry)}.")
        licence = " AND ".join(one.get("expression") or one["license"].get("id")
                               or one["license"]["name"] for one in entry["licenses"])
        if re.search(r"\bGPL|AGPL", licence):
            raise SystemExit(f"{title} is under {licence}, which may not be shipped.")
        parts.append((title, licence, files | notices_in_source(
            data, same("\n".join(files.values())))))
    target = LICENCES / f"tokenizers-{package.version}.txt"
    for old in LICENCES.glob("tokenizers-*.txt"):
        old.unlink()
    target.write_text(document(parts), encoding="utf-8", newline="\n")
    print(f"{target}: {len(parts)} libraries")


if __name__ == "__main__":
    main()
