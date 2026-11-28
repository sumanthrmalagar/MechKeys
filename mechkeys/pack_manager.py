"""Sound pack manager window: browse, preview, import, edit and remove packs."""

from __future__ import annotations

import logging
import queue
import re
import threading
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .importer import (
    inspect_pack_source,
    installed_source_hash,
    preview_format_label,
)
from .pack_creator import create_pack_scaffold
from .pack_ui import (
    APP_NAME,
    add_pack_info,
    apply_style,
    is_dark_theme,
    set_window_icon,
    window_background,
)
from .packs import (
    PackInfo,
    _sanitize_id,
    remove_pack_to_trash,
    update_pack_metadata,
)
from .utils import data_dir, open_path

log = logging.getLogger(__name__)

EDITABLE_FIELDS = (
    ("name", "Name"),
    ("brand", "Brand"),
    ("switch", "Switch"),
    ("type", "Type"),
    ("author", "Creator"),
    ("license", "License"),
    ("source", "Source URL"),
    ("license_url", "License URL"),
    ("description", "Description"),
)

NORMALIZE_CHOICES = ("pack", "loudness", "peak", "none")


class PackManagerWindow:
    def __init__(self, app):
        self.app = app
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} - Sound packs")
        self.root.geometry(
            f"{min(1100, max(760, self.root.winfo_screenwidth() - 160))}x"
            f"{min(760, max(480, self.root.winfo_screenheight() - 140))}"
        )
        self.root.minsize(680, 440)
        self.root.resizable(True, True)
        set_window_icon(self.root, app)
        apply_style(master=self.root)
        self.root.configure(bg=window_background())

        self.search_var = tk.StringVar(master=self.root)
        self.filter_var = tk.StringVar(master=self.root, value="All packs")
        self.status_var = tk.StringVar(master=self.root, value="")
        self._packs: dict[str, PackInfo] = {}
        self._selected_id = ""
        self._import_queue: queue.Queue = queue.Queue()
        self._source_queue: queue.Queue = queue.Queue()
        self._importing = False
        self._task_queue: queue.Queue = queue.Queue()
        self._task_running = False
        self._closed = False
        self._build()
        self.refresh()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        toolbar = ttk.Frame(outer)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="Search").pack(side="left")
        search = ttk.Entry(toolbar, textvariable=self.search_var, width=28)
        search.pack(side="left", padx=(6, 12))
        self.search_var.trace_add("write", lambda *args: self._fill_tree())
        ttk.Label(toolbar, text="Show").pack(side="left")
        filter_box = ttk.Combobox(
            toolbar,
            textvariable=self.filter_var,
            values=("All packs", "Favorites", "Bundled", "User", "Converted"),
            state="readonly",
            width=12,
        )
        filter_box.pack(side="left", padx=(6, 0))
        filter_box.bind("<<ComboboxSelected>>", lambda event: self._fill_tree())
        ttk.Button(
            toolbar, text="Import folder...", command=self._import_folder
        ).pack(side="right", padx=(6, 0))
        ttk.Button(toolbar, text="Import ZIP...", command=self._import).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(
            toolbar, text="New pack...", command=self._new_pack
        ).pack(side="right", padx=(6, 0))
        ttk.Button(
            toolbar, text="Warnings...", command=self._show_warnings
        ).pack(side="right", padx=(6, 0))
        ttk.Button(
            toolbar, text="Trash...", command=self._open_trash
        ).pack(side="right", padx=(6, 0))
        ttk.Button(toolbar, text="Refresh", command=self.refresh).pack(side="right")
        self.progress = ttk.Progressbar(
            toolbar, mode="indeterminate", length=110
        )
        self.progress.pack(side="right", padx=(0, 8))

        body = ttk.Panedwindow(outer, orient="vertical")
        body.pack(fill="both", expand=True, pady=(10, 0))

        top = ttk.Frame(body)
        bottom = ttk.Frame(body)
        body.add(top, weight=3)
        body.add(bottom, weight=2)

        columns = ("name", "brand", "samples", "status", "license", "source")
        self.tree = ttk.Treeview(
            top, columns=columns, show="headings", selectmode="browse"
        )
        headings = {
            "name": "Name",
            "brand": "Brand",
            "samples": "Samples",
            "status": "Status",
            "license": "License",
            "source": "Source",
        }
        widths = {
            "name": 260,
            "brand": 100,
            "samples": 70,
            "status": 130,
            "license": 100,
            "source": 110,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column,
                width=widths[column],
                anchor="w" if column in {"name", "brand", "license", "source"} else "center",
                stretch=column == "name",
            )
        scrollbar = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda event: self._on_select())
        self.tree.bind("<Double-1>", lambda event: self._preview())

        self.details_holder = ttk.Frame(bottom)
        self.details_holder.pack(fill="both", expand=True)
        self._render_details(None)

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        self._use_button = ttk.Button(buttons, text="Use this pack", command=self._use)
        self._use_button.pack(side="left")
        self._favorite_button = ttk.Button(
            buttons, text="Favorite", command=self._toggle_favorite
        )
        self._favorite_button.pack(side="left", padx=(6, 0))
        self._preview_button = ttk.Button(buttons, text="Preview", command=self._preview)
        self._preview_button.pack(side="left", padx=(6, 0))
        self._edit_button = ttk.Button(buttons, text="Edit...", command=self._edit)
        self._edit_button.pack(side="left", padx=(6, 0))
        self._remove_button = ttk.Button(buttons, text="Remove...", command=self._remove)
        self._remove_button.pack(side="left", padx=(6, 0))
        self._folder_button = ttk.Button(
            buttons, text="Open folder", command=self._open_folder
        )
        self._folder_button.pack(side="left", padx=(6, 0))
        ttk.Button(buttons, text="Close", command=self.root.destroy).pack(side="right")
        ttk.Label(buttons, textvariable=self.status_var, style="Muted.TLabel").pack(
            side="right", padx=(0, 12)
        )

        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.bind("<Escape>", lambda event: self._close())
        self.root.bind("<F5>", lambda event: self.refresh())

    # ------------------------------------------------------------------ data
    def refresh(self, force: bool = True) -> None:
        """Rescan the library off the Tk thread.

        A dropped community V2/V1 folder can be converted (audio decode + WAV
        writes) during the scan; doing that synchronously makes the window
        look hung.
        """
        self._start_task(
            "Scanning sound packs...",
            lambda: self.app.library.scan(force=force),
            None,
        )

    def _start_task(self, label: str, task, done_label: str | None) -> None:
        if self._closed:
            return
        if self._task_running:
            self.status_var.set(
                "A pack refresh is already running; try again when it finishes."
            )
            return
        self._task_running = True
        self.status_var.set(label)
        try:
            self.progress.start(12)
        except Exception:
            pass

        def work() -> None:
            try:
                task()
            except Exception as exc:
                log.exception("Pack manager task failed")
                self._task_queue.put((str(exc), done_label))
                return
            self._task_queue.put((None, done_label))

        threading.Thread(
            target=work, name="MechKeysPackManagerTask", daemon=True
        ).start()
        self.root.after(80, self._poll_task)

    def _poll_task(self) -> None:
        if self._closed:
            return
        try:
            error, done_label = self._task_queue.get_nowait()
        except queue.Empty:
            self.root.after(80, self._poll_task)
            return
        self._task_running = False
        try:
            self.progress.stop()
        except Exception:
            pass
        if error is not None:
            self.status_var.set(f"Could not refresh packs: {error}")
            return
        self._packs = {pack.id: pack for pack in self.app.library.packs}
        self._fill_tree()
        if done_label:
            self.status_var.set(done_label)
            return
        errors = len(self.app.library.errors)
        self.status_var.set(
            f"{len(self._packs)} pack(s)"
            + (f" - {errors} warning(s)" if errors else "")
        )

    def _visible_packs(self) -> list[PackInfo]:
        needle = self.search_var.get().strip().casefold()
        mode = self.filter_var.get()
        result = []
        for pack in self._packs.values():
            if mode == "Favorites" and pack.id not in self.app.config.favorite_packs:
                continue
            if mode == "Bundled" and not pack.bundled:
                continue
            if mode == "User" and (pack.bundled or pack.converted_from):
                continue
            if mode == "Converted" and not pack.converted_from:
                continue
            haystack = f"{pack.name} {pack.brand} {pack.id} {pack.author}".casefold()
            if needle and needle not in haystack:
                continue
            result.append(pack)
        return sorted(result, key=lambda pack: (pack.brand.casefold(), pack.name.casefold()))

    def _fill_tree(self) -> None:
        if not hasattr(self, "tree"):
            return
        selected = self._selected_id
        for item in self.tree.get_children():
            self.tree.delete(item)
        for pack in self._visible_packs():
            self.tree.insert(
                "",
                "end",
                iid=pack.id,
                values=(
                    pack.name,
                    pack.brand or "Other",
                    pack.sample_count,
                    "Verified" if pack.verified else "UNVERIFIED",
                    pack.license or "unknown",
                    "converted" if pack.converted_from else ("bundled" if pack.bundled else "user"),
                ),
            )
        if selected and selected in self.tree.get_children():
            self.tree.selection_set(selected)
            self.tree.focus(selected)

    def _current_pack(self) -> PackInfo | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return self._packs.get(selection[0])

    def _on_select(self) -> None:
        pack = self._current_pack()
        self._selected_id = pack.id if pack else ""
        editable = bool(pack and not pack.bundled and not pack.converted_from)
        state = ["!disabled"] if editable else ["disabled"]
        self._edit_button.state(state)
        self._remove_button.state(state)
        for button in (
            self._use_button,
            self._favorite_button,
            self._preview_button,
            self._folder_button,
        ):
            button.state(["!disabled"] if pack else ["disabled"])
        if pack is not None:
            favorite = pack.id in self.app.config.favorite_packs
            self._favorite_button.configure(
                text="Unfavorite" if favorite else "Favorite"
            )
        self._render_details(pack)

    def _render_details(self, pack: PackInfo | None) -> None:
        for child in self.details_holder.winfo_children():
            child.destroy()
        if pack is None:
            ttk.Label(
                self.details_holder,
                text="Select a pack to see its details.",
                style="Muted.TLabel",
            ).pack(anchor="w")
            return
        frame = add_pack_info(self.details_holder, self.app, pack)
        frame.pack(fill="both", expand=True)
        errors = [
            error
            for error in self.app.library.errors
            if pack.folder.name in error or pack.id in error
        ]
        if errors:
            ttk.Label(
                self.details_holder,
                text="Library warnings:\n" + "\n".join(errors[:5]),
                foreground="#ff8a80" if is_dark_theme() else "#b3261e",
                wraplength=800,
                justify="left",
            ).pack(anchor="w", pady=(8, 0))

    # --------------------------------------------------------------- actions
    def _use(self) -> None:
        pack = self._current_pack()
        if pack is None:
            return
        self.app.set_sound_pack(pack.id)
        self.status_var.set(f"Loading {pack.name}...")
        self._poll_active_pack(pack, 0)

    def _poll_active_pack(self, pack: PackInfo, tries: int) -> None:
        if self._closed:
            return
        active = self.app.active_pack
        loading = getattr(self.app, "_pack_loading_id", "")
        last = getattr(self.app, "_last_pack_load", None)
        if active is not None and active.id == pack.id and not loading:
            self.status_var.set(f"Active pack: {active.name}")
            self._fill_tree()
            return
        if last and last[0] == pack.id and last[1] is False:
            self.status_var.set(
                f"Could not load {pack.name}; the previous pack is still active."
            )
            return
        if tries >= 50:
            self.status_var.set(
                f"Loading {pack.name} is taking longer than expected; "
                "check the log for the result."
            )
            return
        self.root.after(
            200, lambda: self._poll_active_pack(pack, tries + 1)
        )

    def _toggle_favorite(self) -> None:
        pack = self._current_pack()
        if pack is None:
            return
        if not self.app.toggle_favorite(pack.id):
            self.status_var.set(
                "Could not save favorites to config.json; see the log."
            )
            return
        favorite = pack.id in self.app.config.favorite_packs
        self._favorite_button.configure(text="Unfavorite" if favorite else "Favorite")
        self.status_var.set(
            f"{pack.name} {'added to' if favorite else 'removed from'} favorites"
        )
        self._fill_tree()

    def _show_warnings(self) -> None:
        errors = list(self.app.library.errors)
        for pack in self.app.library.packs:
            errors.extend(f"{pack.name}: {warning}" for warning in pack.warnings)
        if not errors:
            messagebox.showinfo(APP_NAME, "No pack warnings.", parent=self.root)
            return
        messagebox.showwarning(
            APP_NAME,
            "\n".join(errors[:25]) + ("\n..." if len(errors) > 25 else ""),
            parent=self.root,
        )

    def _open_trash(self) -> None:
        """Open the folders where removed user packs are kept."""
        folder = data_dir(create=True) / "trash" / "packs"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            open_path(folder)
        except Exception as exc:
            messagebox.showerror(
                APP_NAME,
                f"Could not open the pack trash:\n\n{folder}\n\n{exc}",
                parent=self.root,
            )

    def _preview(self) -> None:
        pack = self._current_pack()
        if pack is None:
            return
        if self.app.preview_pack(pack):
            self.status_var.set(f"Previewing {pack.name}...")
        else:
            self.status_var.set(
                f"Preview unavailable for {pack.name}; see the notification."
            )

    def _open_folder(self) -> None:
        pack = self._current_pack()
        if pack is None:
            return
        try:
            open_path(pack.folder)
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=self.root)

    def _import(self) -> None:
        path = filedialog.askopenfilename(
            parent=self.root,
            title="Import sound pack",
            filetypes=[("Sound pack ZIP", "*.zip"), ("All files", "*.*")],
        )
        if path:
            self._import_source(Path(path))

    def _import_folder(self) -> None:
        path = filedialog.askdirectory(
            parent=self.root,
            title="Import sound pack folder",
            mustexist=True,
        )
        if path:
            self._import_source(Path(path))

    def _new_pack(self) -> None:
        CreatePackDialog(self.root, self.app, self._after_new_pack)

    def _after_new_pack(self, folder: Path) -> None:
        self._selected_id = folder.name

        def task() -> None:
            self.app.reload_library()
            created = next(
                (
                    pack
                    for pack in self.app.library.packs
                    if pack.folder.resolve() == folder.resolve()
                ),
                None,
            )
            self._selected_id = created.id if created else folder.name

        self._start_task(
            "Reloading sound packs...",
            task,
            f"Created {folder.name}",
        )

    def _import_source(self, source: Path) -> None:
        if self._importing:
            self.status_var.set("An import is already running...")
            return
        self._importing = True
        self.status_var.set(f"Reading {source.name}...")
        try:
            self.progress.start(12)
        except Exception:
            pass

        def work() -> None:
            try:
                preview = inspect_pack_source(source)
            except Exception as exc:
                self._source_queue.put((source, None, exc))
            else:
                self._source_queue.put((source, preview, None))

        threading.Thread(
            target=work, name="MechKeysPackManagerInspect", daemon=True
        ).start()
        self.root.after(80, self._poll_source)

    def _poll_source(self) -> None:
        if self._closed:
            return
        try:
            source, preview, error = self._source_queue.get_nowait()
        except queue.Empty:
            self.root.after(80, self._poll_source)
            return
        try:
            self.progress.stop()
        except Exception:
            pass
        if error is not None:
            self._importing = False
            self.status_var.set("Could not read that sound pack")
            messagebox.showerror(
                APP_NAME,
                f"Could not read sound pack:\n\n{error}",
                parent=self.root,
            )
            return
        assert preview is not None
        summary = (
            f"Pack: {preview.name}\n"
            f"Author: {preview.author}\n"
            f"License: {preview.license}\n"
            f"Format: {preview_format_label(preview.kind)}\n"
            f"Files: {preview.file_count}\n"
            f"ID: {preview.pack_id}"
        )
        if preview.warnings:
            summary += "\n\nWarnings:\n" + "\n".join(preview.warnings)
        if messagebox.askyesno(
            APP_NAME,
            summary + "\n\nPreview this pack before installing?",
            parent=self.root,
        ):
            self.status_var.set(f"Previewing {preview.name}...")
            threading.Thread(
                target=self.app.preview_pack_source,
                args=(source,),
                name="MechKeysPackManagerPreview",
                daemon=True,
            ).start()
        if not messagebox.askyesno(
            APP_NAME, "Install this pack?", parent=self.root
        ):
            self._importing = False
            self.status_var.set("Import cancelled")
            return
        dest = self.app.library.user_dir / preview.pack_id
        replace = False
        if dest.exists():
            existing_hash = installed_source_hash(dest)
            if preview.source_hash and existing_hash == preview.source_hash:
                detail = "This source looks identical to the installed copy."
            else:
                detail = "The installed copy will be replaced or updated."
            if not messagebox.askyesno(
                APP_NAME,
                f"A pack with id {preview.pack_id!r} already exists.\n\n"
                f"{detail}\n\nReplace it?",
                parent=self.root,
            ):
                self._importing = False
                self.status_var.set("Import cancelled")
                return
            replace = True
        self._start_import(source, replace)

    def _start_import(self, source: Path, replace: bool) -> None:
        self._importing = True
        self.status_var.set(f"Installing {source.name}...")
        try:
            self.progress.start(12)
        except Exception:
            pass

        def work() -> None:
            try:
                result = self.app._import_pack_source_locked(
                    source, replace=replace
                )
                # Refresh even if the window is closed before the poll runs.
                try:
                    self.app.reload_library()
                except Exception:
                    log.exception("Could not reload the pack library after import")
                self._import_queue.put((result, None))
            except Exception as exc:
                self._import_queue.put((None, exc))

        threading.Thread(
            target=work, name="MechKeysPackManagerImport", daemon=True
        ).start()
        self.root.after(120, self._poll_import)

    def _poll_import(self) -> None:
        if self._closed:
            return
        try:
            if not self.root.winfo_exists():
                return
        except Exception:
            return
        try:
            result, error = self._import_queue.get_nowait()
        except queue.Empty:
            self.root.after(120, self._poll_import)
            return
        self._importing = False
        try:
            self.progress.stop()
        except Exception:
            pass
        if error is not None:
            messagebox.showerror(
                APP_NAME,
                f"Could not install sound pack:\n\n{error}",
                parent=self.root,
            )
            self.status_var.set("Import failed")
            return
        # The import worker already rescanned the library, so refresh the view
        # from that result instead of starting another scan.
        self._packs = {pack.id: pack for pack in self.app.library.packs}
        self._selected_id = result.pack_id
        self._fill_tree()
        self.status_var.set(f"Installed {result.name}")
        if messagebox.askyesno(
            APP_NAME,
            f"Installed {result.name}.\n\nUse this pack now?",
            parent=self.root,
        ):
            self.app.set_sound_pack(result.pack_id)

    def _edit(self) -> None:
        pack = self._current_pack()
        if pack is None or pack.bundled or pack.converted_from:
            return
        EditPackDialog(self.root, pack, self._after_edit)

    def _after_edit(self) -> None:
        self._start_task(
            "Reloading sound packs...",
            self.app.reload_library,
            "Pack metadata updated",
        )

    def _remove(self) -> None:
        pack = self._current_pack()
        if pack is None or pack.bundled or pack.converted_from:
            return
        if not messagebox.askyesno(
            APP_NAME,
            f"Remove {pack.name}?\n\n"
            "The pack folder is moved to MechKeys' trash so it can be restored.",
            parent=self.root,
        ):
            return
        was_active = bool(
            self.app.active_pack
            and self.app.active_pack.id == pack.id
        )
        try:
            destination = remove_pack_to_trash(pack.folder)
        except Exception as exc:
            messagebox.showerror(
                APP_NAME, f"Could not remove pack:\n\n{exc}", parent=self.root
            )
            return
        self._selected_id = "" if was_active else self._selected_id

        def task() -> None:
            new_pack = self.app.reload_library()
            if was_active and new_pack is not None:
                self.app.set_sound_pack(new_pack.id)

        self._start_task(
            "Reloading sound packs...",
            task,
            f"Moved {pack.name} to {destination}",
        )

    def _close(self) -> None:
        self._closed = True
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()
        self.root.mainloop()


class CreatePackDialog:
    """Small wizard that scaffolds a new pack in the user packs folder."""

    def __init__(self, parent: tk.Misc, app, on_created):
        self.app = app
        self.on_created = on_created
        self.root = tk.Toplevel(parent)
        self.root.title("New sound pack")
        self.root.configure(bg=window_background())
        self.root.transient(parent)
        self.root.resizable(False, False)
        self.root.grab_set()

        self.vars = {
            "name": tk.StringVar(master=self.root),
            "id": tk.StringVar(master=self.root),
            "brand": tk.StringVar(master=self.root, value="Custom"),
            "author": tk.StringVar(master=self.root),
            "license": tk.StringVar(master=self.root, value="CC0-1.0"),
            "description": tk.StringVar(master=self.root),
        }
        self.folder_var = tk.StringVar(
            master=self.root, value=str(app.library.user_dir)
        )
        self._initial = self._snapshot()
        body = ttk.Frame(self.root, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        rows = (
            ("name", "Name"),
            ("id", "Pack ID (optional)"),
            ("brand", "Brand"),
            ("author", "Creator"),
            ("license", "License"),
            ("description", "Description"),
        )
        for row, (key, label) in enumerate(rows):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(body, textvariable=self.vars[key], width=46).grid(
                row=row, column=1, sticky="ew", padx=(10, 0), pady=3
            )
        row = len(rows)
        ttk.Label(body, text="Folder").grid(row=row, column=0, sticky="w", pady=3)
        folder_row = ttk.Frame(body)
        folder_row.grid(row=row, column=1, sticky="ew", padx=(10, 0), pady=3)
        folder_row.columnconfigure(0, weight=1)
        ttk.Entry(folder_row, textvariable=self.folder_var).grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(
            folder_row, text="Browse...", command=self._browse
        ).grid(row=0, column=1, padx=(6, 0))
        ttk.Label(
            body,
            text=(
                "The folder is created under the user packs folder when it "
                "still points there. Add audio files, then validate the pack."
            ),
            style="Muted.TLabel",
            wraplength=430,
            justify="left",
        ).grid(row=row + 1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(body)
        buttons.grid(row=row + 2, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self._close).pack(side="right")
        ttk.Button(buttons, text="Create", command=self._create).pack(
            side="right", padx=(0, 6)
        )
        self.root.bind("<Escape>", lambda event: self._close())
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()

    def _browse(self) -> None:
        path = filedialog.askdirectory(
            parent=self.root, title="Pack folder", mustexist=False
        )
        if path:
            self.folder_var.set(path)

    def _snapshot(self) -> tuple:
        return (
            tuple(
                (key, variable.get()) for key, variable in sorted(self.vars.items())
            ),
            self.folder_var.get(),
        )

    def _close(self, force: bool = False) -> None:
        if (
            not force
            and self._snapshot() != self._initial
            and not messagebox.askyesno(
                APP_NAME,
                "Discard this new pack?",
                parent=self.root,
            )
        ):
            return
        try:
            self.root.grab_release()
        except Exception:
            pass
        self.root.destroy()

    def _create(self) -> None:
        name = self.vars["name"].get().strip()
        if not name:
            messagebox.showerror(APP_NAME, "A pack name is required.", parent=self.root)
            return
        base = Path(self.folder_var.get().strip() or self.app.library.user_dir)
        user_dir = self.app.library.user_dir.resolve()
        try:
            base_resolved = base.resolve()
        except OSError:
            base_resolved = base
        if base_resolved == user_dir:
            slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
            target = base / (slug or _sanitize_id(name))
        else:
            target = base
        try:
            folder = create_pack_scaffold(
                target,
                name=name,
                pack_id=self.vars["id"].get().strip(),
                brand=self.vars["brand"].get().strip() or "Custom",
                author=self.vars["author"].get().strip(),
                license=self.vars["license"].get().strip(),
                description=self.vars["description"].get().strip(),
            )
        except Exception as exc:
            messagebox.showerror(
                APP_NAME, f"Could not create the pack:\n\n{exc}", parent=self.root
            )
            return
        self._close(force=True)
        self.on_created(folder)


class EditPackDialog:
    def __init__(self, parent: tk.Misc, pack: PackInfo, on_saved):
        self.pack = pack
        self.on_saved = on_saved
        self.root = tk.Toplevel(parent)
        self.root.title(f"Edit {pack.name}")
        self.root.configure(bg=window_background())
        self.root.transient(parent)
        self.root.resizable(False, False)
        self.root.grab_set()

        self.vars: dict[str, tk.StringVar] = {}
        body = ttk.Frame(self.root, padding=16)
        body.pack(fill="both", expand=True)
        for row, (key, label) in enumerate(EDITABLE_FIELDS):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="nw", pady=3)
            value = getattr(pack, key, "") or ""
            variable = tk.StringVar(master=self.root, value=str(value))
            self.vars[key] = variable
            if key == "description":
                ttk.Entry(body, textvariable=variable, width=54).grid(
                    row=row, column=1, sticky="ew", padx=(10, 0), pady=3
                )
            else:
                ttk.Entry(body, textvariable=variable, width=54).grid(
                    row=row, column=1, sticky="ew", padx=(10, 0), pady=3
                )

        row = len(EDITABLE_FIELDS)
        ttk.Label(body, text="Normalization").grid(row=row, column=0, sticky="w", pady=3)
        self.normalize_var = tk.StringVar(
            master=self.root, value=pack.normalize or "pack"
        )
        ttk.Combobox(
            body,
            textvariable=self.normalize_var,
            values=NORMALIZE_CHOICES,
            state="readonly",
            width=16,
        ).grid(row=row, column=1, sticky="w", padx=(10, 0), pady=3)
        row += 1
        ttk.Label(body, text="Pack gain").grid(row=row, column=0, sticky="w", pady=3)
        self.gain_var = tk.DoubleVar(master=self.root, value=pack.gain)
        ttk.Spinbox(
            body, from_=0.0, to=4.0, increment=0.05, textvariable=self.gain_var, width=10
        ).grid(row=row, column=1, sticky="w", padx=(10, 0), pady=3)
        self._initial = self._snapshot()

        buttons = ttk.Frame(body)
        buttons.grid(row=row + 1, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self._close).pack(side="right")
        ttk.Button(buttons, text="Save", command=self._save).pack(
            side="right", padx=(0, 6)
        )
        self.root.bind("<Escape>", lambda event: self._close())
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()

    def _snapshot(self) -> tuple:
        try:
            gain = self.gain_var.get()
        except (tk.TclError, ValueError):
            # A partially typed number must not make Cancel/Escape fail.
            gain = "invalid"
        return (
            tuple(
                (key, variable.get()) for key, variable in sorted(self.vars.items())
            ),
            self.normalize_var.get(),
            gain,
        )

    def _close(self, force: bool = False) -> None:
        if (
            not force
            and self._snapshot() != self._initial
            and not messagebox.askyesno(
                APP_NAME,
                "Discard unsaved pack changes?",
                parent=self.root,
            )
        ):
            return
        try:
            self.root.grab_release()
        except Exception:
            pass
        self.root.destroy()

    def _save(self) -> None:
        values = {key: variable.get().strip() for key, variable in self.vars.items()}
        try:
            update_pack_metadata(
                self.pack.folder,
                {
                    **values,
                    "normalize": self.normalize_var.get(),
                    "gain": self.gain_var.get(),
                },
            )
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc), parent=self.root)
            return
        self._close(force=True)
        self.on_saved()


def run_pack_manager(app) -> None:
    PackManagerWindow(app).run()
