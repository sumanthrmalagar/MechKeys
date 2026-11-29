"""Tkinter settings window and sound-pack provenance dialogs."""

from __future__ import annotations

import logging
import queue
import sys
import threading
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

from .audio import device_selector
from .categories import GROUP_LABELS, GROUP_ORDER, HOTKEY_ACTION_LABELS, HOTKEY_ACTIONS
from .config import (
    DEFAULT_AUDIO_BUFFER,
    DEFAULT_HOLD_REPEAT_MS,
    DEFAULT_VOLUME_STEPS,
    Config,
    parse_min_interval_ms,
)
from . import tracing
from .diagnostics import read_log_tail
from .hook import hotkey_conflicts
from .pack_ui import (
    APP_NAME,
    add_pack_info as _add_pack_info,
    apply_style as _style,
    notices_path as _notices_path,
    set_window_icon as _set_window_icon,
    window_background as _window_background,
)
from .packs import PackInfo, pack_choice_labels, pack_display_label
from .schedule import parse_hhmm
from .startup import is_startup_enabled
from .utils import log_file_path, open_path, show_message

log = logging.getLogger(__name__)


def _device_choices(app) -> list[tuple[str, str]]:
    choices: list[tuple[str, str]] = [("Automatic (system default)", "")]
    current = (getattr(app.config, "output_device", "") or "").strip()
    try:
        import sounddevice as sd

        devices = list(sd.query_devices())
        for index, device in enumerate(devices):
            if int(device.get("max_output_channels", 0)) <= 0:
                continue
            host = sd.query_hostapis(device.get("hostapi", 0)).get("name", "")
            name = str(device.get("name", "?"))
            # Store a name + host-API selector rather than a PortAudio index:
            # the index can shift when a USB device is plugged in or the machine
            # reboots, while the name stays meaningful.
            choices.append((f"{index}: {name} [{host}]", device_selector(name, host)))
        if current and current not in {value for _, value in choices}:
            if current.isdigit():
                # Migrate a legacy numeric setting to the selector it resolves
                # to now, so the saved value stops depending on index order.
                try:
                    index = int(current)
                    if 0 <= index < len(devices):
                        device = devices[index]
                        host = sd.query_hostapis(
                            device.get("hostapi", 0)
                        ).get("name", "")
                        name = str(device.get("name", "?"))
                        if name:
                            choices.append(
                                (
                                    f"{index}: {name} [{host}] (current setting)",
                                    device_selector(name, host),
                                )
                            )
                            return choices
                except Exception:
                    log.debug(
                        "Could not resolve legacy output device index",
                        exc_info=True,
                    )
    except Exception:
        log.debug("Could not enumerate output devices", exc_info=True)
    if current and current not in {value for _, value in choices}:
        choices.append((f"Current setting: {current}", current))
    return choices


class SettingsWindow:
    def __init__(self, app):
        self.app = app
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} Settings")
        self.root.geometry(
            f"{min(900, max(720, self.root.winfo_screenwidth() - 160))}x"
            f"{min(760, max(520, self.root.winfo_screenheight() - 140))}"
        )
        self.root.minsize(640, 480)
        self.root.resizable(True, True)
        self.root.protocol("WM_DELETE_WINDOW", self._cancel)
        _set_window_icon(self.root, app)
        _style(master=self.root)
        self.root.configure(bg=_window_background())
        try:
            scaling = self.root.winfo_fpixels("1i") / 72.0
            self.root.tk.call("tk", "scaling", scaling)
        except Exception:
            pass

        # Bind every Tk variable to this window's own interpreter. Without an
        # explicit master, tkinter uses the process-wide default root, which may
        # belong to another window created in a different thread.
        self.enabled_var = tk.BooleanVar(master=self.root, value=app.config.enabled)
        self.key_up_var = tk.BooleanVar(master=self.root, value=app.config.key_up)
        self.volume_var = tk.DoubleVar(
            master=self.root, value=app.config.volume * 100.0
        )
        self.pitch_var = tk.DoubleVar(
            master=self.root, value=app.config.random_pitch * 100.0
        )
        self.key_up_volume_var = tk.DoubleVar(
            master=self.root, value=app.config.key_up_volume * 100.0
        )
        self.stereo_var = tk.DoubleVar(
            master=self.root, value=app.config.stereo_variation * 100.0
        )
        self.hold_repeat_var = tk.BooleanVar(
            master=self.root, value=app.config.hold_repeat
        )
        self.hold_repeat_ms_var = tk.StringVar(
            master=self.root, value=str(app.config.hold_repeat_ms)
        )
        self.mouse_var = tk.BooleanVar(
            master=self.root, value=app.config.mouse_sounds
        )
        self.per_app_enabled_var = tk.BooleanVar(
            master=self.root, value=app.config.per_app_mute_enabled
        )
        self.per_app_var = tk.StringVar(
            master=self.root, value=", ".join(app.config.per_app_mute)
        )
        self.windows_raw_var = tk.BooleanVar(
            master=self.root, value=app.config.windows_raw_input
        )
        self.mic_mute_var = tk.BooleanVar(
            master=self.root, value=app.config.mic_mute_enabled
        )
        self.trace_var = tk.BooleanVar(
            master=self.root, value=app.config.trace_enabled
        )
        self.profile_var = tk.StringVar(
            master=self.root,
            value=app.config.active_profile or "(select a profile)",
        )
        self.interval_var = tk.StringVar(
            master=self.root, value=str(app.config.min_interval_ms)
        )
        self.hotkey_var = tk.StringVar(master=self.root, value=app.config.hotkey)
        self.startup_var = tk.BooleanVar(
            master=self.root, value=is_startup_enabled()
        )
        self.loudness_var = tk.BooleanVar(
            master=self.root, value=app.config.loudness_match
        )
        self.quiet_enabled_var = tk.BooleanVar(
            master=self.root, value=app.config.quiet_hours_enabled
        )
        self.quiet_start_var = tk.StringVar(
            master=self.root, value=app.config.quiet_hours_start
        )
        self.quiet_end_var = tk.StringVar(
            master=self.root, value=app.config.quiet_hours_end
        )
        self.category_enabled_vars = {
            group: tk.BooleanVar(
                master=self.root,
                value=app.config.category_enabled.get(group, True),
            )
            for group in GROUP_ORDER
        }
        self.category_gain_vars = {
            group: tk.DoubleVar(
                master=self.root,
                value=app.config.category_gain.get(group, 1.0) * 100.0,
            )
            for group in GROUP_ORDER
        }
        self._category_gain_labels: dict[str, ttk.Label] = {}
        self.action_hotkey_vars = {
            action: tk.StringVar(
                master=self.root,
                value=app.config.action_hotkeys.get(action, ""),
            )
            for action in HOTKEY_ACTIONS
            if action != "toggle"
        }
        self.volume_steps_var = tk.StringVar(
            master=self.root,
            value=", ".join(str(step) for step in app.config.volume_steps),
        )
        self.volume_step_var = tk.DoubleVar(
            master=self.root, value=app.config.volume_step * 100.0
        )
        self.exclusive_var = tk.BooleanVar(
            master=self.root, value=app.config.audio_exclusive
        )
        self.buffer_var = tk.StringVar(
            master=self.root, value=str(app.config.audio_buffer)
        )
        self.sample_rate_var = tk.StringVar(
            master=self.root,
            value=(
                "Automatic"
                if not app.config.audio_sample_rate
                else str(app.config.audio_sample_rate)
            ),
        )
        self.input_allow_var = tk.StringVar(
            master=self.root, value=", ".join(app.config.input_allow)
        )
        self.input_exclude_var = tk.StringVar(
            master=self.root, value=", ".join(app.config.input_exclude)
        )
        self._conflict_var = tk.StringVar(master=self.root, value="")

        self.pack_choices = pack_choice_labels(app.library.packs)
        current_pack = app.active_pack or app.library.resolve(app.config)
        if (
            current_pack is not None
            and app.config.sounds_dir
            and not any(
                pack_id == current_pack.id for pack_id, _ in self.pack_choices
            )
        ):
            # A legacy sounds_dir pack is not part of library.packs; keep it
            # selectable so saving Settings does not silently drop it.
            self.pack_choices.append(
                (current_pack.id, pack_display_label(current_pack))
            )
        self.pack_var = tk.StringVar(
            master=self.root,
            value=(
                self._pack_label_for_id(current_pack.id)
                if current_pack is not None
                else "(no packs found)"
            ),
        )
        self.device_choices: list[tuple[str, str]] = [
            ("Automatic (system default)", "")
        ]
        self._device_queue: queue.Queue = queue.Queue()
        self._device_loading = False
        current_device = app.config.output_device
        if current_device:
            self.device_choices.append((f"Current setting: {current_device}", current_device))
        self.device_var = tk.StringVar(
            master=self.root, value=self.device_choices[-1][0]
        )

        self._status_var = tk.StringVar(master=self.root, value="")
        self._apply_queue: queue.Queue = queue.Queue()
        self._closed = False
        self._applying = False
        self._saved_snapshot: tuple | None = None
        self._build()
        self._saved_snapshot = self._form_snapshot()
        self._load_devices_async()

    # ------------------------------------------------------------------ build
    def _pack_label_for_id(self, pack_id: str) -> str:
        for candidate_id, label in self.pack_choices:
            if candidate_id == pack_id:
                return label
        return ""

    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        notebook = ttk.Notebook(outer)
        notebook.pack(fill="both", expand=True)

        def add_tab(builder, text: str) -> None:
            body = builder(notebook)
            # Scrollable tabs return their content frame; the scroll holder is
            # the direct Notebook child Tk requires.
            holder = getattr(body, "_mechkeys_holder", body)
            notebook.add(holder, text=text)

        add_tab(self._build_sound_tab, "Sound")
        add_tab(self._build_categories_tab, "Categories")
        add_tab(self._build_pack_tab, "Sound pack")
        add_tab(self._build_audio_tab, "Audio")
        add_tab(self._build_schedule_tab, "Schedule")
        add_tab(self._build_automation_tab, "Automation")
        add_tab(self._build_advanced_tab, "Advanced")
        add_tab(self._build_health_tab, "Health")

        # Bind at the window level: Tk does not bubble <MouseWheel> from child
        # widgets to their parent frames, so per-canvas bindings only worked
        # over empty padding.
        self.root.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self.root.bind(
            "<Button-4>", lambda event: self._scroll_canvas(event, -1), add="+"
        )
        self.root.bind(
            "<Button-5>", lambda event: self._scroll_canvas(event, 1), add="+"
        )

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Label(buttons, textvariable=self._status_var, style="Muted.TLabel").pack(
            side="left"
        )
        self._cancel_button = ttk.Button(
            buttons, text="Cancel", command=self._cancel
        )
        self._cancel_button.pack(side="right", padx=(6, 0))
        self._save_button = ttk.Button(buttons, text="Save", command=self._save)
        self._save_button.pack(side="right")
        self.root.bind("<Escape>", lambda event: self._cancel())

    @staticmethod
    def _scroll_canvas_for(widget):
        while widget is not None:
            canvas = getattr(widget, "_mechkeys_canvas", None)
            if canvas is not None:
                return canvas
            widget = getattr(widget, "master", None)
        return None

    def _on_mousewheel(self, event) -> None:
        delta = -1 if int(getattr(event, "delta", 0) or 0) > 0 else 1
        self._scroll_canvas(event, delta)

    def _scroll_canvas(self, event, delta: int) -> None:
        canvas = self._scroll_canvas_for(getattr(event, "widget", None))
        if canvas is None:
            return
        if int(getattr(event, "state", 0)) & 0x0001:
            canvas.xview_scroll(delta * 2, "units")
        else:
            canvas.yview_scroll(delta * 3, "units")

    def _scrollable(self, parent) -> ttk.Frame:
        """A scrollable tab body (helps at 125-150% DPI)."""
        holder = ttk.Frame(parent)
        holder.rowconfigure(0, weight=1)
        holder.columnconfigure(0, weight=1)
        canvas = tk.Canvas(
            holder,
            highlightthickness=0,
            borderwidth=0,
            background=_window_background(),
        )
        vertical = ttk.Scrollbar(
            holder, orient="vertical", command=canvas.yview
        )
        horizontal = ttk.Scrollbar(
            holder, orient="horizontal", command=canvas.xview
        )
        body = ttk.Frame(canvas, padding=12)
        window = canvas.create_window((0, 0), window=body, anchor="nw")
        canvas.configure(
            yscrollcommand=vertical.set, xscrollcommand=horizontal.set
        )
        canvas.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")

        def resize(_event=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all"))
            width = max(
                canvas.winfo_width(), body.winfo_reqwidth(), 1
            )
            canvas.itemconfigure(window, width=width)
            # The horizontal bar is only useful when the body really is wider
            # than the viewport; at normal sizes it is a permanent distraction.
            bbox = canvas.bbox("all")
            if bbox and (bbox[2] - bbox[0]) > canvas.winfo_width() + 1:
                horizontal.grid()
            else:
                horizontal.grid_remove()

        body.bind("<Configure>", resize)
        canvas.bind("<Configure>", resize)
        setattr(body, "_mechkeys_holder", holder)
        # Child widgets do not propagate <MouseWheel> to their parent frame.
        # Tag every scrollable body and let the window-level handler find the
        # canvas that contains the widget under the pointer.
        setattr(body, "_mechkeys_canvas", canvas)
        setattr(holder, "_mechkeys_canvas", canvas)
        return body

    def _make_scale_accessible(self, scale: ttk.Scale, label: str) -> None:
        """Give keyboard and screen-reader users a focusable, named slider.

        Tk has no native label-for association. Taking focus and announcing
        the control through the status line is the reliable Tk-level
        improvement; the visible label remains the primary association.
        """
        scale.configure(takefocus=True)
        scale.bind(
            "<FocusIn>",
            lambda event, text=label: self._status_var.set(
                f"{text} slider. Use the arrow keys to adjust."
            ),
            add="+",
        )

    def _build_sound_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(1, weight=1)

        ttk.Checkbutton(
            tab, text="Play key sounds", variable=self.enabled_var
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Checkbutton(
            tab,
            text="Play key-release sounds (when the pack provides them)",
            variable=self.key_up_var,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 10))

        ttk.Label(tab, text="Volume").grid(row=2, column=0, sticky="w", pady=2)
        volume_frame = ttk.Frame(tab)
        volume_frame.grid(row=2, column=1, sticky="ew", pady=2)
        volume_scale = ttk.Scale(
            volume_frame,
            from_=0,
            to=100,
            variable=self.volume_var,
            command=lambda value: self._volume_label.configure(
                text=f"{float(value):.0f}%"
            ),
        )
        volume_scale.pack(side="left", fill="x", expand=True)
        self._make_scale_accessible(volume_scale, "Volume")
        self._volume_label = ttk.Label(
            volume_frame, text=f"{self.volume_var.get():.0f}%", width=5
        )
        self._volume_label.pack(side="right", padx=(8, 0))

        ttk.Label(tab, text="Pitch variation").grid(row=3, column=0, sticky="w", pady=2)
        pitch_frame = ttk.Frame(tab)
        pitch_frame.grid(row=3, column=1, sticky="ew", pady=2)
        pitch_scale = ttk.Scale(
            pitch_frame,
            from_=0,
            to=15,
            variable=self.pitch_var,
            command=lambda value: self._pitch_label.configure(
                text=f"{float(value):.1f}%"
            ),
        )
        pitch_scale.pack(side="left", fill="x", expand=True)
        self._make_scale_accessible(pitch_scale, "Pitch variation")
        self._pitch_label = ttk.Label(
            pitch_frame, text=f"{self.pitch_var.get():.1f}%", width=5
        )
        self._pitch_label.pack(side="right", padx=(8, 0))

        ttk.Label(tab, text="Minimum gap per key (ms)").grid(
            row=4, column=0, sticky="w", pady=2
        )
        ttk.Spinbox(
            tab, from_=0, to=1000, increment=5, textvariable=self.interval_var, width=8
        ).grid(row=4, column=1, sticky="w", pady=2)
        ttk.Label(
            tab,
            text="Raise this only if a single key press produces double hits.",
            style="Muted.TLabel",
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))

        ttk.Label(tab, text="Key-up volume").grid(row=6, column=0, sticky="w", pady=(12, 2))
        key_up_frame = ttk.Frame(tab)
        key_up_frame.grid(row=6, column=1, sticky="ew", pady=(12, 2))
        key_up_scale = ttk.Scale(
            key_up_frame,
            from_=0,
            to=100,
            variable=self.key_up_volume_var,
            command=lambda value: self._key_up_label.configure(
                text=f"{float(value):.0f}%"
            ),
        )
        key_up_scale.pack(side="left", fill="x", expand=True)
        self._make_scale_accessible(key_up_scale, "Key-up volume")
        self._key_up_label = ttk.Label(
            key_up_frame, text=f"{self.key_up_volume_var.get():.0f}%", width=5
        )
        self._key_up_label.pack(side="right", padx=(8, 0))

        ttk.Checkbutton(
            tab,
            text="Match loudness across packs (gated RMS)",
            variable=self.loudness_var,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(12, 0))
        ttk.Label(
            tab,
            text="Keeps quiet and loud packs at a similar perceived level.",
            style="Muted.TLabel",
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Label(tab, text="Tray volume steps").grid(
            row=9, column=0, sticky="w", pady=(12, 2)
        )
        ttk.Entry(tab, textvariable=self.volume_steps_var, width=30).grid(
            row=9, column=1, sticky="w", pady=(12, 2)
        )
        ttk.Label(
            tab,
            text="Comma-separated percentages, for example 10, 25, 50, 75, 100.",
            style="Muted.TLabel",
        ).grid(row=10, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(tab, text="Volume hotkey step").grid(
            row=11, column=0, sticky="w", pady=2
        )
        step_frame = ttk.Frame(tab)
        step_frame.grid(row=11, column=1, sticky="ew", pady=2)
        step_scale = ttk.Scale(
            step_frame,
            from_=1,
            to=25,
            variable=self.volume_step_var,
            command=lambda value: self._volume_step_label.configure(
                text=f"{float(value):.0f}%"
            ),
        )
        step_scale.pack(side="left", fill="x", expand=True)
        self._make_scale_accessible(step_scale, "Volume hotkey step")
        self._volume_step_label = ttk.Label(
            step_frame, text=f"{self.volume_step_var.get():.0f}%", width=5
        )
        self._volume_step_label.pack(side="right", padx=(8, 0))

        ttk.Label(tab, text="Stereo variation").grid(
            row=12, column=0, sticky="w", pady=(12, 2)
        )
        stereo_frame = ttk.Frame(tab)
        stereo_frame.grid(row=12, column=1, sticky="ew", pady=(12, 2))
        stereo_scale = ttk.Scale(
            stereo_frame,
            from_=0,
            to=100,
            variable=self.stereo_var,
            command=lambda value: self._stereo_label.configure(
                text=f"{float(value):.0f}%"
            ),
        )
        stereo_scale.pack(side="left", fill="x", expand=True)
        self._make_scale_accessible(stereo_scale, "Stereo variation")
        self._stereo_label = ttk.Label(
            stereo_frame, text=f"{self.stereo_var.get():.0f}%", width=5
        )
        self._stereo_label.pack(side="right", padx=(8, 0))
        ttk.Label(
            tab,
            text=(
                "Adds a subtle left/right gain difference to each click. "
                "0% keeps every voice centered."
            ),
            style="Muted.TLabel",
        ).grid(row=13, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Checkbutton(
            tab,
            text="Repeat the click while a key is held down",
            variable=self.hold_repeat_var,
        ).grid(row=14, column=0, columnspan=2, sticky="w", pady=(0, 2))
        ttk.Label(tab, text="Repeat interval (ms)").grid(
            row=15, column=0, sticky="w", pady=2
        )
        ttk.Spinbox(
            tab,
            from_=20,
            to=1000,
            increment=10,
            textvariable=self.hold_repeat_ms_var,
            width=8,
        ).grid(row=15, column=1, sticky="w", pady=2)
        ttk.Label(
            tab,
            text="Off by default. Very small intervals can sound like a buzz.",
            style="Muted.TLabel",
        ).grid(row=16, column=0, columnspan=2, sticky="w", pady=(0, 8))
        return tab

    def _build_categories_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(1, weight=1)
        ttk.Label(
            tab,
            text="Enable or attenuate groups of keys. Gain is relative to the pack level.",
            style="Muted.TLabel",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        for index, group in enumerate(GROUP_ORDER, start=1):
            ttk.Checkbutton(
                tab,
                text=GROUP_LABELS.get(group, group),
                variable=self.category_enabled_vars[group],
            ).grid(row=index, column=0, columnspan=2, sticky="w", pady=3)
            gain_frame = ttk.Frame(tab)
            gain_frame.grid(row=index, column=2, sticky="e", padx=(12, 0))
            gain_scale = ttk.Scale(
                gain_frame,
                from_=0,
                to=200,
                length=150,
                variable=self.category_gain_vars[group],
                command=lambda value, g=group: self._category_gain_labels[g].configure(
                    text=f"{float(value):.0f}%"
                ),
            )
            gain_scale.pack(side="left")
            self._make_scale_accessible(
                gain_scale,
                f"{GROUP_LABELS.get(group, group)} gain",
            )
            label = ttk.Label(
                gain_frame,
                text=f"{self.category_gain_vars[group].get():.0f}%",
                width=5,
            )
            label.pack(side="left", padx=(6, 0))
            self._category_gain_labels[group] = label
        return tab

    def _build_pack_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(0, weight=1)

        top = ttk.Frame(tab)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(0, weight=1)
        self.pack_combo = ttk.Combobox(
            top,
            textvariable=self.pack_var,
            values=[label for _, label in self.pack_choices],
            state="readonly",
            width=54,
        )
        self.pack_combo.grid(row=0, column=0, sticky="ew")
        self.pack_combo.bind("<<ComboboxSelected>>", self._on_pack_change)
        ttk.Button(top, text="Preview", command=self._preview_pack).grid(
            row=0, column=1, padx=(6, 0)
        )
        ttk.Button(top, text="Details...", command=self._show_details).grid(
            row=0, column=2, padx=(6, 0)
        )
        ttk.Button(
            top, text="Manage packs...", command=self.app.open_pack_manager
        ).grid(row=1, column=0, sticky="w", pady=(8, 0))

        self._pack_info_holder = ttk.Frame(tab)
        self._pack_info_holder.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        tab.rowconfigure(1, weight=1)
        self._render_pack_info()

        folders = ttk.Frame(tab)
        folders.grid(row=2, column=0, sticky="w", pady=(10, 0))
        ttk.Button(
            folders,
            text="Open active pack folder",
            command=lambda: self._open_folder(self.app.sounds_dir),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            folders,
            text="Open user packs folder",
            command=lambda: self._open_folder(self.app.library.user_dir),
        ).pack(side="left")
        ttk.Button(
            folders,
            text="Pack warnings...",
            command=self._show_library_warnings,
        ).pack(side="left", padx=(6, 0))
        return tab

    def _build_audio_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(1, weight=1)

        ttk.Label(tab, text="Output device").grid(row=0, column=0, sticky="w")
        self.device_combo = ttk.Combobox(
            tab,
            textvariable=self.device_var,
            values=[label for label, _ in self.device_choices],
            state="readonly",
            width=62,
        )
        self.device_combo.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(tab, text="Refresh", command=self._refresh_devices).grid(
            row=0, column=2, padx=(6, 0)
        )
        auto_text = (
            "Automatic uses the PipeWire/PulseAudio/ALSA default output."
            if sys.platform.startswith("linux")
            else "Automatic uses the Windows WASAPI default output."
        )
        ttk.Label(
            tab,
            text=(
                f"{auto_text} If the sound comes from the wrong speakers, "
                "pick a device here."
            ),
            style="Muted.TLabel",
            wraplength=540,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Button(tab, text="Test sound", command=self._preview_pack).grid(
            row=2, column=0, sticky="w", pady=(14, 0)
        )

        ttk.Label(tab, text="Stream latency", style="Muted.TLabel").grid(
            row=3, column=0, sticky="w", pady=(14, 0)
        )
        info = self.app.audio.describe()
        ttk.Label(
            tab,
            text=(
                f"{info.get('latency_ms', 0)} ms, "
                f"{info.get('sample_rate') or 'n/a'} Hz, "
                f"{info.get('blocksize') or 'auto'} frame block"
            ),
        ).grid(row=3, column=1, columnspan=2, sticky="w", pady=(14, 0))

        if sys.platform.startswith("win"):
            ttk.Checkbutton(
                tab,
                text="Use WASAPI exclusive mode (lower latency; may block other apps)",
                variable=self.exclusive_var,
            ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(12, 0))

        ttk.Label(tab, text="Buffer size").grid(
            row=5, column=0, sticky="w", pady=(10, 0)
        )
        ttk.Spinbox(
            tab,
            from_=0,
            to=4096,
            increment=64,
            textvariable=self.buffer_var,
            width=8,
        ).grid(row=5, column=1, sticky="w", pady=(10, 0))
        ttk.Label(
            tab,
            text="0 lets PortAudio choose. 256-512 frames is a good low-latency start.",
            style="Muted.TLabel",
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(0, 4))

        ttk.Label(tab, text="Sample rate").grid(
            row=7, column=0, sticky="w", pady=(8, 0)
        )
        rates = ["Automatic", "44100", "48000", "96000", "192000"]
        current_rate = self.sample_rate_var.get()
        if current_rate not in rates:
            rates.append(current_rate)
        ttk.Combobox(
            tab,
            textvariable=self.sample_rate_var,
            values=rates,
            state="readonly",
            width=14,
        ).grid(row=7, column=1, sticky="w", pady=(8, 0))
        ttk.Label(
            tab,
            text=(
                "Automatic follows the output device. Exclusive mode may need "
                "the device's native rate."
            ),
            style="Muted.TLabel",
        ).grid(row=8, column=0, columnspan=3, sticky="w", pady=(0, 4))
        return tab

    def _build_schedule_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(1, weight=1)
        ttk.Checkbutton(
            tab,
            text="Silence sounds during quiet hours",
            variable=self.quiet_enabled_var,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        ttk.Label(tab, text="Start").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(tab, textvariable=self.quiet_start_var, width=10).grid(
            row=1, column=1, sticky="w", padx=(8, 0), pady=2
        )
        ttk.Label(tab, text="End").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Entry(tab, textvariable=self.quiet_end_var, width=10).grid(
            row=2, column=1, sticky="w", padx=(8, 0), pady=2
        )
        ttk.Label(
            tab,
            text=(
                "Use 24-hour HH:MM. A window such as 22:00 to 07:00 crosses "
                "midnight. The tray Pause menu can silence sounds temporarily."
            ),
            style="Muted.TLabel",
            wraplength=540,
            justify="left",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
        return tab

    def _build_automation_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(1, weight=1)

        ttk.Label(tab, text="Per-app auto-mute", style="Title.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 6)
        )
        ttk.Checkbutton(
            tab,
            text="Silence sounds while one of these apps is in the foreground",
            variable=self.per_app_enabled_var,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ttk.Checkbutton(
            tab,
            text="Mute while another app is using the microphone",
            variable=self.mic_mute_var,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ttk.Label(tab, text="Process names").grid(row=3, column=0, sticky="w")
        ttk.Entry(tab, textvariable=self.per_app_var, width=48).grid(
            row=3, column=1, sticky="ew", padx=(8, 0)
        )
        ttk.Label(
            tab,
            text=(
                "Comma-separated executable names, for example: spotify, discord, "
                "zoom. Matching is by process name only; window titles and typed "
                "text are never read. Windows reads the foreground process; Linux "
                "uses xdotool when available. The microphone mute restores your "
                "own mute state when the call ends."
            ),
            style="Muted.TLabel",
            wraplength=620,
            justify="left",
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 16))

        ttk.Label(tab, text="Mouse click sounds", style="Title.TLabel").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(0, 6)
        )
        ttk.Checkbutton(
            tab,
            text="Play sounds for mouse buttons and the wheel (opt-in)",
            variable=self.mouse_var,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ttk.Label(
            tab,
            text=(
                "Packs can provide mouse_left, mouse_right, mouse_middle, "
                "mouse_side, mouse_wheel_up and mouse_wheel_down samples. "
                "Missing samples fall back to the regular typing sound. "
                "Keyboard-only users can leave this off."
            ),
            style="Muted.TLabel",
            wraplength=620,
            justify="left",
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(0, 8))
        return tab

    def _build_advanced_tab(self, parent) -> ttk.Frame:
        tab = self._scrollable(parent)
        tab.columnconfigure(1, weight=1)

        ttk.Label(tab, text="Mute hotkey").grid(row=0, column=0, sticky="w")
        ttk.Entry(tab, textvariable=self.hotkey_var, width=32).grid(
            row=0, column=1, sticky="w", padx=(8, 0)
        )
        ttk.Button(
            tab, text="Record...", command=lambda: self._record_hotkey(self.hotkey_var)
        ).grid(row=0, column=2, padx=(6, 0))
        ttk.Label(
            tab,
            text="Example: ctrl+alt+f9. Requires at least one of ctrl/alt/win.",
            style="Muted.TLabel",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 12))

        row = 2
        ttk.Label(tab, text="Action hotkeys", style="Title.TLabel").grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 6)
        )
        row += 1
        for action in HOTKEY_ACTIONS:
            if action == "toggle":
                continue
            ttk.Label(tab, text=HOTKEY_ACTION_LABELS.get(action, action)).grid(
                row=row, column=0, sticky="w", pady=2
            )
            ttk.Entry(tab, textvariable=self.action_hotkey_vars[action], width=26).grid(
                row=row, column=1, sticky="w", padx=(8, 0), pady=2
            )
            ttk.Button(
                tab,
                text="Record...",
                command=lambda var=self.action_hotkey_vars[action]: self._record_hotkey(var),
            ).grid(row=row, column=2, padx=(6, 0), pady=2)
            row += 1
        ttk.Label(
            tab,
            text="Leave a field empty to disable that action.",
            style="Muted.TLabel",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(4, 10))
        row += 1

        ttk.Label(tab, text="Profiles", style="Title.TLabel").grid(
            row=row, column=0, columnspan=3, sticky="w", pady=(0, 4)
        )
        row += 1
        self.profile_combo = ttk.Combobox(
            tab,
            textvariable=self.profile_var,
            values=["(select a profile)"] + self._profile_choices(),
            state="readonly",
            width=30,
        )
        self.profile_combo.grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Button(
            tab, text="Apply", command=self._apply_profile_from_settings
        ).grid(row=row, column=2, padx=(6, 0), pady=2)
        row += 1
        profile_buttons = ttk.Frame(tab)
        profile_buttons.grid(row=row, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Button(
            profile_buttons,
            text="Save current as...",
            command=self._save_profile_from_settings,
        ).pack(side="left")
        ttk.Button(
            profile_buttons,
            text="Delete...",
            command=self._delete_profile_from_settings,
        ).pack(side="left", padx=(6, 0))
        row += 1
        ttk.Label(
            tab,
            text=(
                "Profiles store the last applied settings: sound pack, volume, "
                "pitch, key-up, loudness, category and repeat options. Click "
                "Save first to include unsaved edits. Applying a profile closes "
                "this window; reopen it to edit the applied values."
            ),
            style="Muted.TLabel",
            wraplength=620,
            justify="left",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 12))
        row += 1

        ttk.Checkbutton(
            tab, text="Start MechKeys when I sign in", variable=self.startup_var
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 12))
        row += 1

        ttk.Button(
            tab, text="Open config file", command=self.app._open_config
        ).grid(row=row, column=0, sticky="w", pady=2)
        row += 1
        ttk.Button(
            tab,
            text="Open log file",
            command=lambda: self._open_folder(log_file_path()),
        ).grid(row=row, column=0, sticky="w", pady=2)
        row += 1
        ttk.Button(
            tab,
            text="Open third-party notices",
            command=lambda: self._open_folder(_notices_path(self.app)),
        ).grid(row=row, column=0, sticky="w", pady=2)
        row += 1
        ttk.Label(
            tab, textvariable=self._conflict_var, style="Muted.TLabel"
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(2, 10))
        row += 1

        if sys.platform.startswith("linux"):
            ttk.Label(
                tab, text="Linux keyboard allowlist", style="Title.TLabel"
            ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 4))
            row += 1
            ttk.Entry(
                tab, textvariable=self.input_allow_var, width=48
            ).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)
            row += 1
            ttk.Label(
                tab,
                text="Optional name/path substrings; empty captures every readable keyboard.",
                style="Muted.TLabel",
            ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 8))
            row += 1
            ttk.Label(tab, text="Linux keyboard exclude").grid(
                row=row, column=0, sticky="w", pady=2
            )
            ttk.Entry(
                tab, textvariable=self.input_exclude_var, width=48
            ).grid(row=row, column=1, sticky="w", pady=2)
            row += 1
            ttk.Label(
                tab,
                text="Use --list-inputs to see device names. Exclusion wins.",
                style="Muted.TLabel",
            ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 10))
            row += 1

        if sys.platform.startswith("win"):
            ttk.Label(
                tab, text="Windows keyboard input", style="Title.TLabel"
            ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 4))
            row += 1
            ttk.Checkbutton(
                tab,
                text="Use the Raw Input worker (recommended; ignores injected keys)",
                variable=self.windows_raw_var,
            ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 2))
            row += 1
            ttk.Label(tab, text="Keyboard allowlist").grid(
                row=row, column=0, sticky="w", pady=2
            )
            ttk.Entry(tab, textvariable=self.input_allow_var, width=48).grid(
                row=row, column=1, columnspan=2, sticky="w", pady=2
            )
            row += 1
            ttk.Label(tab, text="Keyboard exclude list").grid(
                row=row, column=0, sticky="w", pady=2
            )
            ttk.Entry(tab, textvariable=self.input_exclude_var, width=48).grid(
                row=row, column=1, columnspan=2, sticky="w", pady=2
            )
            row += 1
            ttk.Label(
                tab,
                text=(
                    "Optional device-path substrings for Windows Raw Input. "
                    "Empty allowlist captures every keyboard; exclusion wins. "
                    "The pynput fallback cannot apply these filters. Use "
                    "--list-inputs to see Raw Input paths."
                ),
                style="Muted.TLabel",
                wraplength=620,
                justify="left",
            ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 10))
            row += 1

        ttk.Checkbutton(
            tab,
            text="Enable latency tracing (writes a local timing log)",
            variable=self.trace_var,
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 2))
        row += 1
        ttk.Label(
            tab,
            text=(
                "Trace points cover input, the router and the audio queue. "
                "Only opaque event numbers and timings are written; key names "
                "and typed text are never recorded."
            ),
            style="Muted.TLabel",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 10))
        row += 1

        ttk.Button(
            tab,
            text="Reset all settings to defaults",
            command=self._reset_defaults,
        ).grid(row=row, column=0, sticky="w", pady=(4, 12))
        row += 1

        ttk.Label(
            tab,
            text=(
                "Creator, license, attribution and source details are shown "
                "on the Sound pack tab. Unverified packs are marked as "
                "unofficial / unverified."
            ),
            style="Muted.TLabel",
            wraplength=540,
            justify="left",
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(12, 0))

        self.hotkey_var.trace_add(
            "write", lambda *args: self._update_conflict_hint()
        )
        for variable in self.action_hotkey_vars.values():
            variable.trace_add(
                "write", lambda *args: self._update_conflict_hint()
            )
        self._update_conflict_hint()
        return tab

    def _profile_choices(self) -> list[str]:
        lock = getattr(self.app, "_lock", None)
        if lock is None:
            return sorted(self.app.config.profiles, key=str.casefold)
        with lock:
            return sorted(self.app.config.profiles, key=str.casefold)

    def _selected_profile(self) -> str:
        value = self.profile_var.get().strip()
        if value == "(select a profile)" or value not in self.app.config.profiles:
            return ""
        return value

    def _refresh_profiles(self) -> None:
        choices = ["(select a profile)"] + self._profile_choices()
        self.profile_combo.configure(values=choices)
        current = self.app.config.active_profile
        self.profile_var.set(
            current if current in self.app.config.profiles else choices[0]
        )

    def _apply_profile_from_settings(self) -> None:
        name = self._selected_profile()
        if not name:
            messagebox.showinfo(
                APP_NAME, "Select a saved profile first.", parent=self.root
            )
            return
        if self._has_unsaved_changes() and not messagebox.askyesno(
            APP_NAME,
            "This window has unsaved settings. Applying a profile will "
            "discard them.\n\nApply the profile anyway?",
            parent=self.root,
        ):
            return
        result = self.app.apply_saved_profile_result(name)
        if not result.get("ok"):
            messagebox.showerror(
                APP_NAME,
                str(result.get("message") or f"Profile not found: {name}"),
                parent=self.root,
            )
            return
        messagebox.showinfo(
            APP_NAME,
            f"{result.get('message') or f'Profile {name!r} applied.'}\n\n"
            "Reopen Settings to edit the new values.",
            parent=self.root,
        )
        self._destroy()

    def _save_profile_from_settings(self) -> None:
        from tkinter import simpledialog

        name = simpledialog.askstring(
            "Save profile", "Profile name:", parent=self.root
        )
        if not name:
            return
        error = self.app.save_current_profile_result(name)
        if error is None:
            self._refresh_profiles()
            self._status_var.set(f"Profile saved: {name}")
        else:
            messagebox.showerror(APP_NAME, error, parent=self.root)

    def _delete_profile_from_settings(self) -> None:
        name = self._selected_profile()
        if not name:
            messagebox.showinfo(
                APP_NAME, "Select a saved profile first.", parent=self.root
            )
            return
        if not messagebox.askyesno(
            APP_NAME, f"Delete profile {name!r}?", parent=self.root
        ):
            return
        if self.app.delete_profile(name):
            self._refresh_profiles()
            self._status_var.set(f"Profile deleted: {name}")
        else:
            messagebox.showerror(
                APP_NAME,
                f"Could not delete profile {name!r}. See the log for details.",
                parent=self.root,
            )

    def _build_health_tab(self, parent) -> ttk.Frame:
        tab = ttk.Frame(parent, padding=12)
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(2, weight=1)

        ttk.Label(
            tab,
            text="Audio, pack and runtime health. Logs never contain typed text.",
            style="Muted.TLabel",
        ).grid(row=0, column=0, sticky="w")
        self._health_var = tk.StringVar(master=self.root, value="")
        ttk.Label(
            tab,
            textvariable=self._health_var,
            justify="left",
            wraplength=720,
        ).grid(row=1, column=0, sticky="w", pady=(8, 8))

        log_frame = ttk.Frame(tab)
        log_frame.grid(row=2, column=0, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self._health_text = tk.Text(
            log_frame,
            height=14,
            wrap="none",
            font=("Consolas", 9),
            state="disabled",
        )
        scrollbar = ttk.Scrollbar(
            log_frame, orient="vertical", command=self._health_text.yview
        )
        self._health_text.configure(yscrollcommand=scrollbar.set)
        self._health_text.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        buttons = ttk.Frame(tab)
        buttons.grid(row=3, column=0, sticky="w", pady=(8, 0))
        ttk.Button(
            buttons, text="Refresh", command=self._refresh_health
        ).pack(side="left")
        ttk.Button(
            buttons,
            text="Open log file",
            command=lambda: self._open_folder(log_file_path()),
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            buttons,
            text="Copy summary",
            command=self._copy_health_summary,
        ).pack(side="left", padx=(6, 0))
        trace_button = ttk.Button(
            buttons,
            text="Open trace log",
            command=self._open_trace_log,
        )
        trace_button.pack(side="left", padx=(6, 0))
        if tracing.trace_path() is None:
            trace_button.state(["disabled"])
        ttk.Button(
            buttons,
            text="Check for updates...",
            command=self.app.open_releases_page,
        ).pack(side="left", padx=(6, 0))
        self._refresh_health()
        return tab

    def _health_summary(self) -> str:
        info = self.app.audio.describe()
        library = self.app.library
        warnings = list(library.errors)
        for pack in library.packs:
            warnings.extend(pack.warnings)
        try:
            input_status = self.app._input_status()
        except Exception:
            input_status = {}
        input_label = input_status.get("backend") or "unknown"
        input_running = "running" if input_status.get("running") else "not running"
        if input_status.get("fallback"):
            input_running += ", fallback"
        lines = [
            f"Device: {info.get('device') or 'not open'}",
            f"Stream: {'active' if info.get('stream_active') else 'inactive'}, "
            f"{info.get('sample_rate') or 'n/a'} Hz, "
            f"{info.get('latency_ms')} ms, block {info.get('blocksize') or 'auto'}",
            f"Output: {'active' if info.get('stream_active') else 'inactive'}",
            f"Underruns: {info.get('callback_underflows')}  "
            f"Overflows: {info.get('callback_overflows')}  "
            f"Errors: {info.get('callback_errors')}  "
            f"Device changes: {info.get('device_changes')}",
            f"Bank: {info.get('sounds')} down / {info.get('key_up_samples')} up, "
            f"load {info.get('bank_load_ms')} ms, "
            f"cache {info.get('cache')}",
            f"Pack: {info.get('pack_name') or '(none)'} "
            f"({info.get('pack_id') or 'n/a'})",
            f"Packs: {len(library.packs)} available, {len(warnings)} warning(s)",
            f"Profile: {self.app.config.active_profile or '(none)'}",
            f"Auto-mute: {'on' if self.app.config.per_app_mute_enabled else 'off'} "
            f"{self.app.config.per_app_mute or ''}",
            f"Mic mute: {'on' if self.app.config.mic_mute_enabled else 'off'}"
            + (" (active)" if getattr(self.app, "_mic_mute", False) else ""),
            f"Input: {input_label} ({input_running})",
            f"Trace: {'on' if self.app.config.trace_enabled else 'off'}",
            f"Mouse sounds: {'on' if self.app.config.mouse_sounds else 'off'}",
        ]
        if self.app.config.load_error:
            lines.append(f"Config error: {self.app.config.load_error}")
        if getattr(self.app, "_last_save_error", ""):
            lines.append(f"Config save error: {self.app._last_save_error}")
        return "\n".join(lines)

    def _refresh_health(self) -> None:
        try:
            self._health_var.set(self._health_summary())
        except Exception:
            log.exception("Could not build the health summary")
            self._health_var.set("Could not read audio health.")
        try:
            tail = read_log_tail()
        except Exception:
            tail = ""
        text = tail.strip() or "(the log is empty)"
        self._health_text.configure(state="normal")
        self._health_text.delete("1.0", "end")
        self._health_text.insert("1.0", text)
        self._health_text.configure(state="disabled")
        self._health_text.see("end")

    def _copy_health_summary(self) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self._health_var.get())
        except Exception:
            show_message(
                "Could not copy the health summary.",
                title=f"{APP_NAME} - health",
                error=True,
            )

    def _open_trace_log(self) -> None:
        path = tracing.trace_path()
        if path is None:
            show_message(
                "Latency tracing is off. Enable it in Advanced and type a key first.",
                title=f"{APP_NAME} - trace",
            )
            return
        self._open_folder(path)

    def _record_hotkey(self, variable: tk.StringVar) -> None:
        HotkeyRecorder(self.root, variable)

    def _hotkey_map(self) -> dict[str, str]:
        mapping = {"toggle": self.hotkey_var.get()}
        for action, variable in self.action_hotkey_vars.items():
            mapping[action] = variable.get()
        return mapping

    def _update_conflict_hint(self) -> None:
        problems = hotkey_conflicts(self._hotkey_map())
        if problems:
            self._conflict_var.set("Hotkey conflict: " + "; ".join(problems[:3]))
        else:
            self._conflict_var.set("No hotkey conflicts.")

    @staticmethod
    def _parse_volume_steps(text: str) -> list[int] | None:
        parts = text.replace(";", ",").split(",")
        steps: set[int] = set()
        for part in parts:
            stripped = part.strip().rstrip("%")
            if not stripped:
                continue
            try:
                value = int(stripped)
            except ValueError:
                return None
            if not 0 <= value <= 100:
                return None
            steps.add(value)
        return sorted(steps) if steps else list(DEFAULT_VOLUME_STEPS)

    @staticmethod
    def _split_terms(text: str) -> list[str]:
        return [
            part.strip()
            for part in text.replace(";", ",").split(",")
            if part.strip()
        ]

    def _reset_defaults(self) -> None:
        if not messagebox.askyesno(
            APP_NAME,
            "Reset every setting in this window to its default value?\n\n"
            "Nothing is saved until you click Save.",
            parent=self.root,
        ):
            return
        defaults = Config()
        self.enabled_var.set(defaults.enabled)
        self.key_up_var.set(defaults.key_up)
        self.volume_var.set(defaults.volume * 100)
        self.pitch_var.set(defaults.random_pitch * 100)
        self.key_up_volume_var.set(defaults.key_up_volume * 100)
        self.interval_var.set(str(defaults.min_interval_ms))
        self.hotkey_var.set(defaults.hotkey)
        self.loudness_var.set(defaults.loudness_match)
        self.quiet_enabled_var.set(defaults.quiet_hours_enabled)
        self.quiet_start_var.set(defaults.quiet_hours_start)
        self.quiet_end_var.set(defaults.quiet_hours_end)
        self.volume_steps_var.set(
            ", ".join(str(step) for step in defaults.volume_steps)
        )
        self.volume_step_var.set(defaults.volume_step * 100)
        self.exclusive_var.set(defaults.audio_exclusive)
        self.buffer_var.set(str(DEFAULT_AUDIO_BUFFER))
        self.sample_rate_var.set("Automatic")
        self.input_allow_var.set("")
        self.input_exclude_var.set("")
        self.startup_var.set(is_startup_enabled())
        self.stereo_var.set(defaults.stereo_variation * 100)
        self.hold_repeat_var.set(defaults.hold_repeat)
        self.hold_repeat_ms_var.set(str(DEFAULT_HOLD_REPEAT_MS))
        self.mouse_var.set(defaults.mouse_sounds)
        self.per_app_enabled_var.set(defaults.per_app_mute_enabled)
        self.per_app_var.set("")
        self.windows_raw_var.set(defaults.windows_raw_input)
        self.mic_mute_var.set(defaults.mic_mute_enabled)
        self.trace_var.set(defaults.trace_enabled)
        self._refresh_profiles()
        self.profile_var.set("(select a profile)")
        for group in GROUP_ORDER:
            self.category_enabled_vars[group].set(True)
            self.category_gain_vars[group].set(100)
            label = self._category_gain_labels.get(group)
            if label is not None:
                label.configure(text="100%")
        for variable in self.action_hotkey_vars.values():
            variable.set("")
        self._volume_label.configure(text=f"{self.volume_var.get():.0f}%")
        self._pitch_label.configure(text=f"{self.pitch_var.get():.1f}%")
        self._key_up_label.configure(text=f"{self.key_up_volume_var.get():.0f}%")
        self._volume_step_label.configure(
            text=f"{self.volume_step_var.get():.0f}%"
        )
        self._stereo_label.configure(text=f"{self.stereo_var.get():.0f}%")
        default_pack = self.app.library.default()
        if default_pack is not None:
            self.pack_var.set(self._pack_label_for_id(default_pack.id))
            self._render_pack_info()
        self.device_var.set(self.device_choices[0][0])
        self._update_conflict_hint()
        self._status_var.set("Defaults restored in this window; click Save to apply.")

    def _show_library_warnings(self) -> None:
        errors = list(self.app.library.errors)
        for pack in self.app.library.packs:
            errors.extend(f"{pack.name}: {warning}" for warning in pack.warnings)
        if not errors:
            messagebox.showinfo(
                APP_NAME, "No pack warnings.", parent=self.root
            )
            return
        messagebox.showwarning(
            APP_NAME,
            "\n".join(errors[:20])
            + ("\n..." if len(errors) > 20 else ""),
            parent=self.root,
        )

    # --------------------------------------------------------------- callbacks
    def _current_pack(self) -> PackInfo | None:
        label = self.pack_var.get()
        for pack_id, pack_label in self.pack_choices:
            if pack_label == label:
                pack = self.app.library.find(pack_id)
                if pack is not None:
                    return pack
                active = getattr(self.app, "active_pack", None)
                if active is not None and active.id == pack_id:
                    return active
                return None
        return None

    def _on_pack_change(self, event=None) -> None:
        self._render_pack_info()

    def _render_pack_info(self) -> None:
        for child in self._pack_info_holder.winfo_children():
            child.destroy()
        pack = self._current_pack()
        if pack is None:
            ttk.Label(
                self._pack_info_holder, text="No sound pack selected."
            ).pack(anchor="w")
            return
        frame = _add_pack_info(self._pack_info_holder, self.app, pack)
        frame.pack(fill="both", expand=True)

    def _preview_pack(self) -> None:
        pack = self._current_pack()
        if pack is None:
            return
        if self.app.preview_pack(pack):
            self._status_var.set("Playing preview...")
        else:
            self._status_var.set(
                "Preview did not start (sounds paused/muted, another preview "
                "running, or no output stream)."
            )

    def _show_details(self) -> None:
        pack = self._current_pack()
        if pack is None:
            return
        show_pack_details(self.app, pack, parent=self.root)

    def _load_devices_async(self) -> None:
        if self._device_loading:
            return
        self._device_loading = True
        self._status_var.set("Loading audio devices...")

        def work() -> None:
            try:
                choices = _device_choices(self.app)
            except Exception:
                log.debug("Could not load audio devices", exc_info=True)
                choices = [("Automatic (system default)", "")]
            self._device_queue.put(choices)

        threading.Thread(
            target=work, name="MechKeysSettingsDevices", daemon=True
        ).start()
        self.root.after(80, self._poll_devices)

    def _poll_devices(self) -> None:
        try:
            choices = self._device_queue.get_nowait()
        except queue.Empty:
            self.root.after(80, self._poll_devices)
            return
        self._device_loading = False
        was_dirty = self._has_unsaved_changes()
        previous = self.device_var.get()
        self.device_choices = choices
        labels = [label for label, _ in self.device_choices]
        self.device_combo.configure(values=labels)
        if previous in labels:
            self.device_var.set(previous)
        else:
            configured = self.app.config.output_device
            selected = next(
                (
                    label
                    for label, value in self.device_choices
                    if value == configured
                ),
                None,
            )
            if selected is None:
                selected = next(
                    (
                        label
                        for label in labels
                        if "(current setting)" in label
                    ),
                    labels[0],
                )
            self.device_var.set(selected)
        if not was_dirty:
            # The async device list legitimately changes the initial selection;
            # do not treat that as an unsaved edit.
            self._saved_snapshot = self._form_snapshot()
        self._status_var.set("")

    def _refresh_devices(self) -> None:
        self._load_devices_async()

    def _open_folder(self, path: Path) -> None:
        try:
            open_path(Path(path))
        except Exception:
            show_message(
                f"Could not open:\n{path}",
                title=f"{APP_NAME} - open folder",
                error=True,
            )

    def _save(self) -> None:
        pack = self._current_pack()
        if pack is None:
            messagebox.showerror(APP_NAME, "Select a sound pack.", parent=self.root)
            return
        interval = parse_min_interval_ms(self.interval_var.get())
        if interval is None:
            messagebox.showerror(
                APP_NAME, "Minimum gap must be a finite number.", parent=self.root
            )
            return
        steps = self._parse_volume_steps(self.volume_steps_var.get())
        if steps is None:
            messagebox.showerror(
                APP_NAME,
                "Tray volume steps must be comma-separated numbers from 0 to 100.",
                parent=self.root,
            )
            return
        try:
            buffer_size = int(self.buffer_var.get().strip() or "0")
        except ValueError:
            messagebox.showerror(
                APP_NAME, "Buffer size must be a whole number.", parent=self.root
            )
            return
        if not 0 <= buffer_size <= 4096:
            messagebox.showerror(
                APP_NAME,
                "Buffer size must be between 0 and 4096 frames.",
                parent=self.root,
            )
            return
        rate_text = self.sample_rate_var.get().strip()
        try:
            sample_rate = 0 if rate_text.casefold().startswith("auto") else int(rate_text)
        except ValueError:
            messagebox.showerror(
                APP_NAME, "Sample rate must be a number or Automatic.", parent=self.root
            )
            return
        if sample_rate and not 8000 <= sample_rate <= 384000:
            messagebox.showerror(
                APP_NAME,
                "Sample rate must be between 8000 and 384000 Hz.",
                parent=self.root,
            )
            return
        try:
            repeat_ms = int(self.hold_repeat_ms_var.get().strip() or "60")
        except ValueError:
            messagebox.showerror(
                APP_NAME,
                "Hold-repeat interval must be a whole number of milliseconds.",
                parent=self.root,
            )
            return
        if not 20 <= repeat_ms <= 1000:
            messagebox.showerror(
                APP_NAME,
                "Hold-repeat interval must be between 20 and 1000 ms.",
                parent=self.root,
            )
            return
        device = next(
            (
                value
                for label, value in self.device_choices
                if label == self.device_var.get()
            ),
            self.app.config.output_device,
        )
        quiet_start = self.quiet_start_var.get().strip()
        quiet_end = self.quiet_end_var.get().strip()
        if parse_hhmm(quiet_start) is None or parse_hhmm(quiet_end) is None:
            messagebox.showerror(
                APP_NAME,
                "Quiet hours must use 24-hour HH:MM, for example 22:00.",
                parent=self.root,
            )
            return
        payload = {
            "enabled": self.enabled_var.get(),
            "key_up": self.key_up_var.get(),
            "volume": self.volume_var.get() / 100.0,
            "random_pitch": self.pitch_var.get() / 100.0,
            "min_interval_ms": interval,
            "hotkey": self.hotkey_var.get(),
            "sound_pack": pack.id,
            "output_device": device,
            "startup": self.startup_var.get(),
            "action_hotkeys": {
                action: variable.get().strip()
                for action, variable in self.action_hotkey_vars.items()
                if variable.get().strip()
            },
            "quiet_hours_enabled": self.quiet_enabled_var.get(),
            "quiet_hours_start": quiet_start,
            "quiet_hours_end": quiet_end,
            "category_enabled": {
                group: variable.get()
                for group, variable in self.category_enabled_vars.items()
            },
            "category_gain": {
                group: variable.get() / 100.0
                for group, variable in self.category_gain_vars.items()
            },
            "key_up_volume": self.key_up_volume_var.get() / 100.0,
            "loudness_match": self.loudness_var.get(),
            "stereo_variation": self.stereo_var.get() / 100.0,
            "hold_repeat": self.hold_repeat_var.get(),
            "hold_repeat_ms": repeat_ms,
            "mouse_sounds": self.mouse_var.get(),
            "per_app_mute_enabled": self.per_app_enabled_var.get(),
            "per_app_mute": self._split_terms(self.per_app_var.get()),
            "windows_raw_input": self.windows_raw_var.get(),
            "mic_mute_enabled": self.mic_mute_var.get(),
            "trace_enabled": self.trace_var.get(),
            "volume_steps": steps,
            "volume_step": self.volume_step_var.get() / 100.0,
            "audio_exclusive": (
                self.exclusive_var.get()
                if sys.platform.startswith("win")
                else False
            ),
            "audio_buffer": buffer_size,
            "audio_sample_rate": sample_rate,
            "input_allow": self._split_terms(self.input_allow_var.get()),
            "input_exclude": self._split_terms(self.input_exclude_var.get()),
        }
        self._save_button.state(["disabled"])
        self._cancel_button.state(["disabled"])
        self._applying = True
        self._status_var.set("Applying settings...")

        def work() -> None:
            try:
                error = self.app.apply_settings(**payload)
            except Exception as exc:
                log.exception("Could not apply settings")
                error = str(exc)
            self._apply_queue.put(error)

        threading.Thread(
            target=work, name="MechKeysSettingsApply", daemon=True
        ).start()
        self.root.after(50, self._poll_apply)

    def _poll_apply(self) -> None:
        if self._closed:
            return
        try:
            error = self._apply_queue.get_nowait()
        except queue.Empty:
            self.root.after(50, self._poll_apply)
            return
        self._applying = False
        if self._closed:
            return
        try:
            self._save_button.state(["!disabled"])
            self._cancel_button.state(["!disabled"])
        except tk.TclError:
            return
        if error:
            self._status_var.set("Could not apply settings")
            messagebox.showerror(APP_NAME, error, parent=self.root)
            return
        self._destroy()

    def _form_snapshot(self) -> tuple:
        return (
            self.pack_var.get(),
            self.device_var.get(),
            self.enabled_var.get(),
            self.key_up_var.get(),
            self.volume_var.get(),
            self.pitch_var.get(),
            self.key_up_volume_var.get(),
            self.stereo_var.get(),
            self.hold_repeat_var.get(),
            self.hold_repeat_ms_var.get(),
            self.mouse_var.get(),
            self.per_app_enabled_var.get(),
            self.per_app_var.get(),
            self.windows_raw_var.get(),
            self.mic_mute_var.get(),
            self.trace_var.get(),
            self.interval_var.get(),
            self.hotkey_var.get(),
            self.startup_var.get(),
            self.loudness_var.get(),
            self.quiet_enabled_var.get(),
            self.quiet_start_var.get(),
            self.quiet_end_var.get(),
            tuple(
                (group, variable.get())
                for group, variable in sorted(self.category_enabled_vars.items())
            ),
            tuple(
                (group, variable.get())
                for group, variable in sorted(self.category_gain_vars.items())
            ),
            tuple(
                (action, variable.get())
                for action, variable in sorted(self.action_hotkey_vars.items())
            ),
            self.volume_steps_var.get(),
            self.volume_step_var.get(),
            self.exclusive_var.get(),
            self.buffer_var.get(),
            self.sample_rate_var.get(),
            self.input_allow_var.get(),
            self.input_exclude_var.get(),
        )

    def _has_unsaved_changes(self) -> bool:
        return (
            self._saved_snapshot is not None
            and self._form_snapshot() != self._saved_snapshot
        )

    def _destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.root.destroy()
        except Exception:
            pass

    def _cancel(self) -> None:
        if self._applying:
            messagebox.showinfo(
                APP_NAME,
                "Settings are still being applied. Wait for the result before "
                "closing this window.",
                parent=self.root,
            )
            return
        if self._has_unsaved_changes() and not messagebox.askyesno(
            APP_NAME,
            "Discard unsaved settings?",
            parent=self.root,
        ):
            return
        self._destroy()

    def run(self) -> None:
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()
        self.root.mainloop()


class HotkeyRecorder:
    """Small modal window that records a key chord."""

    MODIFIER_KEYSYMS = {
        "Control_L": "ctrl",
        "Control_R": "ctrl",
        "Alt_L": "alt",
        "Alt_R": "alt",
        "Shift_L": "shift",
        "Shift_R": "shift",
        "Super_L": "win",
        "Super_R": "win",
        "Win_L": "win",
        "Win_R": "win",
        "Meta_L": "win",
        "Meta_R": "win",
    }

    NAMED_KEYSYMS = {
        "Return": "enter",
        "KP_Enter": "enter",
        "space": "space",
        "Tab": "tab",
        "Pause": "pause",
        "Insert": "insert",
        "Home": "home",
        "End": "end",
        "Prior": "page_up",
        "Next": "page_down",
        "Up": "up",
        "Down": "down",
        "Left": "left",
        "Right": "right",
        "Print": "print_screen",
        "Scroll_Lock": "scroll_lock",
        "Num_Lock": "num_lock",
        "Caps_Lock": "caps_lock",
        "Menu": "menu",
        "Delete": "delete",
        "Escape": "esc",
    }

    def __init__(self, parent: tk.Misc, variable: tk.StringVar):
        self.variable = variable
        self.root = tk.Toplevel(parent)
        self.root.title("Record hotkey")
        self.root.resizable(False, False)
        self.root.configure(bg=_window_background())
        self.root.transient(parent)
        self.root.grab_set()
        body = ttk.Frame(self.root, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(
            body,
            text="Press the shortcut you want.\nEsc cancels, Backspace clears.",
            justify="left",
        ).pack(anchor="w")
        self._status = ttk.Label(body, text="Waiting for keys...", style="Muted.TLabel")
        self._status.pack(anchor="w", pady=(8, 0))
        self.root.bind("<KeyPress>", self._on_key)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.update_idletasks()
        self.root.lift()
        self.root.focus_force()

    def _close(self) -> None:
        try:
            self.root.grab_release()
        except Exception:
            pass
        self.root.destroy()

    def _on_key(self, event) -> None:
        key = event.keysym
        if key == "Escape":
            self._close()
            return
        if key == "BackSpace":
            self.variable.set("")
            self._close()
            return
        if key in self.MODIFIER_KEYSYMS:
            self._status.configure(text=f"{self.MODIFIER_KEYSYMS[key]} held...")
            return
        if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
            key_name = key.lower()
        elif key in self.NAMED_KEYSYMS:
            key_name = self.NAMED_KEYSYMS[key]
        elif len(key) == 1 and key.isprintable():
            key_name = key.lower()
        else:
            self._status.configure(text=f"Unsupported key: {key}")
            return

        modifiers: list[str] = []
        state = int(getattr(event, "state", 0))
        if state & 0x0004:
            modifiers.append("ctrl")
        # Tk maps Alt to Mod1 on most builds; some Windows builds report it
        # through the high 0x20000 bit instead.
        if state & 0x0008 or state & 0x20000:
            modifiers.append("alt")
        if state & 0x0001:
            modifiers.append("shift")
        # Windows may not set a state bit for the Win key; the keysym name
        # still tells us if it is held in some Tk builds.
        if state & 0x0040 or state & 0x0080:
            modifiers.append("win")
        ordered = [mod for mod in ("ctrl", "alt", "shift", "win") if mod in modifiers]
        text = "+".join(ordered + [key_name])
        from .hook import parse_hotkey

        if parse_hotkey(text) is None:
            self._status.configure(
                text="Use at least one of Ctrl/Alt/Win, plus a key."
            )
            return
        self.variable.set(text)
        self._close()


def run_settings(app) -> None:
    SettingsWindow(app).run()


class PackDetailsWindow:
    def __init__(self, app, pack: PackInfo, parent: tk.Misc | None = None):
        self.app = app
        self.pack = pack
        self.parent = parent
        if parent is None:
            self.root = tk.Tk()
            self._owns_mainloop = True
        else:
            self.root = tk.Toplevel(parent)
            self._owns_mainloop = False
        self.root.title(f"{APP_NAME} - {pack.name}")
        self.root.geometry("640x560")
        self.root.minsize(520, 420)
        self.root.resizable(True, True)
        _set_window_icon(self.root, app)
        _style(master=self.root)
        self.root.configure(bg=_window_background())
        body = ttk.Frame(self.root, padding=14)
        body.pack(fill="both", expand=True)
        frame = _add_pack_info(body, app, pack)
        frame.pack(fill="both", expand=True)
        buttons = ttk.Frame(body)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(
            buttons,
            text="Open pack folder",
            command=lambda: open_path(Path(pack.folder)),
        ).pack(side="left")
        ttk.Button(buttons, text="Close", command=self.root.destroy).pack(side="right")
        self.root.bind("<Escape>", lambda event: self.root.destroy())
        if not self._owns_mainloop:
            self.root.transient(parent)
            self.root.grab_set()

    def run(self) -> None:
        if self._owns_mainloop:
            self.root.update_idletasks()
            self.root.lift()
            self.root.focus_force()
            self.root.mainloop()


def show_pack_details(
    app, pack: PackInfo, parent: tk.Misc | None = None
) -> None:
    try:
        PackDetailsWindow(app, pack, parent).run()
    except Exception as exc:
        log.exception("Could not open pack details")
        show_message(
            f"Could not open pack details.\n\n{exc}",
            title=f"{APP_NAME} - pack details",
            error=True,
        )
