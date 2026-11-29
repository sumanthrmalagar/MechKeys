"""Tray icon rendering for the MechKeys M Key mark.

The mark is drawn from primitives rather than a bundled image so it stays
crisp in an ``--onefile`` build and can be regenerated on any platform.
Full icon: bone keycap face, orange die-cut rim, black backing, geometric M.
Small cut: thicker rim, no backing, larger face, for the tray and 16-32 px
icons.
Muted: the same cap with a dim legend and a bone-keylined red slash.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

log = logging.getLogger(__name__)

ICON_SIZE = 256
_MASTER = 1024

BONE = (225, 213, 189, 255)
BONE_MUTED = (196, 190, 176, 255)
ORANGE = (236, 77, 38, 255)
INK = (10, 10, 10, 255)
INK_MUTED = (94, 89, 82, 255)
MUTED_RED = (217, 45, 32, 255)


@dataclass(frozen=True)
class TrayIcons:
    on: Image.Image
    off: Image.Image
    ico_path: Path
    png_path: Path | None = None

    @property
    def shortcut_icon(self) -> Path:
        if sys.platform.startswith("linux") and self.png_path and self.png_path.exists():
            return self.png_path
        return self.ico_path


# Outer cap, backing, face and M, all on a 256-unit grid. These are the same
# coordinates as assets/brand/mechkeys-symbol.svg.
_CAP = (19, 28, 227, 216)
_CAP_RADII = (38, 58, 58, 38)
_BACKING = (29, 40, 237, 228)
_FACE = (32, 41, 214, 203)
_FACE_RADII = (26, 44, 44, 26)
_M_POINTS = (
    (63, 174),
    (63, 70),
    (89, 70),
    (123, 130),
    (157, 70),
    (183, 70),
    (183, 174),
    (157, 174),
    (157, 110),
    (123, 166),
    (89, 110),
    (89, 174),
)

# The small cut trades the backing for a thicker rim and a larger face so the
# mark still reads at a 16 px tray size. Same M, shifted into the new centre.
_SMALL_CAP = (16, 16, 240, 240)
_SMALL_FACE = (38, 38, 218, 218)
_SMALL_M_POINTS = tuple((x + 5, y + 6) for x, y in _M_POINTS)


def _rounded_shape(draw: ImageDraw.ImageDraw, box, radii, fill, scale: float) -> None:
    """Filled rounded rectangle with independent corner radii."""
    x0, y0, x1, y1 = (round(value * scale) for value in box)
    rtl, rtr, rbr, rbl = (round(value * scale) for value in radii)

    # Bands cover the straight edges; four pie slices fill the corners.
    draw.rectangle((x0 + rtl, y0, x1 - rtr, y1), fill=fill)
    draw.rectangle((x0, y0 + rtl, x1, y1 - rbl), fill=fill)
    draw.pieslice((x0, y0, x0 + 2 * rtl, y0 + 2 * rtl), 180, 270, fill=fill)
    draw.pieslice((x1 - 2 * rtr, y0, x1, y0 + 2 * rtr), 270, 360, fill=fill)
    draw.pieslice((x1 - 2 * rbr, y1 - 2 * rbr, x1, y1), 0, 90, fill=fill)
    draw.pieslice((x0, y1 - 2 * rbl, x0 + 2 * rbl, y1), 90, 180, fill=fill)


def _render(active: bool, compact: bool = False) -> Image.Image:
    """Render one variant at 1024 px; callers downsample to the real size."""
    image = Image.new("RGBA", (_MASTER, _MASTER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    scale = _MASTER / 256

    if compact:
        _rounded_shape(draw, _SMALL_CAP, (52, 52, 52, 52), ORANGE, scale)
        _rounded_shape(draw, _SMALL_FACE, (30, 30, 30, 30), BONE if active else BONE_MUTED, scale)
        points = _SMALL_M_POINTS
    else:
        _rounded_shape(draw, _BACKING, _CAP_RADII, INK, scale)
        _rounded_shape(draw, _CAP, _CAP_RADII, ORANGE, scale)
        _rounded_shape(draw, _FACE, _FACE_RADII, BONE if active else BONE_MUTED, scale)
        points = _M_POINTS

    draw.polygon(
        [(round(x * scale), round(y * scale)) for x, y in points],
        fill=INK if active else INK_MUTED,
    )

    if not active:
        # A bone gutter keeps the red slash legible over the ink M and rim.
        start, end = (54, 210), (202, 46)
        draw.line(
            (round(start[0] * scale), round(start[1] * scale),
             round(end[0] * scale), round(end[1] * scale)),
            fill=BONE,
            width=round(32 * scale),
        )
        draw.line(
            (round(start[0] * scale), round(start[1] * scale),
             round(end[0] * scale), round(end[1] * scale)),
            fill=MUTED_RED,
            width=round(20 * scale),
        )

    return image


def _resize(master: Image.Image, size: int) -> Image.Image:
    return master.resize((size, size), Image.Resampling.LANCZOS)


def build_icon(active: bool = True, compact: bool = False, size: int = ICON_SIZE) -> Image.Image:
    """Return the tray image at ``size`` px (256 by default)."""
    return _resize(_render(active=active, compact=compact), size)


def ensure_icons(folder: Path) -> TrayIcons:
    """Build tray images and write the multi-size .ico and 256 px .png."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    ico_path = folder / "mechkeys.ico"
    png_path = folder / "mechkeys.png"

    full_on = _render(active=True)
    small_on = _render(active=True, compact=True)
    small_off = _render(active=False, compact=True)

    # The tray is almost always 16-32 px, so it uses the compact cut. File
    # icons and the .png shortcut keep the full die-cut backing.
    on = _resize(small_on, ICON_SIZE)
    off = _resize(small_off, ICON_SIZE)
    full = _resize(full_on, ICON_SIZE)

    # 256/128/64/48 carry the die-cut backing; 32 and below use the thicker
    # small cut so Explorer and the taskbar keep a readable rim and M.
    ico_frames = [
        _resize(full_on, 128),
        _resize(full_on, 64),
        _resize(full_on, 48),
        _resize(small_on, 32),
        _resize(small_on, 24),
        _resize(small_on, 16),
    ]
    try:
        full.save(
            ico_path,
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
            append_images=ico_frames,
        )
    except Exception as exc:
        log.exception("Could not write icon file %s", ico_path)
        # Do not return a path that does not exist: install scripts and
        # shortcut creation check it.
        raise OSError(f"Could not write icon file {ico_path}: {exc}") from exc
    try:
        full.save(png_path, format="PNG")
    except Exception:
        log.exception("Could not write icon file %s", png_path)
        png_path = None
    return TrayIcons(on=on, off=off, ico_path=ico_path, png_path=png_path)
