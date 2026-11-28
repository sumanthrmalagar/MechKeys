"""About window with links, live audio/pack stats and diagnostics actions."""

from __future__ import annotations

import json
import logging
import platform
import sys
import webbrowser
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .diagnostics import export_diagnostics, redact_text
from .pack_ui import (
    APP_NAME,
    apply_style,
    notices_path,
    set_window_icon,
    window_background,
)
from .utils import log_file_path, open_path

log = logging.getLogger(__name__)

REPO_URL = "https://github.com/sumanthrmalagar/MechKeys"
README_URL = f"{REPO_URL}#readme"
LICENSE_URL = f"{REPO_URL}/blob/main/LICENSE"
ISSUES_URL = f"{REPO_URL}/issues"


class AboutWindow:
    def __init__(self, app):
        self.app = app
        self.root = tk.Tk()
        self.root.title(f"About {APP_NAME}")
        self.root.geometry(
            f"{min(700, max(560, self.root.winfo_screenwidth() - 160))}x"
            f"{min(640, max(460, self.root.winfo_screenheight() - 140))}"
        )
        self.root.minsize(520, 420)
        self.root.resizable(True, True)
        set_window_icon(self.root, app)
        apply_style(master=self.root)
        self.root.configure(bg=window_background())
        self._status = app.status_dict()
        self._build()

    def _build(self) -> None:
        body = ttk.Frame(self.root, padding=18)
        body.pack(fill="both", expand=True)

        ttk.Label(
            body, text=f"{APP_NAME} {__version__}", style="Title.TLabel"
        ).pack(anchor="w")
        ttk.Label(
            body,
            text=(
                "System-wide mechanical keyboard sounds for Windows and Linux.\n"
                "No account, no telemetry, and no typed characters are logged."
            ),
            style="Muted.TLabel",
            justify="left",
        ).pack(anchor="w", pady=(4, 14))

        grid = ttk.Frame(body)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self._add_row(grid, 0, "State", self._state_text())
        self._add_row(grid, 1, "Pack", self._status.get("pack_name") or "(unknown)")
        self._add_row(grid, 2, "Device", str(self._status.get("device") or "(not open)"))
        self._add_row(
            grid,
            3,
            "Sample rate",
            f"{self._status.get('sample_rate') or 'n/a'} Hz",
        )
        self._add_row(
            grid, 4, "Latency", f"{self._status.get('latency_ms', 0)} ms"
        )
        cache = self._status.get("cache") or {}
        self._add_row(
            grid,
            5,
            "Decoded cache",
            f"{cache.get('entries', 0)} pack(s), "
            f"{round(float(cache.get('bytes', 0)) / 1024 / 1024, 1)} MB",
        )
        hotkeys = self._status.get("hotkeys") or {}
        self._add_row(
            grid,
            6,
            "Hotkeys",
            f"{len([value for value in hotkeys.values() if value])} configured",
        )
        self._add_row(
            grid,
            7,
            "Platform",
            f"{platform.system()} {platform.release()} / Python "
            f"{sys.version.split()[0]}",
        )

        paths = ttk.Frame(body)
        paths.pack(fill="x", pady=(14, 0))
        ttk.Label(
            paths,
            text=f"Config: {getattr(self.app, 'config_file', '(unknown)')}\n"
            f"Log: {log_file_path()}",
            style="Muted.TLabel",
            wraplength=600,
            justify="left",
        ).pack(anchor="w")

        links = ttk.LabelFrame(body, text="Links", padding=10)
        links.pack(fill="x", pady=(14, 0))
        for index, (text, url) in enumerate(
            (
                ("Project page", REPO_URL),
                ("README", README_URL),
                ("License", LICENSE_URL),
                ("Report an issue", ISSUES_URL),
                ("Releases", REPO_URL.rstrip("/") + "/releases/latest"),
            )
        ):
            ttk.Button(
                links,
                text=text,
                command=lambda target=url: webbrowser.open(target),
            ).grid(
                row=index // 3,
                column=index % 3,
                sticky="w",
                padx=(0, 6),
                pady=2,
            )
        notices = notices_path(self.app)
        notices_button = ttk.Button(
            links,
            text="Third-party notices",
            command=lambda: open_path(notices),
        )
        notices_button.grid(
            row=1,
            column=2,
            sticky="w",
            padx=(0, 6),
            pady=2,
        )
        if not notices.exists():
            notices_button.state(["disabled"])

        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(
            buttons, text="Copy diagnostics", command=self._copy_diagnostics
        ).pack(side="left")
        ttk.Button(
            buttons, text="Export bundle...", command=self._export_diagnostics
        ).pack(side="left", padx=(6, 0))
        log_button = ttk.Button(
            buttons,
            text="Open log",
            command=lambda: open_path(log_file_path()),
        )
        log_button.pack(side="left", padx=(6, 0))
        if not log_file_path().exists():
            log_button.state(["disabled"])
        ttk.Button(buttons, text="Close", command=self.root.destroy).pack(
            side="right"
        )
        self.root.bind("<Escape>", lambda event: self.root.destroy())

    @staticmethod
    def _add_row(parent, row: int, label: str, value: str) -> None:
        ttk.Label(parent, text=label, style="Muted.TLabel").grid(
            row=row, column=0, sticky="nw", padx=(0, 12), pady=2
        )
        ttk.Label(parent, text=value, wraplength=470, justify="left").grid(
            row=row, column=1, sticky="w", pady=2
        )

    def _state_text(self) -> str:
        if not self._status.get("enabled"):
            return "OFF"
        if self._status.get("paused"):
            return "PAUSED"
        quiet = self._status.get("quiet_hours") or {}
        if quiet.get("active"):
            return "QUIET HOURS"
        if self._status.get("process_mute"):
            return "APP MUTED"
        if self._status.get("mic_mute"):
            return "MIC IN USE"
        if self._status.get("output_active") is False:
            return "NO OUTPUT"
        return "ON"

    def _diagnostics_text(self) -> str:
        lines = [
            f"{APP_NAME} {__version__}",
            f"Platform: {platform.platform()}",
            f"Python: {sys.version.split()[0]}",
            f"State: {self._state_text()}",
            f"Pack: {self._status.get('pack_name') or '(unknown)'}",
            f"Device: {self._status.get('device') or '(not open)'}",
            f"Sample rate: {self._status.get('sample_rate') or 'n/a'} Hz",
            f"Latency: {self._status.get('latency_ms', 0)} ms",
            f"Config: {getattr(self.app, 'config_file', '(unknown)')}",
            f"Log: {log_file_path()}",
            "",
            json.dumps(self._status, indent=2, ensure_ascii=False, default=str),
        ]
        return redact_text("\n".join(lines))

    def _copy_diagnostics(self) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self._diagnostics_text())
            messagebox.showinfo(
                APP_NAME,
                "Diagnostics copied to the clipboard.\n\n"
                "Home paths and the OS username are redacted; device, app, "
                "pack and profile names may remain.",
                parent=self.root,
            )
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=self.root)

    def _export_diagnostics(self) -> None:
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="Export diagnostics",
            defaultextension=".zip",
            filetypes=[("ZIP archive", "*.zip")],
        )
        if not target:
            return
        try:
            packs_text = "\n".join(
                f"{pack.id}\t{pack.name}\t{pack.license}\t{pack.folder}"
                for pack in self.app.library.packs
            )
            path = export_diagnostics(
                Path(target),
                self.app.config,
                version=__version__,
                config_path=getattr(self.app, "config_file", None),
                log_path=log_file_path(),
                doctor_text=self._diagnostics_text(),
                packs_text=packs_text,
                active_pack=self._status.get("pack", ""),
            )
        except Exception as exc:
            log.exception("Could not export diagnostics from About")
            messagebox.showerror(APP_NAME, str(exc), parent=self.root)
            return
        messagebox.showinfo(
            APP_NAME,
            f"Diagnostics written to:\n{path}",
            parent=self.root,
        )

    def run(self) -> None:
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()
        self.root.mainloop()


def run_about(app) -> None:
    AboutWindow(app).run()
