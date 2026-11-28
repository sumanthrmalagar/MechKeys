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
_DARK = False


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


def window_background() -> str:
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


def apply_style(
    dark: bool | None = None, *, master: tk.Misc | None = None
) -> ttk.Style:
    """Apply a consistent light or dark ttk theme.

    ``dark=None`` follows the OS setting. The ``clam`` theme is used for dark
    mode because the native Windows theme ignores most colour overrides.
    Pass ``master`` (the window) so windows created in different threads do not
    share the process-wide default Tk interpreter.
    """
    global _DARK
    _DARK = prefers_dark_theme() if dark is None else bool(dark)
    style = ttk.Style(master)
    themes = ("clam",) if _DARK else ("vista", "clam", "default")
    for theme in themes:
        try:
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        except Exception:
            continue

    if _DARK:
        background = "#1f1f1f"
        surface = "#2a2a2a"
        field = "#333333"
        foreground = "#e8e8e8"
        muted = "#a8a8a8"
        accent = "#3b6ea8"
        style.configure(
            ".",
            background=background,
            foreground=foreground,
            fieldbackground=field,
            bordercolor="#4a4a4a",
            lightcolor="#4a4a4a",
            darkcolor="#151515",
        )
        style.configure("TFrame", background=background)
        style.configure("TLabel", background=background, foreground=foreground)
        style.configure("Muted.TLabel", background=background, foreground=muted)
        style.configure("Title.TLabel", background=background, foreground=foreground)
        style.configure("TButton", background=surface, foreground=foreground)
        style.map(
            "TButton",
            background=[("active", "#3a3a3a"), ("disabled", "#262626")],
            foreground=[("disabled", "#777777")],
        )
        style.configure(
            "TCheckbutton", background=background, foreground=foreground
        )
        style.configure(
            "TRadiobutton", background=background, foreground=foreground
        )
        style.map(
            "TCheckbutton",
            background=[("active", background)],
            foreground=[("disabled", "#777777")],
        )
        style.map(
            "TRadiobutton",
            background=[("active", background)],
            foreground=[("disabled", "#777777")],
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
        style.configure("TEntry", fieldbackground=field, foreground=foreground)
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
        style.configure("TSpinbox", fieldbackground=field, foreground=foreground)
        style.configure("TScale", background=background, troughcolor=field)
        style.configure(
            "TLabelframe", background=background, bordercolor="#4a4a4a"
        )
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
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Treeview.Heading", background=surface, foreground=foreground
        )
        style.configure("TScrollbar", background=surface, troughcolor=background)
    else:
        style.configure("Title.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("Muted.TLabel", foreground="#555555")
        style.configure("Status.TLabel", font=("Segoe UI", 9, "bold"))
    style.configure("Title.TLabel", font=("Segoe UI", 11, "bold"))
    style.configure("Status.TLabel", font=("Segoe UI", 9, "bold"))
    return style


def pack_label(pack: PackInfo) -> str:
    return pack_display_label(pack)


def status_text(pack: PackInfo) -> str:
    return "License verified" if pack.verified else "UNOFFICIAL / UNVERIFIED"


def status_color(pack: PackInfo) -> str:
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
    "add_pack_info",
    "apply_style",
    "is_dark_theme",
    "is_web_url",
    "notices_path",
    "open_url",
    "pack_label",
    "pack_manager_available",
    "prefers_dark_theme",
    "set_window_icon",
    "status_color",
    "status_text",
    "window_background",
]
