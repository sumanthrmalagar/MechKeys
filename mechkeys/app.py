"""Application entry point and tray UI."""

from __future__ import annotations

import argparse
import json
import logging
import math
import random
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pystray
import sounddevice as sd

from . import __version__
from .apps import ProcessWatcher
from .audio import AudioEngine, SoundBank, display_device_hint
from .categories import (
    GROUP_ORDER,
    HOTKEY_ACTION_LABELS,
    HOTKEY_ACTIONS,
    category_enabled,
    category_gain,
)
from .config import (
    CONFIG_SCHEMA,
    Config,
    ConfigError,
    backup_config,
    config_from_dict,
    config_lock,
    config_path,
    load_config,
    merge_config_dicts,
    mtime_ns,
    read_config,
    resolve_sounds_dir,
    save_config,
    update_config,
)
from .control import ControlServer, query_command, send_action
from .hook import (
    HotkeyBinding,
    HookSettings,
    create_key_router,
    hotkey_conflicts,
    parse_hotkey,
)
from .icon import ensure_icons
from .importer import (
    import_pack_source,
    inspect_pack_source,
    installed_source_hash,
    preview_format_label,
)
from .mic_activity import MicWatcher
from .mouse import create_mouse_router
from .packs import PackInfo, PackLibrary, pack_fingerprint
from .profiles import (
    apply_profile as apply_profile_values,
    capture_profile,
    clean_profile_name,
    next_profile_name,
    profile_capacity_error,
    sanitize_profiles,
)
from . import tracing
from .schedule import (
    PAUSE_FOREVER,
    in_quiet_hours,
    pause_active,
    pause_until_iso,
    parse_hhmm,
)
from .startup import (
    create_start_menu_shortcut,
    disable_startup,
    enable_startup,
    is_startup_enabled,
    remove_start_menu_shortcut,
)
from .utils import (
    APP_NAME,
    acquire_single_instance,
    ask_yes_no,
    base_dir,
    data_dir,
    enable_dpi_awareness,
    install_exception_hooks,
    instance_running,
    log_file_path,
    open_path,
    setup_logging,
    show_message,
)

log = logging.getLogger(__name__)

VOLUME_STEPS = (20, 40, 60, 80, 100)
# Bound the total time spent waiting for background workers on exit. Each
# individual join has its own timeout; without a shared deadline a wedged
# watcher could delay the tray process by tens of seconds.
SHUTDOWN_JOIN_SECONDS = 6.0
APP_DESCRIPTION = "System-wide mechanical keyboard sounds"
RELEASES_URL = "https://github.com/sumanthrmalagar/MechKeys/releases/latest"


def _log_location_text() -> str:
    """Best-effort log path for messages shown when the data folder is broken."""
    try:
        return str(log_file_path())
    except Exception:
        return "(log path unavailable)"


class MechKeysApp:
    def __init__(self, config: Config | None = None):
        self.base = base_dir()
        self.config_file = config_path()
        self.config = config or load_config(self.config_file)
        # "Until restart" is a sentinel, not a real timestamp.
        if self.config.pause_until == PAUSE_FOREVER:
            self.config.pause_until = ""
            try:
                save_config(self.config, self.config_file)
            except (ConfigError, OSError):
                pass
        self._config_mtime = mtime_ns(self.config_file)
        # Snapshot of the config as last read/written. A save uses it to merge
        # any hand edit that landed since (PR-03).
        self._config_baseline: dict[str, Any] = self.config.to_dict()
        # Set when config.json exists but cannot be parsed. Remembering the
        # failed mtime prevents the watcher from re-reading and logging the
        # same error every second.
        self._config_error_mtime: int | None = None
        self._lock = threading.RLock()
        self._apply_lock = threading.RLock()
        self._config_write_warned = False
        self._last_save_error = ""
        self._config_save_notified = False
        self._active_fingerprint = ""
        self._watcher_stop = threading.Event()
        self._watcher: threading.Thread | None = None
        self._stopped = False
        self._icon: pystray.Icon | None = None
        self._icons = None
        self._preview_lock = threading.Lock()
        # Set while a pack audition is playing so real keystrokes are not
        # mixed into the preview pack.
        self._preview_playing = threading.Event()
        self._preload_lock = threading.Lock()
        self._import_lock = threading.Lock()
        # Serializes source inspection/preview/import so two UI paths cannot
        # convert the same archive at the same time (P3-14).
        self._source_lock = threading.Lock()
        self._reload_lock = threading.Lock()
        self._about_lock = threading.Lock()
        self._window_lock = threading.Lock()
        self._settings_open = False
        self._pack_manager_open = False
        self._busy_label = ""

        # Pack switches are serialized on a worker so a large pack never
        # freezes the tray. The pending deque is bounded: the newest request
        # wins if the user clicks several packs quickly.
        self._pack_cond = threading.Condition()
        self._pack_queue: deque[tuple[PackInfo, bool, bool]] = deque(maxlen=1)
        self._pack_worker: threading.Thread | None = None
        self._pack_worker_stop = threading.Event()
        self._pack_loading_id = ""
        self._last_pack_load: tuple[str, bool, float] | None = None

        # Effective on/off state changes with pause timers and quiet hours.
        self._state_stop = threading.Event()
        self._state_thread: threading.Thread | None = None
        self._last_effective: bool | None = None
        self._control: ControlServer | None = None

        # Optional per-app auto-mute and mouse sounds. Both are opt-in and
        # start only when enabled in the config.
        self._process_mute = False
        self._process_name = ""
        self._process_watcher: ProcessWatcher | None = None
        self._process_lock = threading.Lock()
        self._mouse_router = None
        self._mouse_lock = threading.Lock()

        # Runtime-only microphone mute. The user's own mute is never changed.
        self._mic_mute = False
        self._mic_watcher: MicWatcher | None = None

        self.library = PackLibrary(self.base)
        self.library.scan()
        self.active_pack = self.library.resolve(self.config)
        if self.active_pack is not None:
            try:
                self._active_fingerprint = pack_fingerprint(self.active_pack.folder)
            except Exception:
                self._active_fingerprint = ""
        self.sounds_dir = (
            self.active_pack.folder
            if self.active_pack is not None
            else resolve_sounds_dir(self.config, self.base)
        )
        self.output_hint = self.config.output_device
        self.audio = AudioEngine(
            self.sounds_dir,
            volume=self.config.volume,
            random_pitch=self.config.random_pitch,
            output_device=self.output_hint,
            pack_info=self.active_pack,
            exclusive=self.config.audio_exclusive,
            blocksize=self.config.audio_buffer or 0,
            sample_rate=self.config.audio_sample_rate,
            stereo_variation=self.config.stereo_variation,
        )
        self.audio.set_loudness_match(self.config.loudness_match)
        self.audio.set_notifier(self._notify)
        self.router = create_key_router(
            on_sound=self._on_sound,
            on_toggle=self.toggle,
            on_key_up=self._on_key_up,
            on_action=self._on_hotkey_action,
            on_fallback_failed=lambda message: self._notify("error", message),
        )
        self._apply_router_settings()
        self._last_effective = self._sounds_active()

    # ------------------------------------------------------------------ setup
    def run(self) -> int:
        tracing.init_from_environment()
        if not tracing.enabled():
            tracing.set_enabled(bool(self.config.trace_enabled))
        if self.active_pack is None:
            show_message(
                "MechKeys could not find any usable sound packs.\n\n"
                f"Checked:\n  {self.library.bundled_dir}\n  {self.library.user_dir}\n\n"
                "Reinstall MechKeys or add a pack folder and try again.",
                title=f"{APP_NAME} - sound packs",
                error=True,
            )
            return 1
        try:
            self.audio.start()
        except Exception as exc:
            log.exception("Audio engine failed to start")
            target = (
                sys.executable
                if getattr(sys, "frozen", False)
                else str(self.base / "main.py")
            )
            show_message(
                "MechKeys could not start the audio engine.\n\n"
                f"{exc}\n\n"
                "Run this for diagnostics:\n"
                f'  "{target}" --doctor',
                title=f"{APP_NAME} - audio error",
                error=True,
            )
            return 1

        try:
            self.router.start()
        except Exception as exc:
            log.exception("Keyboard listener failed to start")
            hint = ""
            if sys.platform.startswith("linux"):
                hint = (
                    "\n\nOn Linux, MechKeys must be able to read /dev/input. "
                    "Add your user to the input group:\n"
                    "  sudo usermod -aG input $USER\n"
                    "Then log out and back in."
                )
            show_message(
                f"MechKeys could not start the keyboard listener.\n\n{exc}{hint}",
                title=f"{APP_NAME} - keyboard error",
                error=True,
            )
            self._stop_all()
            return 1
        self._start_config_watcher()

        try:
            self._icons = ensure_icons(data_dir(create=True))
            self._build_tray()
        except Exception as exc:
            log.exception("Could not create tray icon")
            show_message(
                f"MechKeys could not create its tray icon.\n\n{exc}",
                title=f"{APP_NAME} - startup error",
                error=True,
            )
            self._stop_all()
            return 1

        if not self.audio.describe().get("stream_active"):
            self._notify(
                "warning",
                "No audio output is available yet. MechKeys will start "
                "playing when a device appears.",
            )
        self._start_pack_worker()
        self._start_state_watcher()
        self._sync_process_watch()
        self._sync_mouse_sounds()
        self._sync_mic_watch()
        self._control = ControlServer(self._handle_control)
        self._control.start()

        log.info(
            "MechKeys started: enabled=%s volume=%d%% hotkey=%r pack=%r sounds=%s",
            self.config.enabled,
            round(self.config.volume * 100),
            self.config.hotkey,
            self.active_pack.name if self.active_pack else "",
            self.sounds_dir,
        )
        try:
            self._icon.run()  # type: ignore[union-attr]
        finally:
            self._stop_all()
        return 0

    def _icon_active(self) -> bool:
        """Icon state: intended-on *and* actually producing output."""
        return self._sounds_active() and self._output_active()

    def _build_tray(self) -> None:
        icons = self._icons
        assert icons is not None
        image = icons.on if self._icon_active() else icons.off
        self._icon = pystray.Icon(
            "MechKeys",
            image,
            self._icon_title(),
            self._build_menu(),
        )

    def _build_menu(self) -> pystray.Menu:
        volume_items: list[pystray.MenuItem] = []
        for percent in self._volume_steps():
            volume_items.append(
                pystray.MenuItem(
                    f"{percent}%",
                    self._tray_action(
                        lambda p=percent: self.set_volume(p / 100.0)
                    ),
                    checked=self._volume_checked(percent),
                    radio=True,
                )
            )
        volume_items.extend(
            [
                pystray.MenuItem(
                    self._custom_volume_label,
                    self._tray_action(self._prompt_custom_volume),
                    checked=self._custom_volume_checked,
                    radio=True,
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    self._volume_step_label(1),
                    self._tray_action(lambda: self.adjust_volume(1)),
                ),
                pystray.MenuItem(
                    self._volume_step_label(-1),
                    self._tray_action(lambda: self.adjust_volume(-1)),
                ),
            ]
        )
        volume_menu = pystray.Menu(*volume_items)
        pause_menu = pystray.Menu(
            *[
                pystray.MenuItem(
                    label,
                    self._tray_action(lambda minutes=minutes: self.pause_minutes(minutes)),
                )
                for label, minutes in (
                    ("15 minutes", 15),
                    ("30 minutes", 30),
                    ("1 hour", 60),
                    ("2 hours", 120),
                )
            ],
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Until restart",
                self._tray_action(self.pause_forever),
            ),
            pystray.MenuItem(
                "Resume now",
                self._tray_action(self.resume),
                enabled=lambda item: self._pause_is_active(),
            ),
        )
        return pystray.Menu(
            pystray.MenuItem(
                self._mute_title,
                self._tray_action(self.toggle),
                default=True,
            ),
            pystray.MenuItem("Settings...", self._tray_action(self.open_settings)),
            pystray.MenuItem(
                "Manage sound packs...",
                self._tray_action(self.open_pack_manager),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Volume", volume_menu),
            pystray.MenuItem("Pause", pause_menu),
            pystray.MenuItem(
                "Key-up sounds",
                self._tray_action(self.toggle_key_up),
                checked=lambda item: self.config.key_up,
            ),
            pystray.MenuItem(
                "Mouse click sounds",
                self._tray_action(self.toggle_mouse_sounds),
                checked=lambda item: self.config.mouse_sounds,
            ),
            pystray.MenuItem(
                "Auto-mute in selected apps",
                self._tray_action(self.toggle_per_app_mute),
                checked=lambda item: self.config.per_app_mute_enabled,
            ),
            pystray.MenuItem("Sound pack", self._build_pack_menu()),
            pystray.MenuItem("Profiles", self._build_profile_menu()),
            pystray.MenuItem(
                "Start with Windows"
                if sys.platform.startswith("win")
                else "Start at login",
                self._tray_action(self._toggle_startup),
                checked=lambda item: is_startup_enabled(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Open config file",
                self._tray_action(self._open_config),
            ),
            pystray.MenuItem(
                "Open sounds folder",
                self._tray_action(self._open_sounds),
            ),
            pystray.MenuItem(
                "Reload config && sounds",
                self._tray_action(self.reload_config),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Check for updates...",
                self._tray_action(self.open_releases_page),
            ),
            pystray.MenuItem(
                "About MechKeys",
                self._tray_action(self._about),
            ),
            pystray.MenuItem("Exit", self._tray_action(self.quit)),
        )

    def _quiet_hours_active(self) -> bool:
        if not self.config.quiet_hours_enabled:
            return False
        return in_quiet_hours(
            datetime.now(),
            self.config.quiet_hours_start,
            self.config.quiet_hours_end,
        )

    def _pause_is_active(self) -> bool:
        return pause_active(self.config.pause_until)

    def _sounds_active(self) -> bool:
        return (
            bool(self.config.enabled)
            and not self._pause_is_active()
            and not self._quiet_hours_active()
            and not getattr(self, "_process_mute", False)
            and not getattr(self, "_mic_mute", False)
        )

    def _output_active(self) -> bool:
        """Whether the audio engine currently has an open, active stream."""
        try:
            return bool(self.audio.describe().get("stream_active"))
        except Exception:
            return False

    def _input_status(self) -> dict:
        """Describe the actual keyboard backend, not just the config intent."""
        router = getattr(self, "router", None)
        fallback = bool(getattr(router, "using_fallback", False))
        running = bool(getattr(router, "is_running", False))
        if fallback:
            backend = "pynput (fallback)"
        elif sys.platform.startswith("win"):
            backend = "raw" if self.config.windows_raw_input else "pynput"
        elif sys.platform.startswith("linux"):
            backend = "evdev"
        else:
            backend = "pynput"
        return {
            "backend": backend,
            "running": running,
            "fallback": fallback,
            "configured": (
                "raw" if self.config.windows_raw_input else "pynput"
            )
            if sys.platform.startswith("win")
            else backend,
        }

    def _state_label(self) -> str:
        if not self.config.enabled:
            return "OFF"
        if self._pause_is_active():
            return "PAUSED"
        if self._quiet_hours_active():
            return "QUIET HOURS"
        if getattr(self, "_process_mute", False):
            return "APP MUTED"
        if getattr(self, "_mic_mute", False):
            return "MIC IN USE"
        if not self._output_active():
            return "NO OUTPUT"
        return "ON"

    def _icon_title(self) -> str:
        title = f"MechKeys - sounds {self._state_label()}"
        if self._busy_label:
            title += f" ({self._busy_label})"
        if self.config.load_error:
            title += " (config.json needs repair)"
        elif self._last_save_error:
            title += " (config not saved)"
        if not self._input_status().get("running"):
            title += " (keyboard input unavailable)"
        return title

    def _mute_title(self, item=None) -> str:
        if self.config.enabled:
            if self._pause_is_active():
                return "Sounds are paused (click to resume)"
            if self._quiet_hours_active():
                return "Quiet hours are active (click to resume)"
            if getattr(self, "_process_mute", False):
                name = getattr(self, "_process_name", "") or "an app"
                return f"Muted while {name} is active"
            if getattr(self, "_mic_mute", False):
                return "Muted while the microphone is in use"
            if not self._output_active():
                return "No audio output is available (click to mute)"
            return "Sounds are ON (click to mute)"
        return "Sounds are OFF (click to unmute)"

    def _volume_steps(self) -> list[int]:
        values = self.config.volume_steps or list(VOLUME_STEPS)
        steps: set[int] = set()
        for value in values:
            try:
                step = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if 0 <= step <= 100:
                steps.add(step)
        return sorted(steps) or list(VOLUME_STEPS)

    def _volume_on_step(self) -> bool:
        return any(
            abs(self.config.volume - step / 100.0) < 0.005
            for step in self._volume_steps()
        )

    def _volume_checked(self, percent: int):
        return lambda item: abs(self.config.volume - percent / 100.0) < 0.005

    def _custom_volume_label(self, item=None) -> str:
        if self._volume_on_step():
            return "Custom volume..."
        return f"Custom: {round(self.config.volume * 100)}%"

    def _custom_volume_checked(self, item=None) -> bool:
        return not self._volume_on_step()

    def _volume_step_label(self, direction: int) -> str:
        percent = round(self.config.volume_step * 100)
        return f"{'Increase' if direction > 0 else 'Decrease'} ({percent}%)"

    def _prompt_custom_volume(self) -> None:
        def run() -> None:
            try:
                import tkinter as tk
                from tkinter import simpledialog

                root = tk.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                try:
                    value = simpledialog.askinteger(
                        "MechKeys volume",
                        "Volume percent (0-100):",
                        parent=root,
                        initialvalue=round(self.config.volume * 100),
                        minvalue=0,
                        maxvalue=100,
                    )
                finally:
                    root.destroy()
                if value is not None:
                    self.set_volume(value / 100.0)
            except Exception:
                log.exception("Could not open the custom volume dialog")

        threading.Thread(
            target=run, name="MechKeysVolumeDialog", daemon=True
        ).start()

    def _build_pack_menu(self) -> pystray.Menu:
        def current_label(item=None) -> str:
            current = self.active_pack
            if current is None:
                return "No pack selected"
            suffix = "" if current.verified else " (unverified)"
            return f"Current: {current.name}{suffix}"

        items: list[pystray.MenuItem] = [
            pystray.MenuItem(
                current_label, self._tray_action(lambda: None), enabled=False
            ),
            pystray.Menu.SEPARATOR,
        ]

        favorites = [
            pack
            for pack in (self.library.find(pid) for pid in self.config.favorite_packs)
            if pack is not None
        ]
        if favorites:
            items.append(
                pystray.MenuItem(
                    "Favorites",
                    pystray.Menu(
                        *[self._pack_menu_item(pack) for pack in favorites]
                    ),
                )
            )
        recent = [
            pack
            for pack in (self.library.find(pid) for pid in self.config.recent_packs)
            if pack is not None
        ]
        if recent:
            items.append(
                pystray.MenuItem(
                    "Recent",
                    pystray.Menu(
                        *[self._pack_menu_item(pack) for pack in recent]
                    ),
                )
            )
        items.append(
            pystray.MenuItem(
                "Random pack",
                self._tray_action(self.random_pack),
            )
        )
        items.append(
            pystray.MenuItem(
                "Favorite current pack",
                self._tray_action(self.toggle_favorite_current),
                checked=lambda item: bool(
                    self.active_pack
                    and self.active_pack.id in self.config.favorite_packs
                ),
            )
        )
        items.append(pystray.Menu.SEPARATOR)

        groups = self.library.groups()
        if groups:
            for brand, packs in groups.items():
                pack_items = [self._pack_menu_item(pack) for pack in packs]
                items.append(pystray.MenuItem(brand, pystray.Menu(*pack_items)))
        else:
            items.append(
                pystray.MenuItem(
                    "No packs found", self._tray_action(lambda: None), enabled=False
                )
            )

        items.extend(
            [
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "Find a pack...",
                    self._tray_action(self.open_pack_manager),
                ),
                pystray.MenuItem(
                    "Preview current pack",
                    self._tray_action(self.preview_pack),
                ),
                pystray.MenuItem(
                    "Pack details...",
                    self._tray_action(self._pack_details),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    "Import pack (.zip)...",
                    self._tray_action(lambda: self._import_pack(folder=False)),
                ),
                pystray.MenuItem(
                    "Import pack (folder)...",
                    self._tray_action(lambda: self._import_pack(folder=True)),
                ),
                pystray.MenuItem(
                    "Open packs folder",
                    self._tray_action(self._open_packs),
                ),
                pystray.MenuItem(
                    "Browse online packs",
                    self._tray_action(self._browse_packs),
                ),
                pystray.MenuItem(
                    "Reload sound packs",
                    self._tray_action(self._reload_packs),
                ),
            ]
        )
        return pystray.Menu(*items)

    def _build_profile_menu(self) -> pystray.Menu:
        items: list[pystray.MenuItem] = []
        for name in sorted(self.config.profiles, key=str.casefold):
            items.append(
                pystray.MenuItem(
                    name,
                    self._tray_action(
                        lambda profile_name=name: self.apply_saved_profile(
                            profile_name
                        )
                    ),
                    checked=lambda item, profile_name=name: (
                        self.config.active_profile == profile_name
                    ),
                    radio=True,
                )
            )
        if items:
            items.append(pystray.Menu.SEPARATOR)
        items.extend(
            [
                pystray.MenuItem(
                    "Save current as profile...",
                    self._tray_action(self.save_profile_dialog),
                ),
                pystray.MenuItem(
                    "Next profile",
                    self._tray_action(self.next_profile),
                    enabled=lambda item: bool(self.config.profiles),
                ),
                pystray.MenuItem(
                    "Delete profile...",
                    self._tray_action(self._delete_profile_dialog),
                    enabled=lambda item: bool(self.config.profiles),
                ),
            ]
        )
        return pystray.Menu(*items)

    def _pack_menu_item(self, pack: PackInfo) -> pystray.MenuItem:
        return pystray.MenuItem(
            pack.name if pack.verified else f"{pack.name} (unverified)",
            self._tray_action(lambda pack_id=pack.id: self.set_sound_pack(pack_id)),
            checked=self._pack_checked(pack.id),
            radio=True,
        )

    def random_pack(self) -> bool:
        packs = self.library.packs
        if not packs:
            self._notify("info", "No sound packs are available.")
            return False
        choices = [
            pack
            for pack in packs
            if self.active_pack is None or pack.id != self.active_pack.id
        ] or packs
        self.set_sound_pack(random.choice(choices).id)
        return True

    def toggle_favorite_current(self) -> bool:
        if self.active_pack is None:
            return False
        return self.toggle_favorite(self.active_pack.id)

    def toggle_favorite(self, pack_id: str) -> bool:
        if self.library.find(pack_id) is None:
            return False
        with self._apply_lock:
            with self._lock:
                favorites = [
                    item for item in self.config.favorite_packs if item != pack_id
                ]
                if len(favorites) == len(self.config.favorite_packs):
                    favorites.insert(0, pack_id)
                self.config.favorite_packs = favorites[:64]
                saved = self._save_config_locked()
        self._rebuild_tray_menu()
        self._refresh_tray()
        log.info(
            "Pack %s %s favorites",
            pack_id,
            "added to" if pack_id in self.config.favorite_packs else "removed from",
        )
        return saved

    def _record_recent_pack(self, pack_id: str) -> None:
        with self._apply_lock:
            with self._lock:
                recent = [
                    item for item in self.config.recent_packs if item != pack_id
                ]
                recent.insert(0, pack_id)
                self.config.recent_packs = recent[:8]
                self._save_config_locked()

    def _pack_checked(self, pack_id: str):
        return lambda item: bool(self.active_pack and self.active_pack.id == pack_id)

    @staticmethod
    def _tray_action(action):
        def callback(icon, item):
            try:
                action()
            except Exception:
                log.exception("Tray action failed")

        return callback

    # -------------------------------------------------------------- state/UI
    def _notify(self, kind: str, message: str) -> None:
        """Show a tray notification without ever blocking the caller."""
        log.info("Notification [%s]: %s", kind, message)
        self._refresh_tray()
        icon = self._icon
        if icon is None:
            return
        try:
            icon.notify(message, APP_NAME)
        except Exception:
            log.debug("Could not show tray notification", exc_info=True)

    def _refresh_tray(self) -> None:
        icon = self._icon
        icons = self._icons
        if icon is None or icons is None:
            return
        try:
            icon.icon = icons.on if self._icon_active() else icons.off
            icon.title = self._icon_title()
            icon.update_menu()
        except Exception:
            log.debug("Could not refresh tray icon", exc_info=True)

    def toggle(self, target: bool | None = None) -> bool:
        """Toggle sounds, or apply an explicit target for idempotent control.

        ``target`` is used by the CLI, which reads the current state first and
        then asks for a specific end state; repeating the command cannot flip
        the value twice.
        """
        with self._apply_lock:
            with self._lock:
                # A click on the tray/hotkey should always produce audible
                # feedback, even when a pause timer or quiet hours is active.
                quiet = self._quiet_hours_active()
                if self._pause_is_active() or quiet:
                    enabled = True
                    self.config.pause_until = ""
                    if quiet:
                        # Otherwise the click would be a no-op while the
                        # schedule keeps silencing everything.
                        self.config.quiet_hours_enabled = False
                else:
                    enabled = (
                        not self.config.enabled if target is None else bool(target)
                    )
                self.config.enabled = enabled
                volume = self.config.volume
                saved = self._save_config_locked()
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
        self._refresh_tray()
        if quiet:
            self._notify(
                "info",
                "Quiet hours were turned off so the click produces sound.",
            )
        log.info("Sounds %s", "ON" if enabled else "OFF")
        return saved

    def set_enabled(self, enabled: bool) -> bool:
        with self._apply_lock:
            with self._lock:
                self.config.enabled = bool(enabled)
                if enabled:
                    self.config.pause_until = ""
                volume = self.config.volume
                saved = self._save_config_locked()
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
        self._refresh_tray()
        log.info("Sounds %s", "ON" if enabled else "OFF")
        return saved

    def pause_minutes(self, minutes: float) -> bool:
        with self._apply_lock:
            with self._lock:
                self.config.enabled = True
                self.config.pause_until = pause_until_iso(minutes)
                volume = self.config.volume
                saved = self._save_config_locked()
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
        self._refresh_tray()
        log.info("Sounds paused for %s minutes", minutes)
        return saved

    def pause_forever(self) -> bool:
        with self._apply_lock:
            with self._lock:
                self.config.enabled = True
                self.config.pause_until = PAUSE_FOREVER
                volume = self.config.volume
                saved = self._save_config_locked()
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
        self._refresh_tray()
        log.info("Sounds paused until restart")
        return saved

    def resume(self) -> bool:
        with self._apply_lock:
            with self._lock:
                self.config.enabled = True
                self.config.pause_until = ""
                volume = self.config.volume
                saved = self._save_config_locked()
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
        self._refresh_tray()
        log.info("Sounds resumed")
        return saved

    def toggle_key_up(self) -> None:
        with self._apply_lock:
            with self._lock:
                self.config.key_up = not self.config.key_up
                self.config.active_profile = ""
                enabled = self.config.key_up
                self._save_config_locked()
        self._refresh_tray()
        log.info("Key-up sounds %s", "ON" if enabled else "OFF")

    def toggle_mouse_sounds(self) -> None:
        with self._apply_lock:
            with self._lock:
                self.config.mouse_sounds = not self.config.mouse_sounds
                enabled = self.config.mouse_sounds
                saved = self._save_config_locked()
            self._sync_mouse_sounds()
        self._rebuild_tray_menu()
        self._refresh_tray()
        if not saved:
            self._notify(
                "error",
                "Mouse click sounds changed for this session but could not be "
                "saved to config.json.",
            )
        else:
            self._notify(
                "info",
                "Mouse click sounds enabled."
                if enabled
                else "Mouse click sounds disabled.",
            )
        log.info("Mouse sounds %s", "ON" if enabled else "OFF")

    def toggle_per_app_mute(self) -> None:
        with self._apply_lock:
            with self._lock:
                self.config.per_app_mute_enabled = (
                    not self.config.per_app_mute_enabled
                )
                enabled = self.config.per_app_mute_enabled
                saved = self._save_config_locked()
            self._sync_process_watch()
        self._rebuild_tray_menu()
        self._refresh_tray()
        if not saved:
            self._notify(
                "error",
                "Per-app auto-mute changed for this session but could not be "
                "saved to config.json.",
            )
        elif enabled and not self.config.per_app_mute:
            self._notify(
                "info",
                "Add process names (for example spotify, discord) in "
                "Settings to finish enabling auto-mute.",
            )
        else:
            self._notify(
                "info",
                "Per-app auto-mute enabled." if enabled else "Per-app auto-mute disabled.",
            )
        log.info("Per-app auto-mute %s", "ON" if enabled else "OFF")

    def open_releases_page(self) -> None:
        """Open the GitHub Releases page; MechKeys never checks in the background."""
        try:
            webbrowser.open(RELEASES_URL)
        except Exception as exc:
            show_message(
                f"Could not open the releases page:\n{RELEASES_URL}\n\n{exc}",
                title=f"{APP_NAME} - updates",
                error=True,
            )

    def open_settings(self, wait: bool = False) -> None:
        with self._window_lock:
            if self._settings_open:
                return
            self._settings_open = True

        def run() -> None:
            try:
                from .settings_ui import run_settings

                run_settings(self)
            except Exception as exc:
                log.exception("Could not open settings")
                show_message(
                    f"Could not open the settings window.\n\n{exc}",
                    title=f"{APP_NAME} - settings",
                    error=True,
                )
            finally:
                self._settings_open = False

        if wait:
            # CLI --settings must stay alive until the window is closed.
            run()
            return
        # Never run Tk on the tray's Win32 message-loop thread: it blocks
        # tray updates and makes the window sluggish.
        threading.Thread(
            target=run, name="MechKeysSettingsWindow", daemon=True
        ).start()

    def open_pack_manager(self, wait: bool = False) -> None:
        with self._window_lock:
            if self._pack_manager_open:
                return
            self._pack_manager_open = True

        def run() -> None:
            try:
                from .pack_manager import run_pack_manager

                run_pack_manager(self)
            except Exception as exc:
                log.exception("Could not open the pack manager")
                show_message(
                    f"Could not open the sound pack manager.\n\n{exc}",
                    title=f"{APP_NAME} - sound packs",
                    error=True,
                )
            finally:
                self._pack_manager_open = False

        if wait:
            run()
            return
        threading.Thread(
            target=run, name="MechKeysPackManager", daemon=True
        ).start()

    def apply_settings(
        self,
        *,
        enabled: bool,
        key_up: bool,
        volume: float,
        random_pitch: float,
        min_interval_ms: int,
        hotkey: str,
        sound_pack: str,
        output_device: str,
        startup: bool,
        action_hotkeys: dict[str, str] | None = None,
        quiet_hours_enabled: bool | None = None,
        quiet_hours_start: str | None = None,
        quiet_hours_end: str | None = None,
        category_enabled: dict[str, bool] | None = None,
        category_gain: dict[str, float] | None = None,
        key_up_volume: float | None = None,
        loudness_match: bool | None = None,
        stereo_variation: float | None = None,
        hold_repeat: bool | None = None,
        hold_repeat_ms: int | None = None,
        mouse_sounds: bool | None = None,
        per_app_mute_enabled: bool | None = None,
        per_app_mute: list[str] | None = None,
        windows_raw_input: bool | None = None,
        mic_mute_enabled: bool | None = None,
        trace_enabled: bool | None = None,
        volume_steps: list[int] | None = None,
        volume_step: float | None = None,
        audio_exclusive: bool | None = None,
        audio_buffer: int | None = None,
        audio_sample_rate: int | None = None,
        input_allow: list[str] | None = None,
        input_exclude: list[str] | None = None,
    ) -> str | None:
        """Validate and apply the settings window values. Returns an error text."""
        if self.config.load_error:
            return (
                "MechKeys cannot save settings because config.json is invalid.\n\n"
                f"{self.config.load_error}\n\n"
                "Fix the file (or delete it and restart MechKeys), then try again."
            )
        hotkey = hotkey.strip()
        if hotkey and parse_hotkey(hotkey) is None:
            return (
                "Invalid hotkey. Use at least one of ctrl/alt/win plus a "
                "supported key (a-z, 0-9, F1-F24 or a named key), for example "
                "ctrl+alt+f9."
            )

        wanted = dict(self.config.action_hotkeys)
        if action_hotkeys is not None:
            wanted = dict(action_hotkeys)
        parsed_actions: dict[str, tuple] = {}
        if hotkey:
            parsed_toggle = parse_hotkey(hotkey)
            if parsed_toggle is not None:
                parsed_actions["toggle"] = parsed_toggle
        for action, value in wanted.items():
            if action not in HOTKEY_ACTIONS or action == "toggle":
                continue
            text = (value or "").strip()
            if not text:
                continue
            parsed = parse_hotkey(text)
            if parsed is None:
                return (
                    f"Invalid hotkey for {HOTKEY_ACTION_LABELS.get(action, action)}: "
                    f"{text!r}. Use at least one of ctrl/alt/win."
                )
            if parsed in parsed_actions.values():
                return (
                    f"Hotkey {text!r} is assigned to more than one action."
                )
            parsed_actions[action] = parsed
        wanted = {
            action: (value or "").strip()
            for action, value in wanted.items()
            if action in HOTKEY_ACTIONS
            and action != "toggle"
            and (value or "").strip()
        }

        quiet_start = (
            quiet_hours_start
            if quiet_hours_start is not None
            else self.config.quiet_hours_start
        )
        quiet_end = (
            quiet_hours_end
            if quiet_hours_end is not None
            else self.config.quiet_hours_end
        )
        if parse_hhmm(quiet_start) is None or parse_hhmm(quiet_end) is None:
            return "Quiet hours must use 24-hour HH:MM times, for example 22:00."

        pack = self.library.find(sound_pack)
        custom_pack = None
        if pack is None:
            active = self.active_pack
            if (
                active is not None
                and active.id == sound_pack
                and self.config.sounds_dir
            ):
                custom_pack = active
                pack = active
            else:
                return f"Sound pack not found: {sound_pack}"
        output_device = output_device.strip()
        volume = min(1.0, max(0.0, float(volume)))
        random_pitch = min(0.15, max(0.0, float(random_pitch)))
        min_interval_ms = max(0, min(1000, int(min_interval_ms)))
        key_up_volume = min(
            1.0,
            max(
                0.0,
                float(
                    self.config.key_up_volume
                    if key_up_volume is None
                    else key_up_volume
                ),
            ),
        )
        loudness_match = (
            self.config.loudness_match
            if loudness_match is None
            else bool(loudness_match)
        )
        stereo_variation = min(
            1.0,
            max(
                0.0,
                float(
                    self.config.stereo_variation
                    if stereo_variation is None
                    else stereo_variation
                ),
            ),
        )
        hold_repeat = (
            self.config.hold_repeat if hold_repeat is None else bool(hold_repeat)
        )
        hold_repeat_ms = max(
            20,
            min(
                1000,
                int(
                    self.config.hold_repeat_ms
                    if hold_repeat_ms is None
                    else hold_repeat_ms
                ),
            ),
        )
        mouse_sounds = (
            self.config.mouse_sounds
            if mouse_sounds is None
            else bool(mouse_sounds)
        )
        per_app_mute_enabled = (
            self.config.per_app_mute_enabled
            if per_app_mute_enabled is None
            else bool(per_app_mute_enabled)
        )
        process_entries = [
            str(item).strip()[:200]
            for item in (
                self.config.per_app_mute if per_app_mute is None else per_app_mute
            )
            if str(item).strip()
        ]
        windows_raw_input = (
            self.config.windows_raw_input
            if windows_raw_input is None
            else bool(windows_raw_input)
        )
        mic_mute_enabled = (
            self.config.mic_mute_enabled
            if mic_mute_enabled is None
            else bool(mic_mute_enabled)
        )
        trace_enabled = (
            self.config.trace_enabled
            if trace_enabled is None
            else bool(trace_enabled)
        )
        category_enabled_map = {
            key: bool(value)
            for key, value in (
                self.config.category_enabled
                if category_enabled is None
                else category_enabled
            ).items()
            if key in GROUP_ORDER
        }
        category_gain_map: dict[str, float] = {}
        for group, gain_value in (
            self.config.category_gain if category_gain is None else category_gain
        ).items():
            if group not in GROUP_ORDER:
                continue
            try:
                category_gain_map[group] = min(2.0, max(0.0, float(gain_value)))
            except (TypeError, ValueError):
                continue

        wanted_steps = self.config.volume_steps if volume_steps is None else volume_steps
        wanted_steps = sorted(
            {
                int(step)
                for step in wanted_steps
                if isinstance(step, (int, float))
                and not isinstance(step, bool)
                and 0 <= int(step) <= 100
            }
        ) or list(VOLUME_STEPS)
        wanted_step = min(
            0.25,
            max(
                0.01,
                float(
                    self.config.volume_step
                    if volume_step is None
                    else volume_step
                ),
            ),
        )
        exclusive = (
            self.config.audio_exclusive
            if audio_exclusive is None
            else bool(audio_exclusive)
        )
        buffer_size = (
            self.config.audio_buffer if audio_buffer is None else int(audio_buffer)
        )
        buffer_size = 0 if buffer_size <= 0 else min(4096, buffer_size)
        sample_rate = (
            self.config.audio_sample_rate
            if audio_sample_rate is None
            else int(audio_sample_rate)
        )
        sample_rate = 0 if sample_rate <= 0 else min(384000, sample_rate)
        allow_list = (
            self.config.input_allow if input_allow is None else input_allow
        )
        exclude_list = (
            self.config.input_exclude
            if input_exclude is None
            else input_exclude
        )
        previous_audio = (
            self.config.audio_exclusive,
            self.config.audio_buffer,
            self.config.audio_sample_rate,
        )
        audio_options_changed = (exclusive, buffer_size, sample_rate) != previous_audio

        with self._apply_lock:
            with self._lock:
                pack_changed = (
                    self.active_pack is None
                    or self.active_pack.id != pack.id
                    or self.active_pack.folder != pack.folder
                )
                output_changed = output_device != self.output_hint
                previous_output = self.output_hint

            self.audio.set_loudness_match(loudness_match)
            if pack_changed:
                try:
                    self.audio.set_pack(pack)
                except Exception as exc:
                    log.exception("Could not load sound pack %s", pack.id)
                    return f"Could not load sound pack:\n{pack.name}\n\n{exc}"

            with self._lock:
                self.config.enabled = bool(enabled)
                self.config.key_up = bool(key_up)
                self.config.volume = volume
                self.config.random_pitch = random_pitch
                self.config.min_interval_ms = min_interval_ms
                self.config.hotkey = hotkey
                self.config.sound_pack = pack.id
                self.config.sounds_dir = (
                    self.config.sounds_dir if custom_pack is not None else ""
                )
                self.config.output_device = output_device
                self.output_hint = output_device
                self.config.action_hotkeys = wanted
                self.config.quiet_hours_enabled = (
                    self.config.quiet_hours_enabled
                    if quiet_hours_enabled is None
                    else bool(quiet_hours_enabled)
                )
                self.config.quiet_hours_start = quiet_start
                self.config.quiet_hours_end = quiet_end
                self.config.category_enabled = category_enabled_map
                self.config.category_gain = category_gain_map
                self.config.key_up_volume = key_up_volume
                self.config.loudness_match = loudness_match
                self.config.stereo_variation = stereo_variation
                self.config.hold_repeat = hold_repeat
                self.config.hold_repeat_ms = hold_repeat_ms
                self.config.mouse_sounds = mouse_sounds
                self.config.per_app_mute_enabled = per_app_mute_enabled
                self.config.per_app_mute = process_entries
                self.config.windows_raw_input = windows_raw_input
                self.config.mic_mute_enabled = mic_mute_enabled
                self.config.trace_enabled = trace_enabled
                self.config.volume_steps = wanted_steps
                self.config.volume_step = wanted_step
                self.config.audio_exclusive = exclusive
                self.config.audio_buffer = buffer_size
                self.config.audio_sample_rate = sample_rate
                self.config.input_allow = list(allow_list)
                self.config.input_exclude = list(exclude_list)
                self.config.active_profile = ""
                if not self._save_config_locked():
                    return (
                        "MechKeys could not save config.json.\n\n"
                        f"{self._last_save_error or 'Unknown write error'}\n\n"
                        f"Config: {self.config_file}\n"
                        f"Log: {log_file_path()}"
                    )
            self.active_pack = pack
            self.sounds_dir = pack.folder
            self.audio.set_random_pitch(random_pitch)
            self.audio.set_stereo_variation(stereo_variation)
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
            self._apply_router_settings()
            self._sync_process_watch()
            self._sync_mouse_sounds()
            self._sync_mic_watch()
            tracing.set_enabled(trace_enabled)

            if audio_options_changed:
                try:
                    self.audio.set_audio_options(
                        exclusive=exclusive,
                        blocksize=buffer_size,
                        sample_rate=sample_rate,
                    )
                except Exception as exc:
                    log.exception("Could not apply audio device options")
                    with self._lock:
                        (
                            self.config.audio_exclusive,
                            self.config.audio_buffer,
                            self.config.audio_sample_rate,
                        ) = previous_audio
                        self._save_config_locked()
                    return f"Could not apply audio options:\n{exc}"

            if output_changed:
                try:
                    self.audio.set_output_device(output_device)
                except Exception as exc:
                    log.exception("Could not switch audio device")
                    with self._lock:
                        self.output_hint = previous_output
                        self.config.output_device = previous_output
                        self._save_config_locked()
                    return f"Could not switch audio device:\n{exc}"

        try:
            if startup and not is_startup_enabled():
                icons = self._icons
                enable_startup(icons.shortcut_icon if icons else None)
            elif not startup and is_startup_enabled():
                disable_startup()
        except Exception as exc:
            log.exception("Could not change startup setting")
            return f"Could not change the startup setting:\n{exc}"

        self._rebuild_tray_menu()
        self._refresh_tray()
        log.info(
            "Settings applied: enabled=%s key_up=%s volume=%d%% pack=%s",
            enabled,
            key_up,
            round(volume * 100),
            pack.id,
        )
        return None

    def adjust_volume(self, direction: int) -> None:
        """Nudge the volume by the configured step (hotkeys and tray)."""
        step = min(0.25, max(0.01, float(self.config.volume_step)))
        self.set_volume(self.config.volume + (step if direction > 0 else -step))

    def set_volume(self, volume: float) -> bool:
        volume = min(1.0, max(0.0, float(volume)))
        with self._apply_lock:
            with self._lock:
                self.config.volume = volume
                self.config.active_profile = ""
                saved = self._save_config_locked()
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
        self._refresh_tray()
        log.info("Volume set to %d%%", round(volume * 100))
        return saved

    def _start_pack_worker(self) -> None:
        if self._pack_worker and self._pack_worker.is_alive():
            return
        self._pack_worker_stop.clear()
        self._pack_worker = threading.Thread(
            target=self._pack_worker_loop,
            name="MechKeysPackLoader",
            daemon=True,
        )
        self._pack_worker.start()

    def _pack_worker_loop(self) -> None:
        while not self._pack_worker_stop.is_set():
            with self._pack_cond:
                if not self._pack_queue:
                    self._pack_cond.wait(0.5)
                    continue
                pack, persist, preview = self._pack_queue.popleft()
            try:
                self._load_pack_now(pack, persist=persist, preview=preview)
            except Exception:
                # A worker exception must not kill pack switching until restart.
                log.exception("Pack worker failed for %s", pack.id)
            with self._pack_cond:
                if not self._pack_queue:
                    self._pack_loading_id = ""
                    self._busy_label = ""
            self._refresh_tray()

    def _request_pack_switch(
        self,
        pack: PackInfo,
        *,
        persist: bool,
        preview: bool,
    ) -> None:
        if not (self._pack_worker and self._pack_worker.is_alive()):
            self._load_pack_now(pack, persist=persist, preview=preview)
            return
        with self._pack_cond:
            self._pack_queue.clear()
            self._pack_queue.append((pack, persist, preview))
            self._pack_loading_id = pack.id
            self._busy_label = f"loading {pack.name}"
            self._pack_cond.notify()
        self._refresh_tray()

    def _load_pack_now(
        self,
        pack: PackInfo,
        *,
        persist: bool,
        preview: bool,
    ) -> bool:
        try:
            with self._apply_lock:
                self.audio.set_pack(pack)
                if persist:
                    with self._lock:
                        self.config.sound_pack = pack.id
                        self.config.sounds_dir = ""
                        self.config.active_profile = ""
                        self._save_config_locked()
                self.active_pack = pack
                self.sounds_dir = pack.folder
                self._last_pack_load = (pack.id, True, time.monotonic())
                try:
                    self._active_fingerprint = pack_fingerprint(pack.folder)
                except Exception:
                    self._active_fingerprint = ""
        except Exception as exc:
            log.error("Could not load sound pack %s: %s", pack.id, exc)
            self._last_pack_load = (pack.id, False, time.monotonic())
            show_message(
                f"Could not load sound pack:\n{pack.name}\n\n{exc}",
                title=f"{APP_NAME} - sound packs",
                error=True,
            )
            return False
        if persist:
            self._record_recent_pack(pack.id)
            self._rebuild_tray_menu()
        self._preload_neighbors(pack)
        log.info("Sound pack set to %s (%s)", pack.name, pack.id)
        if preview:
            self.preview_pack(pack)
        return True

    def _preload_neighbors(self, pack: PackInfo) -> None:
        """Decode the next/previous pack in the background for instant switching."""
        packs = self.library.packs
        if len(packs) < 2:
            return
        try:
            index = next(i for i, item in enumerate(packs) if item.id == pack.id)
        except StopIteration:
            return
        neighbors = [
            packs[(index + 1) % len(packs)],
            packs[(index - 1) % len(packs)],
        ]

        def work() -> None:
            if not self._preload_lock.acquire(blocking=False):
                return
            try:
                for neighbor in neighbors:
                    if neighbor.id == pack.id:
                        continue
                    if self.audio.preload_pack(neighbor):
                        log.debug("Preloaded sound pack %s", neighbor.id)
            finally:
                self._preload_lock.release()

        threading.Thread(
            target=work, name="MechKeysPackPreload", daemon=True
        ).start()

    def set_sound_pack(self, pack_id: str) -> None:
        pack = self.library.find(pack_id)
        if pack is None:
            show_message(
                f"Sound pack not found: {pack_id}",
                title=f"{APP_NAME} - sound packs",
                error=True,
            )
            return
        self._request_pack_switch(pack, persist=True, preview=True)

    def preview_pack(self, pack_info: PackInfo | None = None) -> bool:
        pack = pack_info or self.active_pack
        if pack is None or not self._sounds_active():
            return False
        if not self._preview_lock.acquire(blocking=False):
            self._notify("info", "A preview is already running.")
            return False

        def run() -> None:
            self._preview_playing.set()
            try:
                with self._apply_lock:
                    active = self.active_pack
                    use_current = (
                        active is not None
                        and active.id == pack.id
                        and active.folder == pack.folder
                    )
                    if not use_current and active is None:
                        self._notify(
                            "warning",
                            "Could not preview: no active pack is loaded to restore.",
                        )
                        return
                    try:
                        if not use_current:
                            self.audio.set_pack(pack)
                        self._play_preview(self.audio, self.config.key_up)
                    finally:
                        if not use_current:
                            try:
                                self.audio.set_pack(active)
                            except Exception:
                                log.exception(
                                    "Could not restore sound pack %s after preview",
                                    active.id,
                                )
            except Exception as exc:
                log.debug("Pack preview failed", exc_info=True)
                self._notify("warning", f"Could not preview {pack.name}: {exc}")
            finally:
                self._preview_playing.clear()
                self._preview_lock.release()

        try:
            threading.Thread(
                target=run, name="MechKeysPackPreview", daemon=True
            ).start()
        except Exception:
            self._preview_playing.clear()
            self._preview_lock.release()
            raise
        return True

    def _play_preview(self, player, key_up: bool) -> None:
        for key in ("KeyA", "KeyS", "KeyD", "KeyF"):
            player.play("regular", key)
            time.sleep(0.10)
            if key_up:
                player.play_up("regular", key)
            time.sleep(0.10)
        for kind, key in (
            ("space", "Space"),
            ("enter", "Enter"),
            ("backspace", "Backspace"),
            ("shift", "ShiftLeft"),
        ):
            player.play(kind, key)
            time.sleep(0.22)
            if key_up:
                player.play_up(kind, key)
            time.sleep(0.12)

    def preview_pack_source(self, path: Path) -> bool:
        """Audition a ZIP/folder before installing it.

        The source is imported into a temporary folder, which is removed after
        the short preview finishes. Installation is unaffected.
        """
        import atexit
        import shutil
        import tempfile

        if self.audio.describe().get("exclusive_active"):
            self._notify(
                "warning",
                "Preview is unavailable while WASAPI exclusive mode holds the "
                "output device. Switch to shared mode to audition this pack.",
            )
            return False
        try:
            work = Path(tempfile.mkdtemp(prefix="mechkeys-preview-"))
        except OSError as exc:
            log.warning("Could not create preview folder: %s", exc)
            return False
        # The delayed cleanup thread is a daemon and may not finish on exit.
        atexit.register(shutil.rmtree, work, True)
        try:
            with self._source_lock:
                imported = import_pack_source(Path(path), work)
            info = self.library._read_pack(imported.folder, bundled=False)
            if info is None:
                shutil.rmtree(work, ignore_errors=True)
                return False
            previewed = self.preview_pack(info)
        except Exception:
            log.exception("Could not preview pack source %s", path)
            shutil.rmtree(work, ignore_errors=True)
            return False

        def cleanup() -> None:
            time.sleep(30.0)
            shutil.rmtree(work, ignore_errors=True)

        threading.Thread(
            target=cleanup, name="MechKeysPreviewCleanup", daemon=True
        ).start()
        return previewed

    def _pack_details(self) -> None:
        pack = self.active_pack
        if pack is None:
            show_message(
                "No sound pack is currently selected.",
                title=f"{APP_NAME} - sound packs",
            )
            return
        if self._settings_open:
            return

        def run() -> None:
            try:
                from .settings_ui import show_pack_details

                show_pack_details(self, pack)
            except Exception:
                log.exception("Could not open the pack details window")
                lines = [
                    f"Name: {pack.name}",
                    f"Creator: {pack.author or '(unknown)'}",
                    f"License: {pack.license or '(unknown)'}",
                    f"License document: {pack.license_url or '(not provided)'}",
                    f"Source: {pack.source or '(not provided)'}",
                    f"Attribution: {pack.attribution}",
                    f"Status: {'Verified' if pack.verified else 'UNOFFICIAL / UNVERIFIED'}",
                    f"Note: {pack.verification_note}",
                ]
                show_message("\n".join(lines), title=f"{APP_NAME} - {pack.name}")

        threading.Thread(
            target=run, name="MechKeysPackDetails", daemon=True
        ).start()

    def _open_packs(self) -> None:
        try:
            self.library.user_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.exception("Could not create packs folder")
        open_path(self.library.user_dir)

    def _import_pack(self, folder: bool = False) -> None:
        """Run the whole import interaction off the tray thread."""
        if not self._import_lock.acquire(blocking=False):
            self._notify(
                "warning", "An import is already in progress."
            )
            return

        def run() -> None:
            try:
                self._import_pack_flow(folder)
            except Exception:
                log.exception("Pack import failed")
            finally:
                self._import_lock.release()

        try:
            threading.Thread(
                target=run, name="MechKeysPackImportFlow", daemon=True
            ).start()
        except Exception:
            self._import_lock.release()
            raise

    def _import_pack_flow(self, folder: bool) -> None:
        path = _choose_pack_folder() if folder else _choose_zip_file()
        if path is None:
            return
        try:
            preview = inspect_pack_source(path)
        except Exception as exc:
            log.exception("Could not inspect pack %s", path)
            show_message(
                f"Could not read sound pack:\n{path}\n\n{exc}",
                title=f"{APP_NAME} - import pack",
                error=True,
            )
            return

        summary = [
            f"Pack: {preview.name}",
            f"Author: {preview.author}",
            f"License: {preview.license}",
            f"Source: {preview.source}",
            f"Format: {preview_format_label(preview.kind)}",
            f"Files: {preview.file_count}",
            f"Size: {_format_size(preview.total_bytes)}",
            f"ID: {preview.pack_id}",
        ]
        if preview.warnings:
            summary.append("")
            summary.extend(f"Warning: {warning}" for warning in preview.warnings)
        if ask_yes_no(
            "\n".join(summary) + "\n\nPreview this pack before installing?",
            title=f"{APP_NAME} - import pack",
        ):
            threading.Thread(
                target=self.preview_pack_source,
                args=(path,),
                name="MechKeysImportPreview",
                daemon=True,
            ).start()
        if not ask_yes_no(
            "Install this pack?",
            title=f"{APP_NAME} - import pack",
        ):
            return

        dest = self.library.user_dir / preview.pack_id
        replace = False
        if dest.exists():
            if not ask_yes_no(
                f"A pack with id {preview.pack_id!r} already exists.\n\n"
                "Replace it?",
                title=f"{APP_NAME} - import pack",
            ):
                return
            replace = True

        self._busy_label = "importing pack"
        self._refresh_tray()
        try:
            result = self._import_pack_source_locked(path, replace=replace)
        except Exception as exc:
            log.exception("Could not import pack %s", path)
            show_message(
                f"Could not install sound pack:\n{path}\n\n{exc}",
                title=f"{APP_NAME} - import pack",
                error=True,
            )
            return
        finally:
            self._busy_label = ""
            self._refresh_tray()

        self.library.scan()
        self._rebuild_tray_menu()
        self._refresh_tray()
        self._notify(
            "info",
            f"Imported sound pack {result.name}",
        )
        log.info("Imported sound pack %s from %s", result.pack_id, path.name)

        if ask_yes_no(
            f"Installed {result.name}.\n\nUse this pack now?",
            title=f"{APP_NAME} - import pack",
        ):
            self.set_sound_pack(result.pack_id)
        else:
            show_message(
                f"Installed {result.name}.\n\n"
                "Choose it from Sound pack when you want to use it.",
                title=f"{APP_NAME} - import pack",
            )

    def _import_pack_source_locked(
        self, path: Path, *, replace: bool = False
    ):
        """Import a source while holding the cross-UI source lock.

        Both the tray import flow and the Pack Manager use this entry point;
        preview conversion uses the same lock. That prevents two conversions
        of the same archive from running concurrently.
        """
        with self._source_lock:
            return import_pack_source(
                path, self.library.user_dir, replace=replace
            )

    def import_pack_path(self, path: Path, *, replace: bool = False):
        """Synchronously import a pack (ZIP or folder) and refresh the library."""
        result = self._import_pack_source_locked(path, replace=replace)
        self.library.scan()
        self._rebuild_tray_menu()
        self._refresh_tray()
        log.info("Imported sound pack %s from %s", result.pack_id, path.name)
        return result

    def reload_library(self):
        """Rescan packs and keep the active pack loaded when possible."""
        with self._apply_lock:
            self.library.scan()
            pack = self.library.resolve(self.config)
            if pack is not None:
                try:
                    self.audio.set_pack(pack)
                    self.active_pack = pack
                    self.sounds_dir = pack.folder
                    self._last_pack_load = (pack.id, True, time.monotonic())
                    try:
                        self._active_fingerprint = pack_fingerprint(pack.folder)
                    except Exception:
                        self._active_fingerprint = ""
                except Exception:
                    self._last_pack_load = (pack.id, False, time.monotonic())
                    log.exception("Could not reload active pack after rescan")
        self._rebuild_tray_menu()
        self._refresh_tray()
        return pack

    def _rebuild_tray_menu(self) -> None:
        if self._icon is None:
            return
        try:
            self._icon.menu = self._build_menu()
            self._icon.update_menu()
        except Exception:
            log.debug("Could not rebuild tray menu", exc_info=True)

    def _browse_packs(self) -> None:
        webbrowser.open("https://mechvibes.com/sound-packs?type=keyboard")

    def _reload_packs(self) -> None:
        def work() -> None:
            self._busy_label = "reloading packs"
            self._refresh_tray()
            try:
                with self._apply_lock:
                    self.audio.clear_cache()
                    self.library.scan(force=True)
                    pack = self.library.resolve(self.config)
                    if pack is not None:
                        self._request_pack_switch(
                            pack, persist=False, preview=False
                        )
            except Exception:
                log.exception("Could not reload packs")
            finally:
                self._busy_label = ""
                self._rebuild_tray_menu()
                self._refresh_tray()
            log.info("Reloaded %d sound packs", len(self.library.packs))

        threading.Thread(
            target=work, name="MechKeysPackReload", daemon=True
        ).start()

    def _backup_external_config_locked(self) -> None:
        """Preserve a config file changed by someone else before we overwrite it.

        Tray actions write the whole in-memory config. If a hand edit landed
        since our last read/write, that edit would otherwise vanish without a
        trace. A timestamped copy is kept next to the config.
        """
        current = mtime_ns(self.config_file)
        if current is None or current == self._config_mtime:
            return
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = self.config_file.with_name(
                f"{self.config_file.name}.external-{stamp}.json"
            )
            counter = 1
            while backup.exists():
                backup = self.config_file.with_name(
                    f"{self.config_file.name}.external-{stamp}-{counter}.json"
                )
                counter += 1
            shutil.copy2(self.config_file, backup)
            try:
                existing = sorted(
                    self.config_file.parent.glob(
                        f"{self.config_file.name}.external-*.json"
                    ),
                    key=lambda path: path.stat().st_mtime_ns,
                )
                for old in existing[:-5]:
                    old.unlink(missing_ok=True)
            except OSError:
                pass
        except OSError:
            log.debug("Could not back up an external config edit", exc_info=True)
            return
        log.warning(
            "config.json changed outside MechKeys; kept a copy at %s", backup
        )
        self._notify(
            "warning",
            "config.json changed outside MechKeys. The external version was "
            f"kept at {backup.name} before applying this change.",
        )

    def _merge_external_config_locked(self) -> bool:
        """Merge a config edit that landed while this process was running.

        The app writes the whole config object on every tray/CLI action. A
        three-way merge keeps fields the app did not touch (for example a hand
        edit to ``volume``) while still saving the fields the user just changed
        in the app. The raw external file is copied first, so an unusual merge
        is always recoverable. Returns True when an external edit was merged.
        """
        current_mtime = mtime_ns(self.config_file)
        if current_mtime is None or current_mtime == self._config_mtime:
            return False
        baseline = self._config_baseline
        if not baseline:
            self._backup_external_config_locked()
            return False
        try:
            external = read_config(self.config_file)
        except Exception as exc:
            self._backup_external_config_locked()
            self._notify(
                "warning",
                "config.json changed outside MechKeys but could not be read "
                f"({exc}). The external version was kept before this save.",
            )
            return False
        self._backup_external_config_locked()
        try:
            merged_dict = merge_config_dicts(
                baseline,
                self.config.to_dict(),
                external.to_dict(),
            )
            merged = config_from_dict(merged_dict)
        except Exception:
            log.exception("Could not merge an external config edit")
            self._notify(
                "warning",
                "config.json changed outside MechKeys, but the edit could not "
                "be merged; the external version was kept before this save.",
            )
            return False
        self.config = merged
        log.info("Merged an external config.json edit into the running session")
        self._notify(
            "info",
            "Merged an external config.json edit into this session.",
        )
        return True

    def _notify_save_failure(self, error: str) -> None:
        if self._config_save_notified:
            return
        self._config_save_notified = True
        self._notify(
            "error",
            "Could not save settings to "
            f"{self.config_file}.\n\n{error}\n\n"
            f"See the log for details: {_log_location_text()}",
        )

    def _save_config_locked(self, *, merge_external: bool = True) -> bool:
        """Write config.json and report failure to the caller.

        Returns ``True`` only when the file was replaced. Mutators use the
        result to avoid reporting success for a session-only change.
        """
        try:
            merged = False
            # Keep the external-file check, merge and write in one critical
            # section shared with CLI writers. Without this, a CLI save could
            # land between the merge read and our write and be lost.
            with config_lock(self.config_file):
                if merge_external:
                    merged = self._merge_external_config_locked()
                save_config(self.config, self.config_file)
            self._config_mtime = mtime_ns(self.config_file)
            self._config_baseline = self.config.to_dict()
            self._config_write_warned = False
            self._last_save_error = ""
            self._config_save_notified = False
        except ConfigError as exc:
            self._last_save_error = str(exc)
            if not self._config_write_warned:
                log.warning("Config not saved: %s", exc)
                self._config_write_warned = True
            self._notify_save_failure(str(exc))
            return False
        except Exception as exc:
            self._last_save_error = str(exc)
            log.exception("Could not save config")
            self._notify_save_failure(str(exc))
            return False
        if merged:
            # The merged config may contain a different volume, device or pack
            # than the caller captured before saving. Re-apply it fully on the
            # normal reload path instead of leaving config and audio diverged.
            self.reload_config()
        return True

    def _apply_router_settings(self) -> None:
        hotkey = parse_hotkey(self.config.hotkey)
        if self.config.hotkey and hotkey is None:
            log.warning(
                "Invalid hotkey %r (use e.g. ctrl+alt+f9); hotkey disabled",
                self.config.hotkey,
            )
        bindings: list[HotkeyBinding] = []
        seen: set[tuple] = set()
        if hotkey is not None:
            seen.add(hotkey)
        for action, text in self.config.action_hotkeys.items():
            if action not in HOTKEY_ACTIONS or action == "toggle":
                continue
            parsed = parse_hotkey(text)
            if parsed is None:
                log.warning("Invalid hotkey for %s: %r", action, text)
                continue
            if parsed in seen:
                log.warning("Hotkey %r is assigned more than once", text)
                continue
            seen.add(parsed)
            bindings.append(HotkeyBinding(action=action, hotkey=parsed))
        self.router.update_settings(
            HookSettings(
                hotkey=hotkey,
                bindings=tuple(bindings),
                min_interval_ms=float(self.config.min_interval_ms),
                hold_repeat=bool(self.config.hold_repeat),
                hold_repeat_ms=float(self.config.hold_repeat_ms),
                raw_input=bool(self.config.windows_raw_input),
                input_allow=tuple(
                    str(item) for item in self.config.input_allow if item
                ),
                input_exclude=tuple(
                    str(item) for item in self.config.input_exclude if item
                ),
            )
        )

    def _on_hotkey_action(self, action: str) -> None:
        # Pack/profile actions can decode audio or scan packs. Keep them off
        # the low-level keyboard hook thread.
        if action in {"next_pack", "previous_pack", "next_profile", "reload"}:
            try:
                threading.Thread(
                    target=self._run_hotkey_action,
                    args=(action,),
                    name="MechKeysHotkeyAction",
                    daemon=True,
                ).start()
            except Exception:
                log.exception("Could not dispatch hotkey action %r", action)
            return
        self._run_hotkey_action(action)

    def _run_hotkey_action(self, action: str) -> None:
        try:
            if action == "toggle":
                self.toggle()
            elif action == "volume_up":
                self.adjust_volume(1)
            elif action == "volume_down":
                self.adjust_volume(-1)
            elif action == "next_pack":
                self._cycle_pack(1)
            elif action == "previous_pack":
                self._cycle_pack(-1)
            elif action == "next_profile":
                self.next_profile()
            elif action == "reload":
                self.reload_config()
            elif action == "pause":
                self.pause_minutes(30)
            elif action == "resume":
                self.resume()
            else:
                log.warning("Unknown hotkey action %r", action)
        except Exception:
            log.exception("Hotkey action %r failed", action)

    def _cycle_pack(self, direction: int) -> bool:
        packs = self.library.packs
        if not packs:
            self._notify("info", "No sound packs are available.")
            return False
        current = self.active_pack
        try:
            index = next(
                i for i, pack in enumerate(packs)
                if current is not None and pack.id == current.id
            )
        except StopIteration:
            index = 0
        target = packs[(index + direction) % len(packs)]
        self.set_sound_pack(target.id)
        return True

    # ---------------------------------------------------------------- profiles
    def next_profile(self) -> bool:
        name = next_profile_name(self.config.profiles, self.config.active_profile)
        if not name:
            self._notify("info", "No profiles saved yet.")
            return False
        return self.apply_saved_profile(name)

    def apply_saved_profile(self, name: str) -> bool:
        return bool(self.apply_saved_profile_result(name).get("ok"))

    def apply_saved_profile_result(self, name: str) -> dict:
        """Apply a profile and return a structured result for UI/CLI callers."""
        name = clean_profile_name(name)
        profile = self.config.profiles.get(name)
        if profile is None:
            message = f"Profile not found: {name or '(empty)'}"
            self._notify("warning", message)
            return {"ok": False, "message": message}
        with self._apply_lock:
            with self._lock:
                profile_pack = profile.get("sound_pack")
                missing_pack = ""
                if profile_pack and self.library.find(str(profile_pack)) is None:
                    missing_pack = str(profile_pack)
                previous_pack = self.config.sound_pack
                previous_sounds_dir = self.config.sounds_dir
                if not apply_profile_values(self.config, profile):
                    return {"ok": False, "message": "Profile is empty or invalid"}
                if missing_pack:
                    # Keep the loaded/selected pack instead of saving a
                    # dangling reference that falls back to the default on the
                    # next launch.
                    self.config.sound_pack = previous_pack
                    self.config.sounds_dir = previous_sounds_dir
                self.config.active_profile = name
                saved = self._save_config_locked()
                volume = self.config.volume
                pack_id = self.config.sound_pack
                loudness = self.config.loudness_match
                pitch = self.config.random_pitch
                stereo = self.config.stereo_variation
            self.audio.set_loudness_match(loudness)
            self.audio.set_random_pitch(pitch)
            self.audio.set_stereo_variation(stereo)
            self.audio.set_enabled_volume(volume, self._sounds_active())
            self._last_effective = self._sounds_active()
            self._apply_router_settings()
            pack = self.library.find(pack_id)
            if pack is not None and (
                self.active_pack is None or pack.id != self.active_pack.id
            ):
                self._request_pack_switch(pack, persist=False, preview=False)
        if missing_pack:
            self._notify(
                "warning",
                f"Profile {name!r} references missing pack {missing_pack!r}; "
                "the current pack was kept.",
            )
        self._rebuild_tray_menu()
        self._refresh_tray()
        if not saved:
            message = (
                f"Profile {name!r} was applied for this session but could not "
                "be saved to config.json."
            )
            self._notify("error", message)
            return {"ok": False, "message": message}
        message = f"Profile applied: {name}"
        if missing_pack:
            message += f" (missing pack {missing_pack!r}; current pack kept)"
        self._notify("info", message)
        log.info("Profile applied: %s", name)
        return {
            "ok": True,
            "message": message,
            "missing_pack": missing_pack,
        }

    def save_current_profile(self, name: str) -> bool:
        return self.save_current_profile_result(name) is None

    def save_current_profile_result(self, name: str) -> str | None:
        """Save the current settings as ``name``. Returns an error text or None."""
        cleaned = clean_profile_name(name)
        with self._apply_lock:
            with self._lock:
                error = profile_capacity_error(self.config.profiles, cleaned)
                if error is not None:
                    self._notify("warning", error)
                    return error
                profiles = dict(self.config.profiles)
                profiles[cleaned] = capture_profile(self.config)
                self.config.profiles = sanitize_profiles(profiles)
                self.config.active_profile = cleaned
                saved = self._save_config_locked()
        self._rebuild_tray_menu()
        self._refresh_tray()
        if not saved:
            message = (
                f"Profile {cleaned!r} was applied for this session but could "
                "not be saved to config.json."
            )
            self._notify("error", message)
            return message
        self._notify("info", f"Profile saved: {cleaned}")
        log.info("Profile saved: %s", cleaned)
        return None

    def delete_profile(self, name: str) -> bool:
        cleaned = clean_profile_name(name)
        with self._apply_lock:
            with self._lock:
                profile = self.config.profiles.pop(cleaned, None)
                if profile is None:
                    return False
                if self.config.active_profile == cleaned:
                    self.config.active_profile = ""
                saved = self._save_config_locked()
        self._rebuild_tray_menu()
        self._refresh_tray()
        if not saved:
            self._notify(
                "error",
                f"Profile {cleaned!r} was removed for this session but could "
                "not be saved to config.json.",
            )
            return False
        self._notify("info", f"Profile deleted: {cleaned}")
        log.info("Profile deleted: %s", cleaned)
        return True

    def _prompt_profile_name(self, title: str, action) -> None:
        def run() -> None:
            import tkinter as tk
            from tkinter import simpledialog

            try:
                root = tk.Tk()
                root.withdraw()
                try:
                    root.attributes("-topmost", True)
                    name = simpledialog.askstring(
                        title,
                        "Profile name:",
                        parent=root,
                    )
                finally:
                    root.destroy()
            except Exception:
                log.exception("Could not show the profile dialog")
                self._notify("warning", "Could not open the profile dialog.")
                return
            if name:
                action(name)

        threading.Thread(
            target=run, name="MechKeysProfileDialog", daemon=True
        ).start()

    def save_profile_dialog(self) -> None:
        def save(name: str) -> None:
            error = self.save_current_profile_result(name)
            if error:
                self._notify("warning", error)

        self._prompt_profile_name("Save profile", save)

    def _delete_profile_dialog(self) -> None:
        names = list(self.config.profiles)
        if not names:
            self._notify("info", "No profiles saved yet.")
            return

        def run() -> None:
            import tkinter as tk
            from tkinter import messagebox, simpledialog

            try:
                root = tk.Tk()
                root.withdraw()
                try:
                    root.attributes("-topmost", True)
                    choice = simpledialog.askstring(
                        "Delete profile",
                        "Profile to delete:\n" + "\n".join(names),
                        parent=root,
                    )
                    if choice and messagebox.askyesno(
                        APP_NAME,
                        f"Delete profile {choice!r}?",
                        parent=root,
                    ):
                        self.delete_profile(choice)
                finally:
                    root.destroy()
            except Exception:
                log.exception("Could not show the profile dialog")
                self._notify("warning", "Could not open the profile dialog.")

        threading.Thread(
            target=run, name="MechKeysProfileDialog", daemon=True
        ).start()

    def _on_sound(self, kind: str, key: str | None = None) -> None:
        if (
            not self._sounds_active()
            or self._preview_playing.is_set()
            or not category_enabled(self.config, kind)
        ):
            return
        token = tracing.new_event_id()
        tracing.record("router", token)
        try:
            tracing.time(
                "queued",
                token,
                lambda: self.audio.play(
                    kind, key, gain=category_gain(self.config, kind)
                ),
            )
            # Never persist the physical key or typed character.  The category
            # is enough to diagnose routing.
            log.debug("Key sound: %s", kind)
        except Exception:
            log.exception("Audio playback failed")

    def _on_mouse_sound(self, kind: str) -> None:
        if (
            not self._sounds_active()
            or self._preview_playing.is_set()
            or not category_enabled(self.config, kind)
        ):
            return
        try:
            self.audio.play(kind, None, gain=category_gain(self.config, kind))
            log.debug("Mouse sound: %s", kind)
        except Exception:
            log.exception("Mouse playback failed")

    def _on_key_up(self, kind: str, key: str | None = None) -> None:
        if (
            not self._sounds_active()
            or self._preview_playing.is_set()
            or not self.config.key_up
            or not category_enabled(self.config, kind)
        ):
            return
        token = tracing.new_event_id()
        tracing.record("router", token)
        try:
            gain = category_gain(self.config, kind) * self.config.key_up_volume
            tracing.time(
                "queued",
                token,
                lambda: self.audio.play_up(kind, key, gain=gain),
            )
            log.debug("Key-up sound: %s", kind)
        except Exception:
            log.exception("Key-up playback failed")

    # ------------------------------------------------------ optional features
    def _sync_process_watch(self) -> None:
        """Start/update/stop the opt-in foreground process watcher."""
        enabled = bool(self.config.per_app_mute_enabled) and bool(
            self.config.per_app_mute
        )
        if not enabled:
            watcher = self._process_watcher
            self._process_watcher = None
            if watcher is not None:
                watcher.stop()
            self._set_process_muted(False, "")
            return
        watcher = self._process_watcher
        if watcher is not None and watcher.running:
            watcher.update_entries(self.config.per_app_mute)
            return
        watcher = ProcessWatcher(
            self.config.per_app_mute, self._on_process_change
        )
        self._process_watcher = watcher
        watcher.start()
        log.info(
            "Per-app auto-mute enabled for: %s",
            ", ".join(self.config.per_app_mute),
        )

    def _on_process_change(self, muted: bool, process: str) -> None:
        self._set_process_muted(muted, process)

    def _set_process_muted(self, muted: bool, process: str) -> None:
        with self._process_lock:
            previous = getattr(self, "_process_mute", False)
            previous_name = getattr(self, "_process_name", "")
            new_name = process if muted else ""
            self._process_mute = bool(muted)
            self._process_name = new_name
            if previous == self._process_mute and previous_name == new_name:
                return
        with self._lock:
            volume = self.config.volume
        self.audio.set_enabled_volume(volume, self._sounds_active())
        self._last_effective = self._sounds_active()
        self._refresh_tray()
        if self._process_mute and self._process_name and previous != self._process_mute:
            self._notify(
                "info",
                f"Auto-muted while {self._process_name} is in the foreground.",
            )
        elif previous and previous_name and not self._process_mute:
            self._notify("info", f"Auto-mute ended for {previous_name}.")
        log.info(
            "Per-app auto-mute %s%s",
            "ON" if self._process_mute else "OFF",
            f" ({self._process_name})" if self._process_name else "",
        )

    def _sync_mouse_sounds(self) -> None:
        """Start or stop the opt-in mouse listener."""
        enabled = bool(self.config.mouse_sounds)
        with self._mouse_lock:
            router = self._mouse_router
            if enabled and router is not None and router.running:
                return
            if not enabled:
                if router is not None:
                    try:
                        router.stop()
                    except Exception:
                        log.debug("Could not stop mouse listener", exc_info=True)
                self._mouse_router = None
                return
            try:
                router = create_mouse_router(self._on_mouse_sound)
                router.start()
                self._mouse_router = router
            except Exception as exc:
                log.exception("Could not start the mouse listener")
                self._mouse_router = None
                self._notify(
                    "warning",
                    f"Mouse sounds could not start: {exc}",
                )

    def _stop_mouse_sounds(self) -> None:
        with self._mouse_lock:
            router = self._mouse_router
            self._mouse_router = None
        if router is not None:
            try:
                router.stop()
            except Exception:
                log.debug("Could not stop mouse listener", exc_info=True)

    def _sync_mic_watch(self) -> None:
        """Start/stop the runtime microphone mute watcher."""
        enabled = bool(self.config.mic_mute_enabled)
        watcher = self._mic_watcher
        if not enabled:
            self._mic_watcher = None
            if watcher is not None:
                watcher.stop()
            self._set_mic_muted(False)
            return
        if watcher is not None and watcher.running:
            return
        watcher = MicWatcher(
            lambda: bool(self.config.mic_mute_enabled),
            self._set_mic_muted,
        )
        self._mic_watcher = watcher
        watcher.start(initial_muted=bool(getattr(self, "_mic_mute", False)))
        log.info("Microphone auto-mute enabled")

    def _set_mic_muted(self, muted: bool) -> None:
        previous = getattr(self, "_mic_mute", False)
        self._mic_mute = bool(muted)
        if previous == self._mic_mute:
            return
        with self._lock:
            volume = self.config.volume
        self.audio.set_enabled_volume(volume, self._sounds_active())
        self._last_effective = self._sounds_active()
        self._refresh_tray()
        self._notify(
            "info",
            "Microphone in use: sounds muted."
            if self._mic_mute
            else "Microphone released: sounds restored.",
        )
        log.info("Microphone mute %s", "ON" if self._mic_mute else "OFF")

    # -------------------------------------------------------------- lifecycle
    def _start_state_watcher(self) -> None:
        self._state_stop.clear()
        self._state_thread = threading.Thread(
            target=self._watch_state,
            name="MechKeysStateWatcher",
            daemon=True,
        )
        self._state_thread.start()

    def _watch_state(self) -> None:
        while not self._state_stop.wait(2.0):
            try:
                # Expire the pause first so the state change is applied in the
                # same tick instead of up to two seconds later. Re-check under
                # the lock so a pause set in the meantime is not cleared.
                if self.config.pause_until and not self._pause_is_active():
                    with self._apply_lock:
                        with self._lock:
                            if (
                                self.config.pause_until
                                and not self._pause_is_active()
                            ):
                                self.config.pause_until = ""
                                self._save_config_locked()
                    log.info("Pause timer expired")
                    self._refresh_tray()
                active = self._sounds_active()
                if active != self._last_effective:
                    self._last_effective = active
                    with self._lock:
                        volume = self.config.volume
                    self.audio.set_enabled_volume(volume, active)
                    self._refresh_tray()
                    log.info(
                        "Effective sound state changed: %s",
                        "ON" if active else "OFF",
                    )
            except Exception:
                log.exception("State watcher failed")

    def _start_config_watcher(self) -> None:
        self._watcher = threading.Thread(
            target=self._watch_config,
            name="MechKeysConfigWatcher",
            daemon=True,
        )
        self._watcher.start()

    def _watch_config(self) -> None:
        while not self._watcher_stop.wait(1.0):
            with self._apply_lock:
                # Re-check under the apply lock so an external read cannot race
                # a tray save between the mtime check and the reload.
                current = mtime_ns(self.config_file)
                if (
                    current is None
                    or current == self._config_mtime
                    or current == self._config_error_mtime
                ):
                    continue
                try:
                    new_config = read_config(self.config_file)
                except ConfigError as exc:
                    # Remember the broken version so a malformed file does not
                    # log the same warning (and retry the read) every second.
                    self._config_error_mtime = current
                    log.warning("Config not reloaded: %s", exc)
                    continue
                except Exception:
                    # The watcher must survive unexpected parser/filesystem
                    # failures; a repaired file is picked up on the next edit.
                    self._config_error_mtime = current
                    log.exception("Config not reloaded")
                    continue
                self._config_error_mtime = None
                self._config_mtime = current
                try:
                    self._apply_new_config(new_config)
                except Exception:
                    # A bad pack or a transient device error must not kill the
                    # watcher; the next edit or manual reload can retry.
                    log.exception("Could not apply reloaded configuration")

    def _apply_new_config(self, new_config: Config, reload_sounds: bool = False) -> None:
        with self._apply_lock:
            self._apply_new_config_impl(new_config, reload_sounds)

    def _apply_new_config_impl(
        self, new_config: Config, reload_sounds: bool = False
    ) -> None:
        with self._lock:
            previous_audio = (
                self.config.audio_exclusive,
                self.config.audio_buffer,
                self.config.audio_sample_rate,
            )
            previous_pack_id = self.config.sound_pack
            previous_sounds_dir = self.config.sounds_dir
            previous_active_profile = self.config.active_profile
            previous_output_device = self.config.output_device
            self.config = new_config
            self._config_baseline = new_config.to_dict()
            self._config_error_mtime = None
            if not new_config.load_error:
                self._config_write_warned = False
            if new_config.sound_pack and self.library.find(new_config.sound_pack) is None:
                # The user may have added a pack folder since the last scan.
                self.library.scan()
            requested_pack_name = new_config.sound_pack
            requested_missing = (
                bool(new_config.sound_pack)
                and not new_config.sounds_dir
                and self.library.find(new_config.sound_pack) is None
            )
            if requested_missing:
                # Never leave config.json naming a pack the runtime rejected.
                self.config.sound_pack = previous_pack_id
                self.config.sounds_dir = previous_sounds_dir
                self.config.active_profile = previous_active_profile
                self._save_config_locked()
            new_pack = self.library.resolve(self.config)
            new_output = new_config.output_device
            output_changed = new_output != self.output_hint
            previous_output = self.output_hint
            self.output_hint = new_output
            volume = new_config.volume
            pack_changed = (
                new_pack is not None
                and (
                    self.active_pack is None
                    or new_pack.id != self.active_pack.id
                    or new_pack.folder != self.active_pack.folder
                )
            )
            known_fingerprint = self._active_fingerprint

        if requested_missing:
            self._notify(
                "warning",
                f"Sound pack {requested_pack_name!r} was not found; "
                "the previous selection was restored.",
            )

        # A CLI import can replace the active pack without changing its id or
        # folder; compare the on-disk fingerprint so the decoded bank is not
        # silently stale (TRUTH-010).
        pack_fingerprint_changed = False
        if (
            new_pack is not None
            and not pack_changed
            and self.active_pack is not None
            and known_fingerprint
        ):
            try:
                pack_fingerprint_changed = (
                    pack_fingerprint(new_pack.folder) != known_fingerprint
                )
            except Exception:
                pack_fingerprint_changed = False

        self.audio.set_loudness_match(new_config.loudness_match)
        if reload_sounds:
            self.audio.clear_cache()
        if new_pack is not None and (
            reload_sounds or pack_changed or pack_fingerprint_changed
        ):
            try:
                self.audio.set_pack(new_pack)
                self.active_pack = new_pack
                self.sounds_dir = new_pack.folder
                try:
                    self._active_fingerprint = pack_fingerprint(new_pack.folder)
                except Exception:
                    self._active_fingerprint = ""
                log.info("Active sound pack: %s (%s)", new_pack.name, new_pack.id)
            except Exception as exc:
                log.exception("Could not load sound pack %s", new_pack.id)
                with self._lock:
                    # Roll the failed field back so the file and the runtime
                    # agree (TRUTH-004).
                    self.config.sound_pack = previous_pack_id
                    self.config.sounds_dir = previous_sounds_dir
                    self.config.active_profile = previous_active_profile
                    self._save_config_locked()
                self._notify(
                    "warning",
                    f"Could not load sound pack {new_pack.name}; "
                    f"the previous pack is still active: {exc}",
                )
        elif new_pack is None:
            log.warning("No usable sound pack after config reload; keeping current pack")
        if output_changed:
            try:
                self.audio.set_output_device(new_output)
            except Exception as exc:
                log.exception("Could not switch to output_device=%r", new_output)
                with self._lock:
                    self.output_hint = previous_output
                    self.config.output_device = previous_output_device
                    self._save_config_locked()
                self._notify(
                    "warning",
                    f"Could not switch audio output to {new_output or 'automatic'}: "
                    f"{exc}. The previous device is still active.",
                )
        new_audio = (
            new_config.audio_exclusive,
            new_config.audio_buffer,
            new_config.audio_sample_rate,
        )
        if new_audio != previous_audio:
            try:
                self.audio.set_audio_options(
                    exclusive=new_config.audio_exclusive,
                    blocksize=new_config.audio_buffer,
                    sample_rate=new_config.audio_sample_rate,
                )
            except Exception as exc:
                log.exception("Could not apply audio options from config")
                with self._lock:
                    (
                        self.config.audio_exclusive,
                        self.config.audio_buffer,
                        self.config.audio_sample_rate,
                    ) = previous_audio
                    self._save_config_locked()
                self._notify(
                    "warning",
                    f"Could not apply audio options; the previous values are "
                    f"still active: {exc}",
                )
        self.audio.set_random_pitch(new_config.random_pitch)
        self.audio.set_stereo_variation(new_config.stereo_variation)
        self.audio.set_enabled_volume(volume, self._sounds_active())
        self._last_effective = self._sounds_active()
        self._apply_router_settings()
        self._sync_process_watch()
        self._sync_mouse_sounds()
        self._sync_mic_watch()
        tracing.set_enabled(new_config.trace_enabled)
        self._rebuild_tray_menu()
        self._refresh_tray()
        log.info("Configuration reloaded from %s", self.config_file)

    def reload_config(self) -> None:
        """Reload config and sounds without blocking the tray or hook thread."""
        if not self._reload_lock.acquire(blocking=False):
            log.debug("A config reload is already running")
            return

        def work() -> None:
            self._busy_label = "reloading config"
            self._refresh_tray()
            try:
                try:
                    self._reload_config_now()
                except Exception:
                    log.exception("Could not reload configuration")
            finally:
                self._busy_label = ""
                self._reload_lock.release()
                self._refresh_tray()

        try:
            threading.Thread(
                target=work, name="MechKeysConfigReload", daemon=True
            ).start()
        except Exception:
            self._reload_lock.release()
            raise

    def _reload_config_now(self) -> None:
        with self._apply_lock:
            try:
                new_config = read_config(self.config_file)
            except ConfigError as exc:
                log.warning("Reload failed: %s", exc)
                return
            except Exception:
                log.exception("Reload failed")
                return
            self._config_mtime = mtime_ns(self.config_file)
            self._apply_new_config(new_config, reload_sounds=True)

    def status_dict(self) -> dict:
        info = self.audio.describe()
        active_pack = getattr(self, "active_pack", None)
        input_status = self._input_status()
        output_active = bool(info.get("stream_active"))
        with self._lock:
            profiles = {
                name: dict(profile)
                for name, profile in self.config.profiles.items()
            }
        return {
            "version": __version__,
            "enabled": self.config.enabled,
            "sounds_active": self._sounds_active() and output_active,
            "sounds_enabled": self._sounds_active(),
            "output_active": output_active,
            "state": self._state_label(),
            "input": input_status,
            "input_backend": input_status.get("backend"),
            "input_running": input_status.get("running"),
            "input_fallback": input_status.get("fallback"),
            "config_error": self._last_save_error,
            "config_load_error": self.config.load_error or "",
            "paused": self._pause_is_active(),
            "pause_until": self.config.pause_until,
            "quiet_hours": {
                "enabled": self.config.quiet_hours_enabled,
                "active": self._quiet_hours_active(),
                "start": self.config.quiet_hours_start,
                "end": self.config.quiet_hours_end,
            },
            "volume": self.config.volume,
            "volume_steps": list(self.config.volume_steps),
            "volume_step": self.config.volume_step,
            "random_pitch": self.config.random_pitch,
            "key_up": self.config.key_up,
            "key_up_volume": self.config.key_up_volume,
            "loudness_match": self.config.loudness_match,
            "stereo_variation": self.config.stereo_variation,
            "hold_repeat": self.config.hold_repeat,
            "hold_repeat_ms": self.config.hold_repeat_ms,
            "mouse_sounds": self.config.mouse_sounds,
            "per_app_mute_enabled": self.config.per_app_mute_enabled,
            "per_app_mute": list(self.config.per_app_mute),
            "process_mute": bool(getattr(self, "_process_mute", False)),
            "process_name": getattr(self, "_process_name", ""),
            "mic_mute": bool(getattr(self, "_mic_mute", False)),
            "mic_mute_enabled": self.config.mic_mute_enabled,
            "windows_raw_input": self.config.windows_raw_input,
            "trace_enabled": tracing.enabled(),
            "trace_path": str(tracing.trace_path() or ""),
            "profile": self.config.active_profile,
            "profiles": profiles,
            "pack": active_pack.id if active_pack else "",
            "pack_name": active_pack.name if active_pack else "",
            "pack_verified": active_pack.verified if active_pack else False,
            "device": info.get("device"),
            "sample_rate": info.get("sample_rate"),
            "latency_ms": info.get("latency_ms"),
            "exclusive": info.get("exclusive"),
            "exclusive_active": info.get("exclusive_active"),
            "blocksize": info.get("blocksize"),
            "requested_sample_rate": info.get("requested_sample_rate"),
            "bank_load_ms": info.get("bank_load_ms"),
            "cache": info.get("cache"),
            "device_changes": info.get("device_changes"),
            "callback_underflows": info.get("callback_underflows"),
            "last_stream_error": info.get("last_stream_error"),
            "favorite_packs": list(self.config.favorite_packs),
            "recent_packs": list(self.config.recent_packs),
            "hotkeys": {"toggle": self.config.hotkey, **self.config.action_hotkeys},
        }

    def _handle_control(self, action: str, payload: dict) -> dict:
        if action == "status":
            return {"message": "Status", "data": self.status_dict()}
        if action == "toggle":
            target = payload.get("enabled")
            if target is not None and not isinstance(target, bool):
                return {"ok": False, "message": "enabled must be true or false"}
            saved = self.toggle(target)
            return {
                "ok": saved,
                "message": (
                    "Toggled"
                    if saved
                    else "Sounds changed for this session, but config.json could not be saved"
                ),
                "data": self.status_dict(),
            }
        if action == "set_enabled":
            if not self.set_enabled(bool(payload.get("enabled", True))):
                return {
                    "ok": False,
                    "message": "Could not save config.json",
                    "data": self.status_dict(),
                }
            return {"message": "Updated", "data": self.status_dict()}
        if action == "set_volume":
            try:
                value = float(payload.get("volume", self.config.volume))
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "message": "Invalid volume"}
            if not math.isfinite(value):
                return {"ok": False, "message": "Volume must be a finite number"}
            if not self.set_volume(value):
                return {
                    "ok": False,
                    "message": "Could not save config.json",
                    "data": self.status_dict(),
                }
            return {"message": "Volume updated", "data": self.status_dict()}
        if action == "pause":
            try:
                minutes = float(payload.get("minutes", 30))
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "message": "Invalid pause duration"}
            if not math.isfinite(minutes):
                return {"ok": False, "message": "Pause duration must be finite"}
            if not self.pause_minutes(minutes):
                return {
                    "ok": False,
                    "message": "Could not save config.json",
                    "data": self.status_dict(),
                }
            return {"message": "Paused", "data": self.status_dict()}
        if action == "resume":
            if not self.resume():
                return {
                    "ok": False,
                    "message": "Could not save config.json",
                    "data": self.status_dict(),
                }
            return {"message": "Resumed", "data": self.status_dict()}
        if action == "set_pack":
            pack_id = str(payload.get("pack", "")).strip()
            if not self.library.find(pack_id):
                return {"ok": False, "message": f"Sound pack not found: {pack_id}"}
            self.set_sound_pack(pack_id)
            return {
                "message": f"Switching to {pack_id}",
                "pending": True,
                "pack": pack_id,
            }
        if action == "reload_pack":
            pack_id = str(payload.get("pack", "")).strip()
            pack = self.library.find(pack_id) if pack_id else self.active_pack
            if pack is None:
                return {
                    "ok": False,
                    "message": f"Sound pack not found: {pack_id or '(active)'}",
                }
            self.reload_library()
            last = self._last_pack_load
            if last and last[0] == pack.id and last[1] is False:
                return {
                    "ok": False,
                    "message": f"Could not reload sound pack {pack_id or pack.id}",
                }
            return {"message": f"Reloaded {pack.id}", "data": self.status_dict()}
        if action == "random_pack":
            if not self.random_pack():
                return {"ok": False, "message": "No sound packs are available"}
            return {"message": "Switched to a random pack", "data": self.status_dict()}
        if action == "next_pack":
            if not self._cycle_pack(1):
                return {"ok": False, "message": "No sound packs are available"}
            return {"message": "Next sound pack", "data": self.status_dict()}
        if action == "previous_pack":
            if not self._cycle_pack(-1):
                return {"ok": False, "message": "No sound packs are available"}
            return {"message": "Previous sound pack", "data": self.status_dict()}
        if action == "favorite":
            pack_id = str(payload.get("pack", "")).strip()
            if not pack_id and self.active_pack is not None:
                pack_id = self.active_pack.id
            if not self.library.find(pack_id):
                return {"ok": False, "message": f"Sound pack not found: {pack_id}"}
            if not self.toggle_favorite(pack_id):
                return {
                    "ok": False,
                    "message": "Could not save favorites to config.json",
                    "data": self.status_dict(),
                }
            return {"message": "Favorites updated", "data": self.status_dict()}
        if action == "apply_profile":
            name = str(payload.get("name", "")).strip()
            result = self.apply_saved_profile_result(name)
            if not result.get("ok"):
                return {"ok": False, "message": result.get("message", "Error")}
            return {
                "message": result.get("message", f"Profile applied: {name}"),
                "data": self.status_dict(),
                "missing_pack": result.get("missing_pack", ""),
            }
        if action == "save_profile":
            name = str(payload.get("name", "")).strip()
            error = self.save_current_profile_result(name)
            if error:
                return {"ok": False, "message": error}
            return {"message": f"Profile saved: {name}", "data": self.status_dict()}
        if action == "delete_profile":
            name = str(payload.get("name", "")).strip()
            if not self.delete_profile(name):
                return {"ok": False, "message": f"Profile not found: {name}"}
            return {"message": f"Profile deleted: {name}", "data": self.status_dict()}
        if action == "next_profile":
            if not self.next_profile():
                return {"ok": False, "message": "No profiles saved yet"}
            return {"message": "Next profile", "data": self.status_dict()}
        if action == "open_about":
            self._about()
            return {"message": "Opening About"}
        if action == "reload":
            self.reload_config()
            return {"message": "Reloading configuration"}
        if action == "open_settings":
            self.open_settings()
            return {"message": "Opening settings"}
        if action == "open_packs":
            self.open_pack_manager()
            return {"message": "Opening sound packs"}
        if action == "reset_config":
            if not self.reset_config():
                return {
                    "ok": False,
                    "message": "Configuration reset for this session but could not be saved",
                    "data": self.status_dict(),
                }
            return {"message": "Configuration reset", "data": self.status_dict()}
        return {"ok": False, "message": f"Unknown control action: {action}"}

    def reset_config(self) -> bool:
        with self._apply_lock:
            previous_output = self.output_hint
            with self._lock:
                config_file = getattr(self, "config_file", None)
                if config_file is not None:
                    backup_config(config_file)
                self.config = Config()
                self.output_hint = ""
                self._config_error_mtime = None
                saved = self._save_config_locked(merge_external=False)
            self.audio.set_loudness_match(self.config.loudness_match)
            self.audio.set_random_pitch(self.config.random_pitch)
            self.audio.set_stereo_variation(self.config.stereo_variation)
            if previous_output:
                # Empty output_device means automatic, so the engine must be
                # released from the old explicit device, not just the config.
                try:
                    self.audio.set_output_device("")
                except Exception as exc:
                    log.exception("Could not return audio output to automatic")
                    self.output_hint = previous_output
                    self._notify(
                        "warning",
                        "Could not return audio output to automatic: "
                        f"{exc}. The previous device is still in use.",
                    )
            try:
                self.audio.set_audio_options(
                    exclusive=self.config.audio_exclusive,
                    blocksize=self.config.audio_buffer,
                    sample_rate=self.config.audio_sample_rate,
                )
            except Exception:
                log.exception("Could not reset audio options")
            self.audio.set_enabled_volume(self.config.volume, self._sounds_active())
            self._last_effective = self._sounds_active()
            self._apply_router_settings()
            self._sync_process_watch()
            self._sync_mouse_sounds()
            self._sync_mic_watch()
            tracing.set_enabled(self.config.trace_enabled)
            pack = self.library.resolve(self.config)
            if pack is not None:
                self._request_pack_switch(pack, persist=False, preview=False)
        self._rebuild_tray_menu()
        self._refresh_tray()
        log.info("Configuration reset to defaults")
        return saved

    def quit(self) -> None:
        log.info("Exit requested")
        self._stop_all()

    def _stop_all(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        deadline = time.monotonic() + SHUTDOWN_JOIN_SECONDS
        self._watcher_stop.set()
        self._state_stop.set()
        self._pack_worker_stop.set()
        with self._pack_cond:
            self._pack_cond.notify_all()
        watcher = self._process_watcher
        self._process_watcher = None
        if watcher is not None:
            watcher.stop()
        self._stop_mouse_sounds()
        mic_watcher = self._mic_watcher
        self._mic_watcher = None
        if mic_watcher is not None:
            mic_watcher.stop()
        tracing.shutdown()
        if self._control is not None:
            remaining = deadline - time.monotonic()
            self._control.stop(timeout=max(0.1, min(2.0, remaining)))
            self._control = None
        for worker in (self._pack_worker, self._state_thread, self._watcher):
            if worker and worker.is_alive():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    log.warning(
                        "Shutdown deadline reached; not waiting for %s",
                        worker.name,
                    )
                    break
                try:
                    worker.join(timeout=min(3.0, remaining))
                except Exception:
                    pass
        self._pack_worker = None
        self._state_thread = None
        self._watcher = None
        try:
            self.router.stop()
        except Exception:
            log.exception("Could not stop keyboard hook")
        try:
            self.audio.stop()
        except Exception:
            log.exception("Could not stop audio engine")
        icon = self._icon
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                log.debug("Could not stop tray icon", exc_info=True)
        log.info("MechKeys stopped")

    # --------------------------------------------------------------- actions
    def _open_config(self) -> None:
        if not self.config_file.exists():
            with self._lock:
                self._save_config_locked()
        open_path(self.config_file)

    def _open_sounds(self) -> None:
        if not self.sounds_dir.is_dir():
            show_message(
                f"The sounds folder does not exist:\n{self.sounds_dir}",
                title=f"{APP_NAME} - sounds",
                error=True,
            )
            return
        open_path(self.sounds_dir)

    def _toggle_startup(self) -> None:
        try:
            if is_startup_enabled():
                disable_startup()
                log.info("Removed startup entry")
            else:
                icons = self._icons
                enable_startup(icons.shortcut_icon if icons else None)
                log.info("Enabled start at login")
            self._refresh_tray()
        except Exception as exc:
            log.exception("Could not change startup setting")
            show_message(
                f"Could not change the startup setting.\n\n{exc}",
                title=f"{APP_NAME} - startup",
                error=True,
            )

    def _about(self) -> None:
        if not self._about_lock.acquire(blocking=False):
            return

        def run() -> None:
            try:
                from .about_ui import run_about

                run_about(self)
            except Exception:
                log.exception("Could not show About dialog")
                info = self.audio.describe()
                text = (
                    f"{APP_NAME} {__version__}\n"
                    f"{APP_DESCRIPTION}\n\n"
                    f"Sound pack: {info.get('pack_name') or '(unknown)'}\n"
                    f"Audio device: {info['device']}\n"
                    f"Sample rate: {info['sample_rate'] or 'n/a'} Hz\n"
                    f"Output latency: {info['latency_ms']} ms\n\n"
                    f"Config: {self.config_file}\n"
                    f"Log: {log_file_path()}"
                )
                show_message(text, title=f"About {APP_NAME}")
            finally:
                self._about_lock.release()

        # A modal dialog must not block the tray's Win32 message loop.
        try:
            threading.Thread(
                target=run, name="MechKeysAbout", daemon=True
            ).start()
        except Exception:
            self._about_lock.release()
            raise


# --------------------------------------------------------------------- CLI
def _print(*args) -> None:
    if sys.stdout is not None:
        print(*args)


def _format_size(size: int) -> str:
    if size < 1024 * 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size / 1024 / 1024:.1f} MB"


def _choose_zip_file() -> Path | None:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askopenfilename(
                parent=root,
                title="Import sound pack",
                filetypes=[("Sound pack ZIP", "*.zip"), ("All files", "*.*")],
            )
        finally:
            root.destroy()
        return Path(selected) if selected else None
    except Exception:
        log.exception("Could not open the pack file dialog")
        show_message(
            "Could not open the file picker.\n\n"
            "You can also unzip the pack into the user packs folder and use "
            "Sound pack → Reload sound packs.",
            title=f"{APP_NAME} - import pack",
            error=True,
        )
        return None


def _choose_pack_folder() -> Path | None:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            selected = filedialog.askdirectory(
                parent=root,
                title="Import sound pack folder",
                mustexist=True,
            )
        finally:
            root.destroy()
        return Path(selected) if selected else None
    except Exception:
        log.exception("Could not open the pack folder dialog")
        show_message(
            "Could not open the folder picker.\n\n"
            "You can also copy the folder into the user packs folder and use "
            "Sound pack → Reload sound packs.",
            title=f"{APP_NAME} - import pack",
            error=True,
        )
        return None


def _pack_library() -> PackLibrary:
    library = PackLibrary(base_dir())
    library.scan()
    return library


def _list_packs(config: Config, as_json: bool = False) -> int:
    library = _pack_library()
    active = library.resolve(config)
    if as_json:
        _print_json(
            {
                "packs": [
                    {
                        "id": pack.id,
                        "name": pack.name,
                        "brand": pack.brand,
                        "license": pack.license,
                        "verified": pack.verified,
                        "bundled": pack.bundled,
                        "samples": pack.sample_count,
                        "key_up": pack.supports_key_up,
                        "size_bytes": pack.size_bytes,
                        "converted_from": pack.converted_from,
                        "folder": str(pack.folder),
                    }
                    for pack in library.packs
                ],
                "active": active.id if active else "",
                "bundled_dir": str(library.bundled_dir),
                "user_dir": str(library.user_dir),
                "warnings": list(library.errors),
            }
        )
        return 0
    _print(f"Sound packs ({len(library.packs)}):")
    for pack in library.packs:
        marker = "*" if active is not None and pack.id == active.id else " "
        brand = pack.brand or "Other"
        license_name = pack.license or "unknown"
        status = "verified" if pack.verified else "UNOFFICIAL"
        _print(
            f" {marker} {pack.id:28} {brand:12} {pack.name:34} "
            f"{license_name:10} {pack.sample_count:3} samples  {status}"
        )
    if library.errors:
        _print()
        _print("Pack warnings:")
        for error in library.errors:
            _print(f"  - {error}")
    _print()
    _print("All bundled recordings are community-sourced and marked")
    _print("UNOFFICIAL unless their recording origin was independently verified.")
    _print("See --pack-info ID for creator, license, attribution and source.")
    _print(f"Bundled packs: {library.bundled_dir}")
    _print(f"User packs:    {library.user_dir}")
    return 0


def _pack_info(config: Config, pack_id: str | None, as_json: bool = False) -> int:
    library = _pack_library()
    pack = library.find(pack_id) if pack_id else library.resolve(config)
    if pack is None:
        _print(f"Sound pack not found: {pack_id!r}")
        return 1
    if as_json:
        _print_json(
            {
                "id": pack.id,
                "name": pack.name,
                "brand": pack.brand,
                "switch": pack.switch,
                "type": pack.type,
                "description": pack.description,
                "author": pack.author,
                "license": pack.license,
                "license_url": pack.license_url,
                "source": pack.source,
                "attribution": pack.attribution,
                "copyright": pack.copyright,
                "verified": pack.verified,
                "provenance": pack.provenance,
                "verification_note": pack.verification_note,
                "samples": pack.sample_count,
                "key_up": pack.supports_key_up,
                "size_bytes": pack.size_bytes,
                "converted_from": pack.converted_from,
                "folder": str(pack.folder),
                "warnings": list(pack.warnings),
            }
        )
        return 0
    _print(f"Name: {pack.name} ({pack.id})")
    _print(f"Brand: {pack.brand or '(unknown)'}")
    _print(f"Switch: {pack.switch or '(unknown)'}")
    _print(f"Type: {pack.type or '(unknown)'}")
    if pack.description:
        _print(f"Description: {pack.description}")
    _print(f"Creator: {pack.author or '(unknown)'}")
    _print(f"Status: {'Verified' if pack.verified else 'UNOFFICIAL / UNVERIFIED'}")
    _print(f"Provenance: {pack.provenance}")
    _print(f"Verification note: {pack.verification_note}")
    _print(f"License: {pack.license or '(unknown)'}")
    _print(f"License document: {pack.license_url or '(not provided)'}")
    _print(f"Attribution requirements: {pack.attribution}")
    _print(f"Copyright: {pack.copyright or '(not provided)'}")
    _print(f"Original source: {pack.source or '(not provided)'}")
    _print(f"Samples: {pack.sample_count}")
    _print(f"Key-up sounds: {'yes' if pack.supports_key_up else 'no'}")
    _print(f"Folder: {pack.folder}")
    if pack.warnings:
        _print("Warnings:")
        for warning in pack.warnings[:10]:
            _print(f"  - {warning}")
    return 0


def _import_pack_cli(config: Config, args: argparse.Namespace) -> int:
    path = Path(args.import_pack)
    try:
        preview = inspect_pack_source(
            path,
            license_override=args.license or "",
            source_override=args.source or "",
            name_override=args.name or "",
        )
    except Exception as exc:
        _print(f"Could not read pack: {exc}")
        return 1

    _print(f"Pack: {preview.name}")
    _print(f"Author: {preview.author}")
    _print(f"License: {preview.license}")
    _print(f"Source: {preview.source}")
    _print(f"Format: {preview_format_label(preview.kind)}")
    _print(f"Files: {preview.file_count}")
    _print(f"Size: {_format_size(preview.total_bytes)}")
    _print(f"ID: {preview.pack_id}")
    for warning in preview.warnings:
        _print(f"Warning: {warning}")
    library = _pack_library()
    destination = library.user_dir / preview.pack_id
    if destination.exists():
        existing_hash = installed_source_hash(destination)
        if preview.source_hash and existing_hash == preview.source_hash:
            _print("This source is identical to the installed copy.")
        elif args.replace:
            _print("An existing pack with this id will be replaced.")
        else:
            _print(
                "An existing pack with this id is installed; pass --replace "
                "to update it."
            )
    if not args.yes:
        _print()
        _print("Not installed. Re-run with --yes to install this pack.")
        return 0

    try:
        result = import_pack_source(
            path,
            library.user_dir,
            replace=args.replace,
            license_override=args.license or "",
            source_override=args.source or "",
            name_override=args.name or "",
        )
    except Exception as exc:
        _print(f"Could not install pack: {exc}")
        return 1

    _print()
    _print(f"Installed {result.name} in {result.folder}")
    if args.set_active:
        def select_imported(fresh: Config) -> None:
            fresh.sound_pack = result.pack_id
            fresh.sounds_dir = ""
            fresh.active_profile = ""

        if not _update_cli_config(select_imported):
            return 1
        _print(f"Active sound pack set to {result.pack_id}")
        if instance_running():
            # The config watcher sees the same id/folder as before, so ask the
            # running app to reload the replaced bank explicitly (TRUTH-010).
            reload_result = _send_control(
                "reload_pack", pack=result.pack_id, timeout=2.0
            )
            if reload_result is None:
                _print(
                    "MechKeys is running but did not confirm the reload; "
                    "use --status or the tray's Reload sound packs item."
                )
            elif not reload_result.get("ok"):
                _print(
                    str(
                        reload_result.get("message")
                        or "MechKeys could not reload the installed pack"
                    )
                )
    else:
        _print(f"Use it with: mechkeys.cmd --set-pack {result.pack_id}")
        if instance_running():
            status = _send_control("status", timeout=1.0)
            active_id = (
                str(status.get("data", {}).get("pack") or "")
                if isinstance(status, dict) and isinstance(status.get("data"), dict)
                else ""
            )
            if active_id == result.pack_id:
                # Replacing the active pack changes its files without changing
                # the config, so ask the app to drop the decoded bank.
                reload_result = _send_control(
                    "reload_pack", pack=result.pack_id, timeout=2.0
                )
                if reload_result is None:
                    _print(
                        "The active pack was replaced; MechKeys did not confirm "
                        "the reload. Use the tray's Reload sound packs item."
                    )
                elif not reload_result.get("ok"):
                    _print(
                        str(
                            reload_result.get("message")
                            or "MechKeys could not reload the replaced pack"
                        )
                    )
    return 0


def _preview_pack(config: Config, pack_id: str | None) -> int:
    library = _pack_library()
    pack = library.find(pack_id) if pack_id else library.resolve(config)
    if pack is None:
        _print(f"Sound pack not found: {pack_id!r}")
        _list_packs(config)
        return 1
    engine = AudioEngine(
        pack.folder,
        volume=config.volume,
        random_pitch=config.random_pitch,
        output_device=config.output_device,
        pack_info=pack,
        exclusive=config.audio_exclusive,
        blocksize=config.audio_buffer or 0,
        sample_rate=config.audio_sample_rate,
    )
    engine.set_loudness_match(config.loudness_match)
    try:
        engine.start()
        info = engine.describe()
        if not info.get("stream_active"):
            _print(f"Could not open an audio output: {info.get('last_stream_error')}")
            return 1
        _print(
            f"Previewing {pack.name} ({pack.brand or 'Other'}, "
            f"{pack.license or 'unknown license'}) on {info['device']}..."
        )
        for key in ("KeyA", "KeyS", "KeyD", "KeyF"):
            engine.play("regular", key)
            time.sleep(0.12)
            if config.key_up:
                engine.play_up("regular", key)
            time.sleep(0.08)
        for kind, key in (
            ("space", "Space"),
            ("enter", "Enter"),
            ("backspace", "Backspace"),
            ("shift", "ShiftLeft"),
        ):
            engine.play(kind, key)
            time.sleep(0.22)
            if config.key_up:
                engine.play_up(kind, key)
            time.sleep(0.12)
        time.sleep(0.2)
        _print("Done.")
        return 0
    except Exception as exc:
        _print(f"Could not preview pack: {exc}")
        log.exception("Pack preview failed")
        return 1
    finally:
        engine.stop()


def _doctor(config: Config, as_json: bool = False) -> int:
    library = _pack_library()
    active = library.resolve(config)
    if as_json:
        _print_json(
            {
                "version": __version__,
                "python": sys.version.split()[0],
                "platform": sys.platform,
                "base_dir": str(base_dir()),
                "config": str(config_path()),
                "log": str(log_file_path()),
                "bundled_dir": str(library.bundled_dir),
                "user_dir": str(library.user_dir),
                "pack_count": len(library.packs),
                "active_pack": (
                    {
                        "id": active.id,
                        "name": active.name,
                        "folder": str(active.folder),
                        "license": active.license,
                        "author": active.author,
                        "verified": active.verified,
                        "samples": active.sample_count,
                        "key_up": active.supports_key_up,
                    }
                    if active
                    else None
                ),
                "configured_output": display_device_hint(config.output_device),
                "startup": is_startup_enabled(),
                "windows_raw_input": config.windows_raw_input,
                "mic_mute_enabled": config.mic_mute_enabled,
                "trace_enabled": config.trace_enabled,
                "warnings": list(library.errors),
            }
        )
        return 0
    _print(f"MechKeys {__version__} diagnostic")
    _print(f"Python: {sys.version.split()[0]}")
    _print(f"Platform: {sys.platform}")
    _print(f"Base directory: {base_dir()}")
    _print(f"Config: {config_path()}")
    _print(f"Log: {log_file_path()}")
    _print(f"Bundled packs: {library.bundled_dir}")
    _print(f"User packs: {library.user_dir}")
    _print(f"Available packs: {len(library.packs)}")
    if active is not None:
        _print(f"Active pack: {active.name} ({active.id})")
        _print(f"Pack folder: {active.folder}")
        _print(f"Pack license: {active.license or '(unknown)'}")
        _print(f"Pack author: {active.author or '(unknown)'}")
        _print(
            f"Pack status: "
            f"{'License verified' if active.verified else 'UNOFFICIAL / UNVERIFIED'}"
        )
        _print(f"Pack source: {active.source or '(not provided)'}")
        _print(f"Pack license document: {active.license_url or '(not provided)'}")
        _print(f"Pack attribution: {active.attribution}")
        _print(f"Pack key-up sounds: {'yes' if active.supports_key_up else 'no'}")
        _print(f"Pack samples: {active.sample_count}")
    else:
        _print("Active pack: none")
    if library.errors:
        _print("Pack warnings:")
        for error in library.errors:
            _print(f"  - {error}")
    _print(f"Configured output: {display_device_hint(config.output_device)}")
    _print(f"Startup shortcut: {'yes' if is_startup_enabled() else 'no'}")
    if sys.platform.startswith("win"):
        try:
            from .windows_input import list_keyboard_devices

            devices = list_keyboard_devices()
            mode = "Raw Input" if config.windows_raw_input else "pynput fallback"
            _print(f"Windows input mode: {mode}")
            _print(f"Raw Input keyboards: {len(devices)}")
            for path in devices[:8]:
                _print(f"  {path}")
        except Exception as exc:
            _print(f"Windows input: could not check ({exc})")
    if sys.platform.startswith("linux"):
        try:
            from .linux_hook import input_diagnostics

            keyboards, devices, input_error = input_diagnostics()
            _print(f"Input devices: {keyboards} keyboard(s) readable of {devices}")
            if input_error:
                _print(f"Input warning: {input_error}")
        except Exception as exc:
            _print(f"Input devices: could not check ({exc})")
    _print()

    _print("Audio host APIs:")
    try:
        default_out = sd.query_devices(kind="output")
        for index, host in enumerate(sd.query_hostapis()):
            _print(
                f"  [{index}] {host.get('name')} "
                f"(devices={len(host.get('devices', []))}, "
                f"default_output={host.get('default_output_device')})"
            )
        _print()
        _print("Output devices:")
        for index, device in enumerate(sd.query_devices()):
            if int(device.get("max_output_channels", 0)) <= 0:
                continue
            marker = (
                " *"
                if device.get("name") == default_out.get("name")
                and device.get("hostapi") == default_out.get("hostapi")
                else ""
            )
            _print(
                f"  [{index}]{marker} {device.get('name')} | "
                f"{device.get('default_samplerate')} Hz | "
                f"out={device.get('max_output_channels')} | "
                f"host={sd.query_hostapis(device.get('hostapi', 0)).get('name')}"
            )
    except Exception as exc:
        _print(f"  Could not enumerate audio devices: {exc}")

    _print()
    if active is None:
        _print("Engine: skipped (no usable sound pack)")
        _print("Diagnostic finished.")
        return 1
    engine = AudioEngine(
        active.folder,
        volume=0.0,
        random_pitch=0.0,
        output_device=config.output_device,
        pack_info=active,
        exclusive=config.audio_exclusive,
        blocksize=config.audio_buffer or 0,
        sample_rate=config.audio_sample_rate,
    )
    try:
        engine.start()
        info = engine.describe()
        _print(f"Engine: {info['device']}")
        if not info.get("stream_active"):
            _print(f"Engine failed: {info.get('last_stream_error') or 'no output stream'}")
            return 1
        _print(f"Sample rate: {info['sample_rate']} Hz")
        _print(f"Measured output latency: {info['latency_ms']} ms")
        _print(
            f"WASAPI exclusive: requested={info['exclusive']} "
            f"active={info['exclusive_active']}"
        )
        _print(
            f"Buffer: {info['blocksize'] or 'auto'} frames; "
            f"requested rate: {info['requested_sample_rate'] or 'device default'} Hz"
        )
        _print(f"Sound bank load: {info['bank_load_ms']:.0f} ms")
        _print(
            f"Callback underruns: {info['callback_underflows']}  "
            f"overflows: {info['callback_overflows']}"
        )
        bank = engine.bank
        if bank is not None:
            _print(
                f"Sound bank: {bank.info.sample_count if bank.info else len(bank.samples)} "
                f"samples in {len(bank.down)} down + {len(bank.up)} up groups "
                f"at {bank.rate} Hz"
            )
            for direction, groups in (("down", bank.down), ("up", bank.up)):
                for name in sorted(groups):
                    group = groups[name]
                    peak = float(np.max(np.abs(group[0]))) if group else 0.0
                    _print(
                        f"  {name:14} {direction:4} {len(group):2} sample(s)  "
                        f"first={len(group[0]) / bank.rate * 1000:5.0f} ms  "
                        f"peak={peak:.2f}"
                    )
    except Exception as exc:
        _print(f"Engine failed: {exc}")
        log.exception("Doctor audio check failed")
        return 1
    finally:
        engine.stop()
    _print()
    _print("Diagnostic finished.")
    return 0


def _test_sound(
    config: Config,
    sample: str,
    volume: float | None,
    pack_id: str | None = None,
    key: str | None = None,
) -> int:
    library = _pack_library()
    pack = library.find(pack_id) if pack_id else library.resolve(config)
    if pack is None:
        _print(f"Sound pack not found: {pack_id!r}")
        return 1
    engine = AudioEngine(
        pack.folder,
        volume=config.volume if volume is None else volume,
        random_pitch=config.random_pitch,
        output_device=config.output_device,
        pack_info=pack,
        exclusive=config.audio_exclusive,
        blocksize=config.audio_buffer or 0,
        sample_rate=config.audio_sample_rate,
    )
    engine.set_loudness_match(config.loudness_match)
    try:
        engine.start()
        info = engine.describe()
        if not info.get("stream_active"):
            _print(f"Could not open an audio output: {info.get('last_stream_error')}")
            return 1
        _print(
            f"Playing {sample!r} from {pack.name} on {info['device']} "
            f"({info['sample_rate']} Hz)..."
        )
        for _ in range(3):
            engine.play(sample, key)
            time.sleep(0.16)
            if config.key_up:
                engine.play_up(sample, key)
            time.sleep(0.12)
        time.sleep(0.3)
        _print("Done.")
        return 0
    except Exception as exc:
        _print(f"Could not play test sound: {exc}")
        log.exception("Test sound failed")
        return 1
    finally:
        engine.stop()


def _validate_config(config: Config, as_json: bool = False) -> int:
    problems: list[str] = []
    warnings: list[str] = []
    path = config_path()
    if path.exists():
        try:
            read_config(path)
        except ConfigError as exc:
            problems.append(str(exc))
    else:
        warnings.append(f"No config file yet; defaults are active ({path}).")

    hotkeys = {"toggle": config.hotkey, **config.action_hotkeys}
    problems.extend(hotkey_conflicts(hotkeys))

    library = _pack_library()
    # A corrupt non-default pack used to be merely a warning, so a release could
    # pass --validate while shipping unreadable audio. Treat scan errors and
    # decode failures as hard problems.
    problems.extend(library.errors)
    active = library.resolve(config)
    if not library.packs:
        problems.append(
            f"No sound packs were found in {library.bundled_dir} or "
            f"{library.user_dir}"
        )
    elif active is None:
        problems.append(
            f"Configured pack {config.sound_pack!r} is not available"
        )
    if config.sound_pack and library.find(config.sound_pack) is None:
        warnings.append(
            f"Configured pack {config.sound_pack!r} was not found; "
            f"the active pack falls back to {active.id if active else '(none)'}."
        )
    for pack in library.packs:
        for warning in pack.warnings:
            warnings.append(f"{pack.id}: {warning}")
        try:
            bank = SoundBank.load(pack.folder, 44100, pack)
            if not bank.down:
                problems.append(f"{pack.id}: no playable down samples")
        except Exception as exc:
            problems.append(f"{pack.id}: could not decode samples: {exc}")

    if config.active_profile and config.active_profile not in config.profiles:
        warnings.append(
            f"Active profile {config.active_profile!r} is no longer present."
        )
    for profile_name, profile in config.profiles.items():
        profile_pack = profile.get("sound_pack")
        if profile_pack and library.find(profile_pack) is None:
            warnings.append(
                f"Profile {profile_name!r} references missing pack {profile_pack!r}."
            )

    result = {
        "ok": not problems,
        "config": str(path),
        "schema": CONFIG_SCHEMA,
        "packs": len(library.packs),
        "active_pack": active.id if active else "",
        "profiles": sorted(config.profiles),
        "problems": problems,
        "warnings": warnings,
    }
    if as_json:
        _print_json(result)
    else:
        _print(f"Config: {path}")
        _print(f"Schema: {CONFIG_SCHEMA}")
        _print(f"Sound packs: {len(library.packs)}")
        _print(f"Active pack: {active.id if active else '(none)'}")
        if problems:
            _print("Problems:")
            for problem in problems:
                _print(f"  - {problem}")
        if warnings:
            _print("Warnings:")
            for warning in warnings:
                _print(f"  - {warning}")
        _print("OK" if not problems else "Validation failed")
    return 0 if not problems else 1


def _validate_pack_source(path: Path, as_json: bool = False) -> int:
    try:
        preview = inspect_pack_source(path)
    except Exception as exc:
        if as_json:
            _print_json({"ok": False, "path": str(path), "error": str(exc)})
        else:
            _print(f"Invalid sound pack: {exc}")
        return 1
    ok = preview.kind not in {"unknown"} and not any(
        warning.startswith(
            ("No supported audio files", "No usable audio file")
        )
        for warning in preview.warnings
    )
    data = {
        "ok": ok,
        "path": str(path),
        "kind": preview.kind,
        "id": preview.pack_id,
        "name": preview.name,
        "author": preview.author,
        "license": preview.license,
        "files": preview.file_count,
        "bytes": preview.total_bytes,
        "warnings": list(preview.warnings),
    }
    if as_json:
        _print_json(data)
    else:
        _print(f"Pack: {preview.name} ({preview.pack_id})")
        _print(f"Format: {preview_format_label(preview.kind)}")
        _print(f"Files: {preview.file_count} ({_format_size(preview.total_bytes)})")
        _print(f"License: {preview.license}")
        for warning in preview.warnings:
            _print(f"Warning: {warning}")
        _print("OK" if ok else "Validation failed")
    return 0 if ok else 1


def _list_input_devices(as_json: bool = False) -> int:
    if sys.platform.startswith("win"):
        try:
            from .windows_input import list_keyboard_devices

            devices = [
                {"path": path, "name": path, "keyboard": True}
                for path in list_keyboard_devices()
            ]
        except Exception as exc:
            if as_json:
                _print_json({"devices": [], "error": str(exc)})
            else:
                _print(f"Could not enumerate Raw Input devices: {exc}")
            return 1
        if as_json:
            _print_json({"devices": devices})
        else:
            for device in devices:
                _print(device["path"])
            if not devices:
                _print("No Raw Input keyboards were found.")
            else:
                _print()
                _print(
                    "Use a unique substring of a path in input_allow or "
                    "input_exclude."
                )
        return 0
    if not sys.platform.startswith("linux"):
        message = "Input device selection is only available on Windows and Linux."
        if as_json:
            _print_json({"devices": [], "message": message})
        else:
            _print(message)
        return 0
    try:
        from evdev import InputDevice, list_devices

        from .linux_hook import _is_keyboard
    except Exception as exc:
        _print(f"Could not load evdev: {exc}")
        return 1
    devices = []
    for path in sorted(list_devices()):
        try:
            device = InputDevice(path)
        except Exception as exc:
            devices.append(
                {"path": path, "name": "", "keyboard": False, "error": str(exc)}
            )
            continue
        try:
            try:
                keyboard = bool(_is_keyboard(device))
            except Exception:
                keyboard = False
            devices.append(
                {
                    "path": device.path,
                    "name": device.name,
                    "keyboard": keyboard,
                }
            )
        finally:
            device.close()
    if as_json:
        _print_json({"devices": devices})
    else:
        for device in devices:
            marker = "keyboard" if device["keyboard"] else "other"
            suffix = f" ({device['error']})" if device.get("error") else ""
            _print(
                f"{device['path']}: {device['name'] or '(unreadable)'} "
                f"[{marker}]{suffix}"
            )
        _print()
        _print(
            "Filter keyboards with config keys input_allow / input_exclude "
            "(case-insensitive name or path substrings)."
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="MechKeys",
        description="System-wide mechanical keyboard sounds for Windows and Linux.",
    )
    parser.add_argument(
        "--version", action="version", version=f"MechKeys {__version__}"
    )
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    parser.add_argument(
        "--json", action="store_true", help="machine-readable output where supported"
    )
    parser.add_argument(
        "--status", action="store_true", help="print the running app status and exit"
    )
    parser.add_argument(
        "--toggle", action="store_true", help="toggle sounds in the running app"
    )
    parser.add_argument("--mute", action="store_true", help="turn sounds off")
    parser.add_argument("--unmute", action="store_true", help="turn sounds on")
    parser.add_argument(
        "--set-volume",
        type=float,
        metavar="0..1",
        help="set master volume and exit",
    )
    parser.add_argument(
        "--pause",
        type=float,
        metavar="MINUTES",
        help="pause sounds for this many minutes (0 resumes)",
    )
    parser.add_argument("--resume", action="store_true", help="cancel a pause timer")
    parser.add_argument(
        "--reset-config",
        action="store_true",
        help="reset config.json to defaults (requires --yes)",
    )
    parser.add_argument(
        "--export-diagnostics",
        nargs="?",
        const="",
        metavar="ZIP",
        help="write a diagnostic bundle and exit",
    )
    parser.add_argument(
        "--manage-packs",
        action="store_true",
        help="open the sound pack manager and exit",
    )
    parser.add_argument(
        "--settings", action="store_true", help="open the settings window and exit"
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="validate config.json, hotkeys and sound packs, then exit",
    )
    parser.add_argument(
        "--validate-pack",
        metavar="ZIP_OR_FOLDER",
        help="inspect a pack ZIP/folder and print warnings, then exit",
    )
    parser.add_argument(
        "--list-inputs",
        action="store_true",
        help="list keyboards visible to the Linux evdev backend and exit",
    )
    parser.add_argument(
        "--doctor", action="store_true", help="print audio/config diagnostics and exit"
    )
    parser.add_argument(
        "--list-packs",
        action="store_true",
        help="list available sound packs and exit",
    )
    parser.add_argument(
        "--pack-info",
        metavar="ID",
        nargs="?",
        const="",
        help="show creator, license, attribution, source and verification status",
    )
    parser.add_argument(
        "--set-pack",
        metavar="ID",
        help="save a sound pack selection to the config and exit",
    )
    parser.add_argument(
        "--random-pack",
        action="store_true",
        help="switch the running app to a random sound pack",
    )
    parser.add_argument(
        "--next-pack",
        action="store_true",
        help="switch the running app to the next sound pack",
    )
    parser.add_argument(
        "--prev-pack",
        action="store_true",
        help="switch the running app to the previous sound pack",
    )
    parser.add_argument(
        "--favorite",
        nargs="?",
        const="",
        metavar="ID",
        help="toggle a pack favorite (default: the active pack)",
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="list saved setting profiles and exit",
    )
    parser.add_argument(
        "--profile",
        metavar="NAME",
        help="apply a saved profile",
    )
    parser.add_argument(
        "--save-profile",
        metavar="NAME",
        help="save the current settings as a named profile",
    )
    parser.add_argument(
        "--delete-profile",
        metavar="NAME",
        help="delete a saved profile",
    )
    parser.add_argument(
        "--next-profile",
        action="store_true",
        help="switch to the next saved profile",
    )
    parser.add_argument(
        "--create-pack",
        metavar="FOLDER",
        help="scaffold a new sound-pack folder and pack.json, then exit",
    )
    parser.add_argument(
        "--pack-id",
        metavar="ID",
        help="pack id for --create-pack (default: derived from --name)",
    )
    parser.add_argument(
        "--author",
        metavar="TEXT",
        help="creator name for --create-pack",
    )
    parser.add_argument(
        "--brand",
        metavar="TEXT",
        help="brand/group for --create-pack (default: Custom)",
    )
    parser.add_argument(
        "--description",
        metavar="TEXT",
        help="description for --create-pack",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow --create-pack to write into a non-empty folder",
    )
    parser.add_argument(
        "--benchmark",
        nargs="?",
        const=3.0,
        type=float,
        metavar="SECONDS",
        help="benchmark pack load/pitch cost and live audio, then exit",
    )
    parser.add_argument(
        "--check-updates",
        action="store_true",
        help="open the GitHub Releases page in the browser and exit",
    )
    parser.add_argument(
        "--pack",
        metavar="ID",
        help="use this sound pack for this run (or with --test-sound)",
    )
    parser.add_argument(
        "--preview-pack",
        metavar="ID",
        help="play a short preview of a sound pack and exit",
    )
    parser.add_argument(
        "--import-pack",
        metavar="ZIP_OR_FOLDER",
        help=(
            "inspect/import a sound pack ZIP or folder "
            "(native, community V2 or best-effort V1)"
        ),
    )
    parser.add_argument(
        "--set-active",
        action="store_true",
        help="select the imported pack after --import-pack",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="replace an existing pack with the same id",
    )
    parser.add_argument(
        "--license",
        metavar="TEXT",
        help="license override for --import-pack, or license for --create-pack",
    )
    parser.add_argument(
        "--source",
        metavar="TEXT",
        help="source override for --import-pack",
    )
    parser.add_argument(
        "--name",
        metavar="TEXT",
        help="name override for --import-pack, or required name for --create-pack",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="install without the interactive confirmation prompt",
    )
    parser.add_argument(
        "--test-sound",
        action="store_true",
        help="play a sample through the engine and exit",
    )
    parser.add_argument(
        "--sample",
        default="regular",
        help="sample category for --test-sound (default: regular)",
    )
    parser.add_argument(
        "--key",
        default=None,
        help="W3C key name for --test-sound, e.g. KeyA or Space",
    )
    parser.add_argument(
        "--volume",
        type=float,
        default=None,
        help="volume for --test-sound, 0.0-1.0",
    )
    parser.add_argument(
        "--install-startup", action="store_true", help="enable start at login"
    )
    parser.add_argument(
        "--uninstall-startup", action="store_true", help="disable start at login"
    )
    parser.add_argument(
        "--install-shortcut",
        action="store_true",
        help="create an application menu shortcut",
    )
    parser.add_argument(
        "--uninstall-shortcut",
        action="store_true",
        help="remove the application menu shortcut",
    )
    parser.add_argument(
        "--write-icon", action="store_true", help="write the tray/shortcut icon and exit"
    )
    return parser


def _print_json(data) -> None:
    _print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def _config_status(config: Config) -> dict:
    paused = pause_active(config.pause_until)
    quiet_active = bool(
        config.quiet_hours_enabled
        and in_quiet_hours(
            datetime.now(),
            config.quiet_hours_start,
            config.quiet_hours_end,
        )
    )
    if not config.enabled:
        state = "OFF"
    elif paused:
        state = "PAUSED"
    elif quiet_active:
        state = "QUIET HOURS"
    else:
        state = "NOT RUNNING"
    return {
        "version": __version__,
        "enabled": config.enabled,
        "sounds_active": False,
        "sounds_enabled": bool(config.enabled) and not paused and not quiet_active,
        "output_active": False,
        "state": state,
        "paused": paused,
        "volume": config.volume,
        "volume_steps": list(config.volume_steps),
        "volume_step": config.volume_step,
        "favorite_packs": list(config.favorite_packs),
        "recent_packs": list(config.recent_packs),
        "pack": config.sound_pack,
        "pause_until": config.pause_until,
        "quiet_hours": {
            "enabled": config.quiet_hours_enabled,
            "active": quiet_active,
            "start": config.quiet_hours_start,
            "end": config.quiet_hours_end,
        },
        "hotkeys": {"toggle": config.hotkey, **config.action_hotkeys},
        "profile": config.active_profile,
        "profiles": sorted(config.profiles),
        "hold_repeat": config.hold_repeat,
        "mouse_sounds": config.mouse_sounds,
        "per_app_mute_enabled": config.per_app_mute_enabled,
        "per_app_mute": list(config.per_app_mute),
        "mic_mute_enabled": config.mic_mute_enabled,
        "windows_raw_input": config.windows_raw_input,
        "trace_enabled": config.trace_enabled,
        "running": False,
    }


def _send_control(
    action: str, *, timeout: float = 1.5, **payload
) -> dict | None:
    try:
        return send_action(action, timeout=timeout, **payload)
    except Exception:
        log.debug("Control command %r failed", action, exc_info=True)
        return None


def _send_tracked_control(
    action: str, *, timeout: float = 1.5, **payload
) -> tuple[dict | None, str]:
    """Send a non-idempotent command and reconcile a timeout.

    Returns ``(result, state)`` where state is ``done`` (result is final),
    ``in_flight`` (the app started it but has not answered), ``queued`` (the
    app has not read it; the command file was kept so it applies exactly once)
    or ``failed`` (the command file could not be written at all).
    """
    command_id = uuid.uuid4().hex
    try:
        result = send_action(
            action,
            timeout=timeout,
            command_id=command_id,
            keep_on_timeout=True,
            **payload,
        )
    except Exception:
        log.debug("Control command %r failed", action, exc_info=True)
        return None, "failed"
    if result is not None:
        return result, "done"
    status = query_command(command_id)
    data = (status or {}).get("data") if isinstance(status, dict) else None
    if isinstance(data, dict):
        if data.get("processed"):
            inner = data.get("result")
            if isinstance(inner, dict):
                return inner, "done"
        if data.get("in_flight"):
            return None, "in_flight"
    return None, "queued"


def _capture_output(func, *args) -> str:
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        func(*args)
    return buffer.getvalue()


def _save_cli_config(config: Config) -> bool:
    try:
        save_config(config)
        return True
    except (ConfigError, OSError) as exc:
        _print(f"Could not save config: {exc}")
        return False


def _update_cli_config(mutate) -> bool:
    """Atomically update config from a short-lived CLI process."""
    wrote = [False]

    def tracked(fresh: Config):
        result = mutate(fresh)
        wrote[0] = result is not False
        return result

    try:
        update_config(tracked)
        return wrote[0]
    except (ConfigError, OSError) as exc:
        _print(f"Could not save config: {exc}")
        return False


def _list_profiles(config: Config, as_json: bool = False) -> int:
    result = _send_control("status")
    data = (result or {}).get("data") if result and result.get("ok") else None
    if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
        profiles = data["profiles"]
        active = str(data.get("profile") or "")
    else:
        profiles = config.profiles
        active = config.active_profile
    if as_json:
        _print_json(
            {
                "active": active,
                "profiles": [
                    {
                        "name": name,
                        "active": name == active,
                        "fields": dict(profile),
                    }
                    for name, profile in sorted(profiles.items())
                ],
            }
        )
        return 0
    if not profiles:
        _print("No profiles saved. Use --save-profile NAME to create one.")
        return 0
    _print(f"Saved profiles ({len(profiles)}):")
    for name, profile in sorted(profiles.items()):
        marker = "*" if name == active else " "
        _print(f" {marker} {name}: {_profile_summary(profile)}")
    return 0


def _profile_summary(profile) -> str:
    from .profiles import profile_summary

    return profile_summary(profile)


def _apply_profile_cli(config: Config, name: str, as_json: bool = False) -> int:
    from .profiles import apply_profile as apply_values

    requested = clean_profile_name(name)
    if not requested:
        _print("Profile name must be 1-40 printable characters.")
        return 1
    if requested not in config.profiles:
        _print(f"Profile not found: {requested}")
        return 1
    result = _send_control("apply_profile", name=requested)
    if result is not None:
        if not result.get("ok"):
            _print(str(result.get("message") or "Profile not found"))
            return 1
        if as_json:
            _print_json(result)
        else:
            _print(str(result.get("message") or f"Profile applied: {requested}"))
        return 0

    def apply_fresh(fresh: Config) -> bool:
        profile = fresh.profiles.get(requested)
        if profile is None:
            return False
        library = _pack_library()
        previous = (fresh.sound_pack, fresh.sounds_dir)
        if not apply_values(fresh, profile):
            return False
        if (
            (fresh.sound_pack, fresh.sounds_dir) != previous
            and fresh.sound_pack
            and library.find(fresh.sound_pack) is None
        ):
            _print(
                f"Profile {requested!r} references missing pack "
                f"{fresh.sound_pack!r}; the current pack was kept."
            )
            fresh.sound_pack, fresh.sounds_dir = previous
        fresh.active_profile = requested
        return True

    if not _update_cli_config(apply_fresh):
        _print(f"Profile not found: {requested}")
        return 1
    if as_json:
        _print_json({"ok": True, "message": f"Profile applied: {requested}"})
    else:
        _print(f"Profile applied in config: {requested}")
    return 0


def _save_profile_cli(config: Config, name: str, as_json: bool = False) -> int:
    from .profiles import capture_profile

    requested = clean_profile_name(name)
    if not requested:
        _print("Profile name must be 1-40 printable characters.")
        return 1
    result = _send_control("save_profile", name=requested)
    if result is not None:
        if not result.get("ok"):
            _print(str(result.get("message") or "Could not save profile"))
            return 1
        if as_json:
            _print_json(result)
        else:
            _print(str(result.get("message") or f"Profile saved: {requested}"))
        return 0

    error_holder: list[str] = []

    def save_fresh(fresh: Config) -> bool:
        error = profile_capacity_error(fresh.profiles, requested)
        if error:
            error_holder.append(error)
            return False
        profiles = dict(fresh.profiles)
        profiles[requested] = capture_profile(fresh)
        fresh.profiles = sanitize_profiles(profiles)
        fresh.active_profile = requested
        return True

    if not _update_cli_config(save_fresh):
        if error_holder:
            _print(error_holder[0])
        return 1
    if as_json:
        _print_json({"ok": True, "message": f"Profile saved: {requested}"})
    else:
        _print(f"Profile saved in config: {requested}")
    return 0


def _delete_profile_cli(config: Config, name: str, as_json: bool = False) -> int:
    requested = clean_profile_name(name)
    if not requested:
        _print("Profile name must be 1-40 printable characters.")
        return 1
    if requested not in config.profiles:
        _print(f"Profile not found: {requested}")
        return 1
    result = _send_control("delete_profile", name=requested)
    if result is not None:
        if not result.get("ok"):
            _print(str(result.get("message") or "Profile not found"))
            return 1
        if as_json:
            _print_json(result)
        else:
            _print(str(result.get("message") or f"Profile deleted: {requested}"))
        return 0

    def remove_fresh(fresh: Config) -> bool:
        if requested not in fresh.profiles:
            return False
        fresh.profiles.pop(requested, None)
        if fresh.active_profile == requested:
            fresh.active_profile = ""
        return True

    if not _update_cli_config(remove_fresh):
        _print(f"Profile not found: {requested}")
        return 1
    if as_json:
        _print_json({"ok": True, "message": f"Profile deleted: {requested}"})
    else:
        _print(f"Profile deleted from config: {requested}")
    return 0


def _next_profile_cli(config: Config, as_json: bool = False) -> int:
    from .profiles import apply_profile as apply_values

    if instance_running():
        result, state = _send_tracked_control("next_profile")
        if state == "failed":
            _print("Could not write to the MechKeys control folder; profile not changed.")
            return 1
        if state == "in_flight":
            _print("Profile change is still running; run --status to confirm.")
            return 1
        if state == "queued":
            _print(
                "Profile change queued; MechKeys is busy. It will apply "
                "exactly once. Run --status to confirm."
            )
            return 0
        if result is None or result.get("ok") is False:
            _print(
                str(
                    (result or {}).get("message")
                    or "Could not apply the next profile"
                )
            )
            return 1
        if as_json:
            _print_json(result)
        else:
            _print(str(result.get("message") or "Next profile"))
        return 0

    target = next_profile_name(config.profiles, config.active_profile)
    if not target:
        _print("No profiles saved.")
        return 1
    profile = config.profiles[target]

    def apply_fresh(fresh: Config) -> bool:
        current = fresh.profiles.get(target, profile)
        library = _pack_library()
        previous = (fresh.sound_pack, fresh.sounds_dir)
        if not apply_values(fresh, current):
            return False
        if (
            (fresh.sound_pack, fresh.sounds_dir) != previous
            and fresh.sound_pack
            and library.find(fresh.sound_pack) is None
        ):
            _print(
                f"Profile {target!r} references missing pack "
                f"{fresh.sound_pack!r}; the current pack was kept."
            )
            fresh.sound_pack, fresh.sounds_dir = previous
        fresh.active_profile = target
        return True

    if not _update_cli_config(apply_fresh):
        return 1
    if as_json:
        _print_json({"ok": True, "message": f"Profile applied: {target}"})
    else:
        _print(f"Profile applied in config: {target}")
    return 0


def _create_pack_cli(args: argparse.Namespace) -> int:
    from .pack_creator import create_pack_scaffold

    try:
        folder = create_pack_scaffold(
            Path(args.create_pack),
            name=args.name or "",
            pack_id=args.pack_id or "",
            author=args.author or "",
            license=args.license or "",
            brand=args.brand or "Custom",
            description=args.description or "",
            force=bool(args.force),
        )
    except Exception as exc:
        _print(f"Could not create pack: {exc}")
        return 1
    if args.json:
        _print_json({"ok": True, "folder": str(folder)})
    else:
        _print(f"Pack scaffold created: {folder}")
        _print("Add audio files, then run:")
        _print(f'  mechkeys --validate-pack "{folder}"')
    return 0


def _benchmark_cli(config: Config, seconds: float, as_json: bool = False) -> int:
    from .benchmark import (
        benchmark_engine,
        benchmark_pack,
        benchmark_report,
    )

    library = _pack_library()
    pack = library.resolve(config)
    if pack is None:
        _print("No usable sound pack was found.")
        return 1
    try:
        pack_result = benchmark_pack(pack.folder)
    except Exception as exc:
        _print(f"Could not benchmark pack: {exc}")
        return 1
    live_result = None
    live_skip_reason = ""
    if config.audio_exclusive and instance_running():
        live_skip_reason = (
            "WASAPI exclusive mode is enabled and MechKeys is running; close "
            "the tray app or disable exclusive mode for a live benchmark."
        )
    else:
        engine = AudioEngine(
            pack.folder,
            volume=config.volume,
            random_pitch=config.random_pitch,
            output_device=config.output_device,
            pack_info=pack,
            exclusive=config.audio_exclusive,
            blocksize=config.audio_buffer or 0,
            sample_rate=config.audio_sample_rate,
            stereo_variation=config.stereo_variation,
        )
        engine.set_loudness_match(config.loudness_match)
        try:
            engine.start()
            if engine.describe().get("stream_active"):
                live_result = benchmark_engine(
                    engine,
                    seconds=seconds,
                    play=lambda: engine.play("regular", "KeyA"),
                )
        except Exception as exc:
            log.debug("Live benchmark unavailable: %s", exc)
            live_skip_reason = (
                f"WASAPI exclusive mode could not open the output device: {exc}"
                if config.audio_exclusive
                else f"Live audio was unavailable: {exc}"
            )
        finally:
            try:
                engine.stop()
            except Exception:
                pass
        if live_result is None and not live_skip_reason:
            live_skip_reason = (
                "WASAPI exclusive mode did not open an output stream."
                if config.audio_exclusive
                else "No live audio stream was available."
            )
    report = {
        "pack": pack_result,
        "live": live_result,
        "live_skipped_reason": live_skip_reason,
    }
    if as_json:
        _print_json(report)
    else:
        _print(benchmark_report(pack_result, live_result))
        if live_skip_reason:
            _print(live_skip_reason)
    return 0



def cli(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if "--input-worker" in raw_args:
        from .windows_input import run_input_worker, worker_authorized

        if not worker_authorized():
            _print("MechKeys input worker is internal; refusing raw output.")
            return 2
        return run_input_worker()
    args = build_parser().parse_args(argv)
    try:
        setup_logging(args.debug)
    except Exception as exc:
        show_message(
            "MechKeys could not start its log file.\n\n"
            f"{exc}\n\n"
            "The data or log folder is not writable. Check the folder "
            "permissions, free disk space, or move portable mode to a "
            "writable location.",
            title=f"{APP_NAME} - startup error",
            error=True,
        )
        return 1
    enable_dpi_awareness()
    install_exception_hooks()
    try:
        config = load_config()
    except Exception as exc:
        log.exception("Could not load the configuration")
        try:
            location = str(config_path())
        except Exception:
            location = "(could not resolve the data folder)"
        try:
            log_location = str(log_file_path())
        except Exception:
            log_location = "(could not resolve the log folder)"
        show_message(
            "MechKeys could not read or create its configuration.\n\n"
            f"{exc}\n\n"
            f"Config location: {location}\n"
            f"Log: {log_location}",
            title=f"{APP_NAME} - configuration error",
            error=True,
        )
        return 1
    tracing.init_from_environment()

    if args.export_diagnostics is not None:
        from .diagnostics import export_diagnostics

        library = _pack_library()
        active = library.resolve(config)
        doctor_text = _capture_output(_doctor, config)
        packs_text = _capture_output(_list_packs, config)
        try:
            target = export_diagnostics(
                args.export_diagnostics or None,
                config,
                version=__version__,
                config_path=config_path(),
                log_path=log_file_path(),
                doctor_text=doctor_text,
                packs_text=packs_text,
                active_pack=active.id if active else "",
            )
        except Exception as exc:
            _print(f"Could not write diagnostics: {exc}")
            return 1
        if args.json:
            _print_json(
                {
                    "ok": True,
                    "path": str(target),
                    "privacy": (
                        "Home paths and the OS username are redacted; device, "
                        "app, pack and profile names remain."
                    ),
                }
            )
        else:
            _print(f"Diagnostics written to {target}")
            _print(
                "Home paths and the OS username are redacted; device, app, "
                "pack and profile names remain. Review the bundle before sharing."
            )
        return 0

    if args.validate:
        return _validate_config(config, args.json)

    if args.validate_pack:
        return _validate_pack_source(Path(args.validate_pack), args.json)

    if args.list_inputs:
        return _list_input_devices(args.json)

    if args.status:
        result = _send_control("status")
        data = (result or {}).get("data") if result and result.get("ok") else None
        if not isinstance(data, dict):
            data = _config_status(config)
        else:
            data["running"] = True
        if args.json:
            _print_json(data)
        else:
            _print(f"MechKeys {data.get('version', __version__)}")
            _print(f"Running: {'yes' if data.get('running') else 'no'}")
            if data.get("state") == "NOT RUNNING":
                _print("Sounds: not running")
            else:
                active = data.get("sounds_active", data.get("enabled"))
                _print(f"Sounds: {'ON' if active else 'OFF'}")
            state = data.get("state")
            if state and state not in ("ON", "OFF", "NOT RUNNING"):
                _print(f"State: {state}")
            if (
                data.get("running")
                and data.get("sounds_enabled")
                and not data.get("output_active")
            ):
                _print("Output: no active audio stream")
            input_info = data.get("input") or {}
            if input_info:
                label = input_info.get("backend") or "unknown"
                running = "running" if input_info.get("running") else "not running"
                _print(f"Input: {label} ({running})")
            if data.get("paused"):
                _print(f"Paused until: {data.get('pause_until')}")
            quiet = data.get("quiet_hours") or {}
            if quiet.get("active"):
                _print(
                    f"Quiet hours active: {quiet.get('start')}-{quiet.get('end')}"
                )
            _print(f"Volume: {round(float(data.get('volume', 0.0)) * 100)}%")
            _print(f"Pack: {data.get('pack_name') or data.get('pack') or '(unknown)'}")
            if data.get("profile"):
                _print(f"Profile: {data.get('profile')}")
            if data.get("process_mute"):
                name = data.get("process_name") or "an app"
                _print(f"Auto-muted: {name}")
            if data.get("mic_mute"):
                _print("Microphone in use: muted")
            if data.get("trace_enabled"):
                _print(f"Trace: {data.get('trace_path') or 'enabled'}")
            if data.get("device"):
                _print(f"Device: {data.get('device')}")
            if data.get("latency_ms") is not None:
                _print(f"Latency: {data.get('latency_ms')} ms")
        return 0

    if args.list_profiles:
        return _list_profiles(config, args.json)

    if args.profile:
        return _apply_profile_cli(config, args.profile, args.json)
    if args.save_profile:
        return _save_profile_cli(config, args.save_profile, args.json)

    if args.delete_profile:
        return _delete_profile_cli(config, args.delete_profile, args.json)

    if args.next_profile:
        return _next_profile_cli(config, args.json)

    if args.create_pack:
        return _create_pack_cli(args)

    if args.benchmark is not None:
        return _benchmark_cli(config, args.benchmark, args.json)

    if args.check_updates:
        try:
            webbrowser.open(RELEASES_URL)
        except Exception:
            log.debug("Could not open the releases page", exc_info=True)
        if args.json:
            _print_json({"ok": True, "url": RELEASES_URL})
        else:
            _print(f"Releases: {RELEASES_URL}")
        return 0

    if args.toggle or args.mute or args.unmute or args.resume or args.pause is not None:
        if args.mute:
            result = _send_control("set_enabled", enabled=False)
            if result is not None and not result.get("ok"):
                _print(str(result.get("message") or "Could not mute sounds"))
                return 1
            if result is None and not _update_cli_config(
                lambda fresh: setattr(fresh, "enabled", False)
            ):
                return 1
            message = "Sounds off"
        elif args.unmute:
            result = _send_control("set_enabled", enabled=True)
            if result is not None and not result.get("ok"):
                _print(str(result.get("message") or "Could not unmute sounds"))
                return 1
            if result is None and not _update_cli_config(
                lambda fresh: (
                    setattr(fresh, "enabled", True),
                    setattr(fresh, "pause_until", ""),
                )
            ):
                return 1
            message = "Sounds on"
        elif args.resume:
            result = _send_control("resume")
            if result is not None and not result.get("ok"):
                _print(str(result.get("message") or "Could not resume sounds"))
                return 1
            if result is None and not _update_cli_config(
                lambda fresh: (
                    setattr(fresh, "enabled", True),
                    setattr(fresh, "pause_until", ""),
                )
            ):
                return 1
            message = "Sounds resumed"
        elif args.pause is not None:
            minutes = float(args.pause)
            if not math.isfinite(minutes):
                _print("Pause duration must be a finite number of minutes.")
                return 1
            if minutes <= 0:
                result = _send_control("resume")
                if result is not None and not result.get("ok"):
                    _print(str(result.get("message") or "Could not resume sounds"))
                    return 1
                if result is None and not _update_cli_config(
                    lambda fresh: (
                        setattr(fresh, "enabled", True),
                        setattr(fresh, "pause_until", ""),
                    )
                ):
                    return 1
                message = "Sounds resumed"
            else:
                result = _send_control("pause", minutes=minutes)
                if result is not None and not result.get("ok"):
                    _print(str(result.get("message") or "Could not pause sounds"))
                    return 1
                if result is None:
                    try:
                        pause_value = pause_until_iso(minutes)
                    except ValueError:
                        _print("Pause duration is too large.")
                        return 1

                    def apply_pause(fresh: Config) -> None:
                        fresh.enabled = True
                        fresh.pause_until = pause_value

                    if not _update_cli_config(apply_pause):
                        return 1
                message = f"Paused for {minutes:g} minutes"
        else:
            # A toggle cannot be replayed safely. Read the current state and
            # send an explicit target; if the app is busy, ask what happened
            # instead of flipping the config a second time (TRUTH-003).
            if not instance_running():
                result = None

                def apply_toggle(fresh: Config) -> None:
                    fresh.enabled = not fresh.enabled

                if not _update_cli_config(apply_toggle):
                    return 1
                message = "Sounds toggled in config (app not running)"
            else:
                status = _send_control("status", timeout=1.0)
                data = (
                    status.get("data")
                    if isinstance(status, dict) and status.get("ok")
                    else None
                )
                if not isinstance(data, dict):
                    _print(
                        "MechKeys is running but did not answer; run --status "
                        "before retrying."
                    )
                    return 1
                quiet = bool((data.get("quiet_hours") or {}).get("active"))
                audible_override = (
                    bool(data.get("paused"))
                    or quiet
                    or bool(data.get("process_mute"))
                    or bool(data.get("mic_mute"))
                )
                target = True if audible_override else not bool(data.get("enabled"))
                result, state = _send_tracked_control("toggle", enabled=target)
                if state == "failed":
                    _print("Could not write to the MechKeys control folder; sounds not toggled.")
                    return 1
                if state == "in_flight":
                    _print(
                        "The toggle is still running; run --status to confirm "
                        "the final state."
                    )
                    return 1
                if state == "queued":
                    _print(
                        "Toggle queued; MechKeys is busy. It will apply exactly "
                        "once. Run --status to confirm."
                    )
                    return 0
                if result is None or result.get("ok") is False:
                    _print(
                        str(
                            (result or {}).get("message")
                            or "Could not toggle sounds"
                        )
                    )
                    return 1
                message = "Sounds toggled"
        if args.json:
            _print_json(
                {
                    "ok": result is not None,
                    "message": message,
                    "data": (result or {}).get("data"),
                }
            )
        else:
            _print(message)
        return 0

    if args.set_volume is not None:
        raw_volume = float(args.set_volume)
        if not math.isfinite(raw_volume):
            _print("Volume must be a finite number between 0 and 1.")
            return 1
        value = min(1.0, max(0.0, raw_volume))
        result = _send_control("set_volume", volume=value)
        if result is not None and not result.get("ok"):
            _print(str(result.get("message") or "Could not set volume"))
            return 1
        if result is None and not _update_cli_config(
            lambda fresh: (
                setattr(fresh, "volume", value),
                setattr(fresh, "active_profile", ""),
            )
        ):
            return 1
        if args.json:
            _print_json(
                {
                    "ok": result is not None,
                    "volume": value,
                    "data": (result or {}).get("data"),
                }
            )
        else:
            _print(f"Volume set to {round(value * 100)}%")
        return 0

    if args.random_pack or args.next_pack or args.prev_pack:
        action = (
            "random_pack"
            if args.random_pack
            else ("next_pack" if args.next_pack else "previous_pack")
        )
        if instance_running():
            result, state = _send_tracked_control(action)
            if state == "failed":
                _print("Could not write to the MechKeys control folder; pack not changed.")
                return 1
            if state == "in_flight":
                _print(
                    f"{action.replace('_', ' ').title()} is still running; "
                    "run --status to confirm."
                )
                return 1
            if state == "queued":
                _print(
                    f"{action.replace('_', ' ').title()} queued; MechKeys is "
                    "busy. It will apply exactly once. Run --status to confirm."
                )
                return 0
            if result is None or result.get("ok") is False:
                _print(
                    str(
                        (result or {}).get("message")
                        or "Could not change the sound pack"
                    )
                )
                return 1
        else:
            result = None
            library = _pack_library()
            packs = library.packs
            if not packs:
                _print("No sound packs are available.")
                return 1
            active = library.resolve(config)
            if action == "random_pack":
                choices = [
                    pack
                    for pack in packs
                    if active is None or pack.id != active.id
                ] or packs
                target = random.choice(choices)
            else:
                try:
                    index = next(
                        i for i, pack in enumerate(packs)
                        if active is not None and pack.id == active.id
                    )
                except StopIteration:
                    index = 0
                target = packs[
                    (index + (1 if action == "next_pack" else -1)) % len(packs)
                ]

            def select_pack(fresh: Config, target_id: str = target.id) -> None:
                fresh.sound_pack = target_id
                fresh.sounds_dir = ""
                fresh.active_profile = ""

            if not _update_cli_config(select_pack):
                return 1
            result = {"message": f"Selected {target.id} in config (app not running)"}
        if args.json:
            _print_json({"ok": True, "message": result.get("message"), "data": result.get("data")})
        else:
            _print(str(result.get("message") or "Sound pack changed"))
        return 0

    if args.favorite is not None:
        pack_id = args.favorite.strip()
        if not pack_id:
            active = _pack_library().resolve(config)
            pack_id = active.id if active else ""
        if not pack_id:
            _print("No active sound pack to favorite.")
            return 1
        result = None
        if instance_running():
            result, state = _send_tracked_control("favorite", pack=pack_id)
            if state == "failed":
                _print("Could not write to the MechKeys control folder; favorite not changed.")
                return 1
            if state == "in_flight":
                _print("The favorite update is still running; run --status to confirm.")
                return 1
            if state == "queued":
                _print(
                    "Favorite update queued; MechKeys is busy. It will apply "
                    "exactly once. Run --status to confirm."
                )
                return 0
            if result is None or result.get("ok") is False:
                _print(
                    str(
                        (result or {}).get("message")
                        or "Could not update favorites"
                    )
                )
                return 1
        else:
            library = _pack_library()
            if library.find(pack_id) is None:
                _print(f"Sound pack not found: {pack_id!r}")
                return 1

            def toggle(fresh: Config) -> None:
                favorites = [
                    item for item in fresh.favorite_packs if item != pack_id
                ]
                if len(favorites) == len(fresh.favorite_packs):
                    favorites.insert(0, pack_id)
                fresh.favorite_packs = favorites

            if not _update_cli_config(toggle):
                return 1
            result = {"message": f"Toggled favorite for {pack_id} in config"}
        if args.json:
            _print_json({"ok": True, "message": result.get("message")})
        else:
            _print(str(result.get("message") or "Favorites updated"))
        return 0

    if args.reset_config:
        if not args.yes:
            _print("Refusing to reset config without --yes.")
            return 1
        result = _send_control("reset_config")
        if result is not None and not result.get("ok"):
            _print(str(result.get("message") or "Could not reset configuration"))
            return 1
        if result is None:
            backup = backup_config()
            if backup is not None:
                _print(f"Previous config backed up to {backup}")
            if not _save_cli_config(Config()):
                return 1
        if args.json:
            _print_json({"ok": result is not None, "data": (result or {}).get("data")})
        else:
            _print("Configuration reset to defaults.")
        return 0

    if args.write_icon:
        try:
            icons = ensure_icons(data_dir(create=True))
        except Exception as exc:
            _print(f"Could not write the tray icon: {exc}")
            return 1
        _print(str(icons.shortcut_icon))
        return 0

    if args.install_startup:
        try:
            icons = ensure_icons(data_dir(create=True))
            path = enable_startup(icons.shortcut_icon)
        except Exception as exc:
            _print(f"Could not create the startup entry: {exc}")
            return 1
        _print(f"Startup entry created: {path}")
        return 0

    if args.uninstall_startup:
        try:
            disable_startup()
        except Exception as exc:
            _print(f"Could not remove the startup entry: {exc}")
            return 1
        _print("Startup entry removed.")
        return 0

    if args.install_shortcut:
        try:
            icons = ensure_icons(data_dir(create=True))
            path = create_start_menu_shortcut(icons.shortcut_icon)
        except Exception as exc:
            _print(f"Could not create the application shortcut: {exc}")
            return 1
        _print(f"Application shortcut created: {path}")
        return 0

    if args.uninstall_shortcut:
        try:
            remove_start_menu_shortcut()
        except Exception as exc:
            _print(f"Could not remove the application shortcut: {exc}")
            return 1
        _print("Application shortcut removed.")
        return 0

    if args.settings:
        result = _send_control("open_settings", timeout=0.5)
        if result is not None and result.get("ok"):
            _print("MechKeys is already running; opened its settings window.")
            return 0
        if instance_running():
            _print(
                "MechKeys is running but did not answer in time. Use the tray "
                "icon to open Settings; refusing to start a second audio engine."
            )
            return 1
        try:
            app = MechKeysApp(config)
        except Exception as exc:
            log.exception("Could not create the settings app")
            show_message(
                f"MechKeys could not open Settings.\n\n{exc}\n\n"
                f"Log: {_log_location_text()}",
                title=f"{APP_NAME} - error",
                error=True,
            )
            return 1
        started = False
        try:
            try:
                app.audio.start()
                started = True
            except Exception:
                log.exception("Could not start audio while opening settings")
            app.open_settings(wait=True)
        finally:
            if started:
                try:
                    app.audio.stop()
                except Exception:
                    pass
        return 0

    if args.manage_packs:
        result = _send_control("open_packs", timeout=0.5)
        if result is not None and result.get("ok"):
            _print("MechKeys is already running; opened its sound pack manager.")
            return 0
        if instance_running():
            _print(
                "MechKeys is running but did not answer in time. Use the tray "
                "icon to open the Pack Manager; refusing to start a second "
                "audio engine."
            )
            return 1
        try:
            app = MechKeysApp(config)
        except Exception as exc:
            log.exception("Could not create the pack manager app")
            show_message(
                f"MechKeys could not open the Pack Manager.\n\n{exc}\n\n"
                f"Log: {_log_location_text()}",
                title=f"{APP_NAME} - error",
                error=True,
            )
            return 1
        started = False
        try:
            try:
                app.audio.start()
                started = True
            except Exception:
                log.exception("Could not start audio while opening pack manager")
            app.open_pack_manager(wait=True)
        finally:
            if started:
                try:
                    app.audio.stop()
                except Exception:
                    pass
        return 0

    if args.import_pack:
        return _import_pack_cli(config, args)

    if args.list_packs:
        return _list_packs(config, args.json)

    if args.pack_info is not None:
        return _pack_info(config, args.pack_info or None, args.json)

    if args.set_pack:
        library = _pack_library()
        pack = library.find(args.set_pack)
        if pack is None:
            _print(f"Sound pack not found: {args.set_pack!r}")
            _list_packs(config)
            return 1
        result = _send_control("set_pack", pack=pack.id)
        if result is not None and result.get("ok"):
            pending = bool(
                result.get("pending")
                or (result.get("data") or {}).get("pending")
            )
            if pending:
                _print(
                    f"Sound pack set to {pack.name} ({pack.id}); "
                    "the app is loading it."
                )
            else:
                _print(f"Sound pack set to {pack.name} ({pack.id})")
            return 0
        def select_pack(fresh: Config) -> None:
            fresh.sound_pack = pack.id
            fresh.sounds_dir = ""
            fresh.active_profile = ""

        if not _update_cli_config(select_pack):
            return 1
        _print(f"Sound pack set to {pack.name} ({pack.id}) in {config_path()}")
        return 0

    if args.preview_pack:
        return _preview_pack(config, args.preview_pack)

    if args.pack:
        config.sound_pack = args.pack
        config.sounds_dir = ""

    if args.doctor:
        return _doctor(config, args.json)

    if args.test_sound:
        volume = args.volume
        if volume is not None:
            if not math.isfinite(volume):
                _print("Volume must be a finite number between 0 and 1.")
                return 1
            volume = min(1.0, max(0.0, volume))
        return _test_sound(config, args.sample, volume, args.pack, args.key)

    if not acquire_single_instance():
        forwarded = None
        if args.pack:
            forwarded = _send_control("set_pack", pack=args.pack)
        if forwarded is None or not forwarded.get("ok"):
            forwarded = _send_control("open_settings")
        if forwarded is None:
            show_message(
                "MechKeys is already running.\n\n"
                "Use the tray icon to mute/unmute, or CLI commands such as "
                "--status / --toggle / --set-volume.",
                title=APP_NAME,
            )
        elif args.pack:
            _print(
                f"MechKeys is already running; requested pack {args.pack!r}."
            )
        else:
            _print("MechKeys is already running; opened its settings window.")
        return 0

    try:
        app = MechKeysApp(config)
        return app.run()
    except Exception as exc:
        log.exception("Unhandled startup error")
        show_message(
            f"MechKeys failed to start.\n\n{exc}\n\nSee the log for details:\n{log_file_path()}",
            title=f"{APP_NAME} - error",
            error=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(cli())
