"""Shared Tk helpers for the settings window and Pack Manager."""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import tkinter as tk
from tkinter import ttk

from .packs import PackInfo, pack_display_label
from .utils import APP_NAME, open_path

STATUS_VERIFIED = "#1b7f3a"
STATUS_UNVERIFIED = "#b3261e"

# Prototype palettes for the theme preview package. The app still follows the
# OS by default; set ``MECHKEYS_THEME`` (or pass ``theme=``) to force one of
# these while capturing screenshots. "light" keeps the native Windows theme.
THEMES: dict[str, dict[str, str]] = {
    "midnight": {
        "background": "#1f1f1f",
        "surface": "#2a2a2a",
        "field": "#333333",
        "foreground": "#e8e8e8",
        "muted": "#a8a8a8",
        "accent": "#3b6ea8",
        "accent_text": "#ffffff",
        "border": "#4a4a4a",
        "button_active": "#3a3a3a",
        "disabled": "#262626",
        "disabled_text": "#777777",
        "verified": "#7ee2a8",
        "unverified": "#ff8a80",
    },
    "paper": {
        "background": "#f4efe6",
        "surface": "#e9e0d2",
        "field": "#fffaf2",
        "foreground": "#2b2621",
        "muted": "#6b6258",
        "accent": "#a94f2c",
        "accent_text": "#fffaf2",
        "border": "#d5c7b4",
        "button_active": "#e0d5c4",
        "disabled": "#ded5c8",
        "disabled_text": "#948a7e",
        "verified": "#2f6b46",
        "unverified": "#a33a2f",
    },
    "nord": {
        "background": "#2e3440",
        "surface": "#3b4252",
        "field": "#434c5e",
        "foreground": "#eceff4",
        "muted": "#aeb8c9",
        "accent": "#88c0d0",
        "accent_text": "#2e3440",
        "border": "#4c566a",
        "button_active": "#434c5e",
        "disabled": "#353b49",
        "disabled_text": "#7f8a9e",
        "verified": "#a3be8c",
        "unverified": "#cf8a8a",
    },
}
_THEME_ALIASES = {"dark": "midnight", "light": "light"}
_DARK = False
_ACTIVE_PALETTE: dict[str, str] | None = None


def prefers_dark_theme() -> bool:
    """Detect the OS/app colour scheme without adding a dependency."""
    if sys.platform.startswith("win"):
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return int(value) == 0
        except Exception:
            return False
    if sys.platform.startswith("linux"):
        if os.environ.get("GTK_THEME", "").casefold().endswith(":dark"):
            return True
        try:
            result = subprocess.run(
                [
                    "gsettings",
                    "get",
                    "org.gnome.desktop.interface",
                    "color-scheme",
                ],
                capture_output=True,
                text=True,
                timeout=1.0,
            )
            return "dark" in (result.stdout or "").casefold()
        except Exception:
            return False
    return False


def is_dark_theme() -> bool:
    return _DARK


def resolve_theme(theme: str | None = None, dark: bool | None = None) -> str:
    """Return a theme name for ``theme``, ``MECHKEYS_THEME`` or the OS.

    Prototype names are ``midnight``, ``paper`` and ``nord``. ``light`` keeps
    the native Windows theme; an unknown value falls back to the OS scheme.
    """
    requested = (theme or os.environ.get("MECHKEYS_THEME", "")).strip().casefold()
    requested = _THEME_ALIASES.get(requested, requested)
    if requested in THEMES:
        return requested
    if requested == "light":
        return "light"
    os_dark = prefers_dark_theme() if dark is None else bool(dark)
    return "midnight" if os_dark else "light"


def window_background() -> str:
    if _ACTIVE_PALETTE is not None:
        return _ACTIVE_PALETTE["background"]
    return "#1f1f1f" if _DARK else "#f0f0f0"


def set_window_icon(window: tk.Misc, app) -> None:
    icons = getattr(app, "_icons", None)
    if sys.platform.startswith("linux"):
        png_path = getattr(icons, "png_path", None)
        if png_path and Path(png_path).exists():
            try:
                image = tk.PhotoImage(master=window, file=str(png_path))
                window.iconphoto(True, image)
                setattr(window, "_mechkeys_icon", image)
            except Exception:
                pass
        return
    icon_path = getattr(icons, "ico_path", None)
    if icon_path and Path(icon_path).exists():
        try:
            window.iconbitmap(default=str(icon_path))
        except Exception:
            pass


def _use_theme(style: ttk.Style, names: tuple[str, ...]) -> None:
    for name in names:
        try:
            if name in style.theme_names():
                style.theme_use(name)
                return
        except Exception:
            continue


def _apply_palette(style: ttk.Style, palette: dict[str, str]) -> None:
    background = palette["background"]
    surface = palette["surface"]
    field = palette["field"]
    foreground = palette["foreground"]
    muted = palette["muted"]
    accent = palette["accent"]
    border = palette["border"]
    style.configure(
        ".",
        background=background,
        foreground=foreground,
        fieldbackground=field,
        bordercolor=border,
        lightcolor=border,
        darkcolor=background,
    )
    style.configure("TFrame", background=background)
    style.configure("TLabel", background=background, foreground=foreground)
    style.configure("Muted.TLabel", background=background, foreground=muted)
    style.configure(
        "Title.TLabel",
        background=background,
        foreground=foreground,
        font=("Segoe UI", 11, "bold"),
    )
    style.configure("TButton", background=surface, foreground=foreground)
    style.map(
        "TButton",
        background=[
            ("active", palette["button_active"]),
            ("disabled", palette["disabled"]),
        ],
        foreground=[("disabled", palette["disabled_text"])],
    )
    style.configure(
        "TCheckbutton",
        background=background,
        foreground=foreground,
        indicatorbackground=field,
        indicatorforeground=accent,
        upperbordercolor=border,
        lowerbordercolor=border,
    )
    style.configure(
        "TRadiobutton",
        background=background,
        foreground=foreground,
        indicatorbackground=field,
        indicatorforeground=accent,
        upperbordercolor=border,
        lowerbordercolor=border,
    )
    style.map(
        "TCheckbutton",
        background=[("active", background)],
        foreground=[("disabled", palette["disabled_text"])],
    )
    style.map(
        "TRadiobutton",
        background=[("active", background)],
        foreground=[("disabled", palette["disabled_text"])],
    )
    style.configure("TNotebook", background=background, borderwidth=0)
    style.configure(
        "TNotebook.Tab",
        background=surface,
        foreground=muted,
        padding=(12, 6),
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", background)],
        foreground=[("selected", foreground)],
    )
    style.configure(
        "TEntry",
        fieldbackground=field,
        foreground=foreground,
        insertcolor=foreground,
    )
    style.configure(
        "TCombobox",
        fieldbackground=field,
        background=surface,
        foreground=foreground,
        arrowcolor=foreground,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", field)],
        foreground=[("readonly", foreground)],
    )
    style.configure(
        "TSpinbox",
        fieldbackground=field,
        foreground=foreground,
        arrowcolor=foreground,
        insertcolor=foreground,
    )
    style.configure("TScale", background=background, troughcolor=field)
    style.configure("TLabelframe", background=background, bordercolor=border)
    style.configure(
        "TLabelframe.Label", background=background, foreground=foreground
    )
    style.configure(
        "Treeview",
        background=surface,
        fieldbackground=surface,
        foreground=foreground,
    )
    style.map(
        "Treeview",
        background=[("selected", accent)],
        foreground=[("selected", palette["accent_text"])],
    )
    style.configure(
        "Treeview.Heading", background=surface, foreground=foreground
    )
    style.configure("TScrollbar", background=surface, troughcolor=background)
    style.configure(
        "TProgressbar",
        background=accent,
        troughcolor=field,
        bordercolor=border,
        lightcolor=accent,
        darkcolor=accent,
    )
    style.configure("TPanedwindow", background=background)


def apply_style(
    dark: bool | None = None,
    *,
    master: tk.Misc | None = None,
    theme: str | None = None,
) -> ttk.Style:
    """Apply the selected ttk theme.

    ``dark=None`` follows the OS setting. ``MECHKEYS_THEME`` (or ``theme=``)
    selects one of the prototype palettes: ``midnight``, ``paper`` or ``nord``.
    ``light`` keeps the native Windows theme. Pass ``master`` (the window) so
    windows created in different threads do not share the process-wide default
    Tk interpreter.
    """
    global _DARK, _ACTIVE_PALETTE
    name = resolve_theme(theme, dark)
    style = ttk.Style(master)

    if name == "light":
        _DARK = False
        _ACTIVE_PALETTE = None
        _use_theme(style, ("vista", "clam", "default"))
        style.configure("Title.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("Muted.TLabel", foreground="#555555")
        style.configure("Status.TLabel", font=("Segoe UI", 9, "bold"))
        return style

    palette = THEMES[name]
    _DARK = name != "paper"
    _ACTIVE_PALETTE = palette
    _use_theme(style, ("clam",))
    _apply_palette(style, palette)
    style.configure("Status.TLabel", font=("Segoe UI", 9, "bold"))
    return style


def pack_label(pack: PackInfo) -> str:
    return pack_display_label(pack)


def status_text(pack: PackInfo) -> str:
    return "License verified" if pack.verified else "UNOFFICIAL / UNVERIFIED"


def status_color(pack: PackInfo) -> str:
    if _ACTIVE_PALETTE is not None:
        key = "verified" if pack.verified else "unverified"
        return _ACTIVE_PALETTE[key]
    if _DARK:
        return "#7ee2a8" if pack.verified else "#ff8a80"
    return STATUS_VERIFIED if pack.verified else STATUS_UNVERIFIED


def is_web_url(url: str | None) -> bool:
    """Whether a pack-provided link is a normal http(s) URL."""
    text = str(url or "").strip()
    if not text or any(ord(char) < 32 for char in text):
        return False
    try:
        parsed = urlparse(text)
    except ValueError:
        return False
    return parsed.scheme.casefold() in {"http", "https"} and bool(parsed.netloc)


def open_url(url: str) -> None:
    """Open a pack-provided link without trusting arbitrary URL schemes.

    Imported manifests can put anything in ``source``/``license_url``; handing
    ``file:``, ``javascript:`` or a custom ``ms-*`` handler to the shell would
    let a pack launch local content just because the user clicked a link.
    """
    text = str(url or "").strip()
    if is_web_url(text):
        webbrowser.open(text)


def notices_path(app) -> Path:
    return Path(app.library.bundled_dir) / "THIRD_PARTY_NOTICES.md"


def add_pack_info(
    parent: tk.Misc,
    app,
    pack: PackInfo,
    *,
    show_links: bool = True,
) -> ttk.Frame:
    frame = ttk.Frame(parent)
    frame.columnconfigure(1, weight=1)

    def row(index: int, label: str, value: str, *, color: str | None = None):
        ttk.Label(frame, text=label, style="Muted.TLabel").grid(
            row=index, column=0, sticky="nw", padx=(0, 10), pady=2
        )
        widget = ttk.Label(
            frame,
            text=value or "(not provided)",
            wraplength=480,
            justify="left",
            foreground=color,
        )
        widget.grid(row=index, column=1, sticky="w", pady=2)
        return widget

    ttk.Label(frame, text=pack.name, style="Title.TLabel").grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 4)
    )
    row(1, "Status", status_text(pack), color=status_color(pack))
    row(2, "Creator", pack.author)
    row(3, "License", pack.license)
    row(4, "Copyright", pack.copyright)
    row(5, "Attribution", pack.attribution)
    row(6, "Source", pack.source)
    row(7, "License document", pack.license_url)
    row(
        8,
        "Samples",
        f"{pack.sample_count} (key-up: {'yes' if pack.supports_key_up else 'no'})",
    )
    if pack.size_bytes:
        row(9, "Size", f"{pack.size_bytes / 1024 / 1024:.1f} MB")
    row(10, "Provenance note", pack.verification_note)
    if pack.converted_from:
        row(11, "Converted from", pack.converted_from)
    if pack.warnings:
        row(12, "Warnings", "\n".join(pack.warnings[:8]))

    if show_links:
        links = ttk.Frame(frame)
        links.grid(row=13, column=0, columnspan=2, sticky="w", pady=(8, 0))
        source_button = ttk.Button(
            links, text="Open original source", command=lambda: open_url(pack.source)
        )
        source_button.pack(side="left", padx=(0, 6))
        if not is_web_url(pack.source):
            source_button.state(["disabled"])
        license_button = ttk.Button(
            links,
            text="Open license document",
            command=lambda: open_url(pack.license_url),
        )
        license_button.pack(side="left", padx=(0, 6))
        if not is_web_url(pack.license_url):
            license_button.state(["disabled"])
        notices = notices_path(app)
        notices_button = ttk.Button(
            links,
            text="Open third-party notices",
            command=lambda: open_path(notices),
        )
        notices_button.pack(side="left")
        if not notices.exists():
            notices_button.state(["disabled"])
    return frame


def pack_manager_available(app) -> bool:
    return bool(getattr(app, "library", None))


__all__ = [
    "APP_NAME",
    "THEMES",
    "add_pack_info",
    "apply_style",
    "is_dark_theme",
    "is_web_url",
    "notices_path",
    "open_url",
    "pack_label",
    "pack_manager_available",
    "prefers_dark_theme",
    "resolve_theme",
    "set_window_icon",
    "status_color",
    "status_text",
    "window_background",
]
