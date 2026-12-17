"""Make slidelogue/slidelogue.ico from the two drawings beside this file, and
slidelogue.png, its largest size, for Linux.

    python installer/icon/make_icon.py

Only needed after changing a drawing. icon-small.svg, with fewer and thicker
shapes, is for the sizes at which the other one blurs. Needs Edge and ffmpeg.
"""

import os
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ICON = HERE.parents[1] / "slidelogue" / "slidelogue.ico"
PNG = ICON.with_suffix(".png")
EDGE = Path(os.environ["ProgramFiles(x86)"], "Microsoft", "Edge", "Application", "msedge.exe")
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def drawn(size: int, folder: Path) -> Path:
    """The drawing as a PNG of this size, with a transparent background."""
    name = "icon-small.svg" if size < 32 else "icon.svg"
    page, picture = folder / "page.html", folder / f"{size}.png"
    page.write_text(
        '<body style="margin:0"><img style="display:block" '
        f'src="{(HERE / name).as_uri()}" width="{size}" height="{size}">', encoding="utf-8")
    subprocess.run(
        [EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars",
         "--force-device-scale-factor=1", "--default-background-color=00000000",
         f"--user-data-dir={folder / 'profile'}", "--window-size=600,600",
         f"--screenshot={picture}", page.as_uri()], check=True, capture_output=True)
    return picture


def image(size: int, folder: Path) -> bytes:
    picture = drawn(size, folder)
    crop = ["ffmpeg", "-v", "error", "-i", picture, "-vf", f"crop={size}:{size}:0:0"]
    if size == 256:
        return subprocess.run([*crop, "-c:v", "png", "-f", "image2pipe", "-"],
                              check=True, capture_output=True).stdout
    # Tk reads the smaller ones only as bitmaps: bottom row first, then a mask
    # that the transparency in the pixels makes unnecessary.
    pixels = subprocess.run([*crop[:-1], crop[-1] + ",vflip", "-pix_fmt", "bgra",
                             "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    mask = bytes((size + 31) // 32 * 4 * size)
    return struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(pixels + mask),
                       0, 0, 0, 0) + pixels + mask


def main() -> None:
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        images = [image(size, Path(folder)) for size in SIZES]
    header, at = struct.pack("<HHH", 0, 1, len(SIZES)), 6 + 16 * len(SIZES)
    for size, data in zip(SIZES, images):
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), at)
        at += len(data)
    ICON.write_bytes(header + b"".join(images))
    PNG.write_bytes(images[SIZES.index(256)])
    print(f"{ICON} ({at / 1000:.0f} KB) and {PNG.name}")


if __name__ == "__main__":
    main()
