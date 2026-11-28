"""Tray icon rendering (active and muted variants)."""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

ICON_SIZE = 256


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


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = []
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates.extend(
        windir / "Fonts" / name
        for name in ("arialbd.ttf", "segoeuib.ttf", "calibrib.ttf")
    )
    candidates.extend(
        Path(path)
        for path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        )
    )
    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def build_icon(active: bool = True) -> Image.Image:
    """Draw a simple keycap icon that stays legible at 16x16."""
    image = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    # Soft shadow
    draw.rounded_rectangle(
        (16, 18, 246, 250), radius=52, fill=(0, 0, 0, 90)
    )

    # Keycap base and top face
    base_color = (15, 23, 42, 255)
    top_color = (31, 41, 55, 255) if active else (51, 55, 62, 255)
    edge_color = (59, 130, 246, 255) if active else (120, 126, 136, 255)
    draw.rounded_rectangle((10, 8, 240, 238), radius=50, fill=base_color)
    draw.rounded_rectangle(
        (22, 20, 228, 220), radius=40, fill=top_color, outline=edge_color, width=5
    )

    # Letter
    font = _font(128)
    letter = "M"
    box = draw.textbbox((0, 0), letter, font=font)
    text_width = box[2] - box[0]
    text_height = box[3] - box[1]
    text_color = (248, 250, 252, 255) if active else (175, 181, 191, 255)
    draw.text(
        ((ICON_SIZE - text_width) / 2 - box[0], (ICON_SIZE - text_height) / 2 - box[1] - 4),
        letter,
        font=font,
        fill=text_color,
    )

    # Accent line, or muted slash
    if active:
        draw.rounded_rectangle(
            (86, 210, 170, 219), radius=4, fill=(59, 130, 246, 255)
        )
    else:
        draw.line((58, 212, 198, 44), fill=(15, 23, 42, 255), width=26)
        draw.line((58, 212, 198, 44), fill=(239, 68, 68, 255), width=15)

    return image


def ensure_icons(folder: Path) -> TrayIcons:
    """Build tray images and write .ico/.png shortcut icons."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    ico_path = folder / "mechkeys.ico"
    png_path = folder / "mechkeys.png"
    on = build_icon(True)
    off = build_icon(False)
    try:
        on.save(
            ico_path,
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
    except Exception as exc:
        log.exception("Could not write icon file %s", ico_path)
        # Do not return a path that does not exist: install scripts and
        # shortcut creation check it.
        raise OSError(f"Could not write icon file {ico_path}: {exc}") from exc
    try:
        on.save(png_path, format="PNG")
    except Exception:
        log.exception("Could not write icon file %s", png_path)
        png_path = None
    return TrayIcons(on=on, off=off, ico_path=ico_path, png_path=png_path)
