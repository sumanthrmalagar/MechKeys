"""Windows Raw Input capture and the keyboard-only worker process.

The UI process starts a small helper process that owns a Raw Input window. A
separate process is necessary because Windows allows only one Raw Input target
window per device class per process; the UI toolkit may claim that slot. The
worker streams one line per keyboard event over stdout and exits when its stdin
lifeline closes.

Mouse input is intentionally not registered here. MechKeys' mouse feature is
independent and stays opt-in; this module only replaces the Windows keyboard
hook.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, unquote

from . import tracing
from .hook import HookSettings, KeyRouter

log = logging.getLogger(__name__)

WORKER_ARG = "--input-worker"
WORKER_ENV = "MECHKEYS_INPUT_WORKER"
CREATE_NO_WINDOW = 0x08000000
MAX_RESTARTS = 5
HEALTHY_UPTIME_SECONDS = 30.0
RESTART_MAX_SECONDS = 8.0
# A make event older than this is treated as a new press. Windows sends repeat
# make events continuously while a key is held, so a gap this large means the
# key-up was missed (for example on the secure desktop).
REPEAT_STALE_SECONDS = 2.0
# If no keyboard event arrives for this long, drop remembered modifiers. A
# key-up lost to the secure desktop/elevated window would otherwise leave
# Ctrl/Alt/Shift "held" until the app restarts.
MODIFIER_STALE_SECONDS = 300.0

# Raw Input keyboard flags.
RI_KEY_MAKE = 0x00
RI_KEY_BREAK = 0x01
RI_KEY_E0 = 0x02
RI_KEY_E1 = 0x04
RI_KEY_TERMSRV_SET_LED = 0x08
RI_KEY_TERMSRV_SHADOW = 0x10

RIM_TYPEKEYBOARD = 1
RIDEV_INPUTSINK = 0x00000100
WM_INPUT = 0x00FF
WM_QUIT = 0x0012

# Virtual-key values that are not consistently exported by ctypes.
_VK = {
    "BACK": 0x08,
    "TAB": 0x09,
    "RETURN": 0x0D,
    "PAUSE": 0x13,
    "CAPITAL": 0x14,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PRIOR": 0x21,
    "NEXT": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "LWIN": 0x5B,
    "RWIN": 0x5C,
    "APPS": 0x5D,
    "MULTIPLY": 0x6A,
    "ADD": 0x6B,
    "SUBTRACT": 0x6D,
    "DECIMAL": 0x6E,
    "DIVIDE": 0x6F,
    "NUMLOCK": 0x90,
    "SCROLL": 0x91,
    "OEM_MINUS": 0xBD,
    "OEM_PLUS": 0xBB,
    "OEM_COMMA": 0xBC,
    "OEM_PERIOD": 0xBE,
    "OEM_1": 0xBA,
    "OEM_2": 0xBF,
    "OEM_3": 0xC0,
    "OEM_4": 0xDB,
    "OEM_5": 0xDC,
    "OEM_6": 0xDD,
    "OEM_7": 0xDE,
    "OEM_102": 0xE2,
}

_MODIFIER_CODES = {
    "ControlLeft": "ctrl",
    "ControlRight": "ctrl",
    "ShiftLeft": "shift",
    "ShiftRight": "shift",
    "AltLeft": "alt",
    "AltRight": "alt",
    "MetaLeft": "win",
    "MetaRight": "win",
}

_HOTKEY_NAMES = {
    "Space": "space",
    "Enter": "enter",
    "NumpadEnter": "enter",
    "Backspace": "backspace",
    "Tab": "tab",
    "Delete": "delete",
    "Insert": "insert",
    "Home": "home",
    "End": "end",
    "PageUp": "page_up",
    "PageDown": "page_down",
    "ArrowUp": "up",
    "ArrowDown": "down",
    "ArrowLeft": "left",
    "ArrowRight": "right",
    "Escape": "esc",
    "Pause": "pause",
    "PrintScreen": "print_screen",
    "ScrollLock": "scroll_lock",
    "NumLock": "num_lock",
    "CapsLock": "caps_lock",
    "ContextMenu": "menu",
}

_MEDIA_PREFIXES = (
    "AudioVolume",
    "Media",
    "Browser",
    "Launch",
)


def hotkey_key_for_code(code: str) -> str | None:
    """Map a W3C key code to the name used by ``parse_hotkey``."""
    if code in _HOTKEY_NAMES:
        return _HOTKEY_NAMES[code]
    if len(code) == 4 and code.startswith("Key") and code[3].isalpha():
        return code[3].lower()
    if len(code) == 6 and code.startswith("Digit") and code[5].isdigit():
        return code[5]
    if code.startswith("F") and code[1:].isdigit():
        return code.lower()
    return None


def modifier_for_code(code: str) -> str | None:
    return _MODIFIER_CODES.get(code)


def classify_code(code: str) -> str | None:
    """Return the sound category for a W3C key code."""
    if code in {
        "Space",
        "Enter",
        "NumpadEnter",
        "Backspace",
        "Tab",
        "Delete",
        "Escape",
        "PrintScreen",
        "Pause",
        "ContextMenu",
        "CapsLock",
        "NumLock",
        "ScrollLock",
    }:
        return {
            "Space": "space",
            "Enter": "enter",
            "NumpadEnter": "enter",
            "Backspace": "backspace",
            "Tab": "tab",
            "Delete": "delete",
            "Escape": "esc",
            "PrintScreen": "print_screen",
            "Pause": "pause",
            "ContextMenu": "menu",
            "CapsLock": "lock",
            "NumLock": "lock",
            "ScrollLock": "lock",
        }[code]
    if code in _MODIFIER_CODES:
        return _MODIFIER_CODES[code]
    if code.startswith("Arrow"):
        return "arrow"
    if code in {"Home", "End", "PageUp", "PageDown", "Insert"}:
        return "nav"
    if code.startswith("F") and code[1:].isdigit():
        return "function"
    if code.startswith("VK"):
        return "regular"
    if code.startswith("Numpad"):
        return "numpad"
    if code.startswith(_MEDIA_PREFIXES):
        return "media"
    if (
        code.startswith("Key")
        and len(code) == 4
        and code[3].isalpha()
    ) or (
        code.startswith("Digit")
        and len(code) == 6
        and code[5].isdigit()
    ):
        return "regular"
    if code in {
        "Semicolon",
        "Equal",
        "Comma",
        "Minus",
        "Period",
        "Slash",
        "Backquote",
        "BracketLeft",
        "Backslash",
        "BracketRight",
        "Quote",
        "IntlBackslash",
        "IntlRo",
        "IntlYen",
    }:
        return "regular"
    return None


def map_vk_to_code(vk: int, scancode: int, is_e0: bool) -> str | None:
    """Map a Raw Input virtual key to a W3C key code."""
    vk = int(vk)
    if 0x41 <= vk <= 0x5A:
        return f"Key{chr(vk)}"
    if 0x30 <= vk <= 0x39:
        return f"Digit{chr(vk)}"
    if 0x60 <= vk <= 0x69:
        return f"Numpad{vk - 0x60}"
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    special = {
        _VK["BACK"]: "Backspace",
        _VK["TAB"]: "Tab",
        _VK["RETURN"]: "NumpadEnter" if is_e0 else "Enter",
        _VK["PAUSE"]: "Pause",
        _VK["CAPITAL"]: "CapsLock",
        _VK["ESCAPE"]: "Escape",
        _VK["SPACE"]: "Space",
        _VK["PRIOR"]: "PageUp",
        _VK["NEXT"]: "PageDown",
        _VK["END"]: "End",
        _VK["HOME"]: "Home",
        _VK["LEFT"]: "ArrowLeft",
        _VK["UP"]: "ArrowUp",
        _VK["RIGHT"]: "ArrowRight",
        _VK["DOWN"]: "ArrowDown",
        _VK["INSERT"]: "Insert",
        _VK["DELETE"]: "Delete",
        _VK["LWIN"]: "MetaLeft",
        _VK["RWIN"]: "MetaRight",
        _VK["APPS"]: "ContextMenu",
        _VK["MULTIPLY"]: "NumpadMultiply",
        _VK["ADD"]: "NumpadAdd",
        _VK["SUBTRACT"]: "NumpadSubtract",
        _VK["DECIMAL"]: "NumpadDecimal",
        _VK["DIVIDE"]: "NumpadDivide",
        _VK["NUMLOCK"]: "NumLock",
        _VK["SCROLL"]: "ScrollLock",
        _VK["OEM_MINUS"]: "Minus",
        _VK["OEM_PLUS"]: "Equal",
        _VK["OEM_COMMA"]: "Comma",
        _VK["OEM_PERIOD"]: "Period",
        _VK["OEM_1"]: "Semicolon",
        _VK["OEM_2"]: "Slash",
        _VK["OEM_3"]: "Backquote",
        _VK["OEM_4"]: "BracketLeft",
        _VK["OEM_5"]: "Backslash",
        _VK["OEM_6"]: "BracketRight",
        _VK["OEM_7"]: "Quote",
        _VK["OEM_102"]: "IntlBackslash",
        0x2C: "PrintScreen",
        0xA6: "BrowserBack",
        0xA7: "BrowserForward",
        0xA8: "BrowserRefresh",
        0xA9: "BrowserStop",
        0xAA: "BrowserSearch",
        0xAB: "BrowserFavorites",
        0xAC: "BrowserHome",
        0xAD: "AudioVolumeMute",
        0xAE: "AudioVolumeDown",
        0xAF: "AudioVolumeUp",
        0xB0: "MediaTrackNext",
        0xB1: "MediaTrackPrevious",
        0xB2: "MediaStop",
        0xB3: "MediaPlayPause",
        0xB4: "LaunchMail",
        0xB5: "LaunchMediaPlayer",
        0xB6: "LaunchApp1",
        0xB7: "LaunchApp2",
    }
    if vk in special:
        return special[vk]
    if vk in {0xA0, 0xA1}:
        return "ShiftRight" if vk == 0xA1 or scancode == 0x36 else "ShiftLeft"
    if vk in {0xA2, 0xA3}:
        return "ControlRight" if vk == 0xA3 or is_e0 else "ControlLeft"
    if vk in {0xA4, 0xA5}:
        return "AltRight" if vk == 0xA5 or is_e0 else "AltLeft"
    if vk in {0x10}:
        return "ShiftRight" if scancode == 0x36 else "ShiftLeft"
    if vk == 0x11:
        return "ControlRight" if is_e0 else "ControlLeft"
    if vk == 0x12:
        return "AltRight" if is_e0 else "AltLeft"
    # Match the old hook's behaviour for less common layout keys: still make a
    # click, using an opaque physical-key code that falls back to "regular".
    if 0x01 <= vk <= 0xFE and vk != 0xE7:  # VK_PACKET is Unicode input
        return f"VK{vk:02X}"
    return None


def encode_device(device: str) -> str:
    return quote(device or "-", safe="")


def decode_device(value: str) -> str:
    return unquote(value or "-") or "-"


@dataclass(frozen=True)
class RawKeyEvent:
    device: str
    code: str
    action: str  # down | repeat | up


def parse_worker_line(line: str) -> RawKeyEvent | None:
    parts = line.rstrip("\r\n").split("\t")
    if len(parts) != 4 or parts[0] != "K":
        return None
    device = decode_device(parts[1])
    code = parts[2]
    action = parts[3]
    if not code or action not in {"down", "repeat", "up"}:
        return None
    return RawKeyEvent(device=device, code=code, action=action)


def device_allowed(
    device: str, allow: tuple[str, ...], exclude: tuple[str, ...]
) -> bool:
    """Case-insensitive substring filtering; exclusion wins.

    An unresolved device (``-``) fails open, so a lookup failure never makes
    the keyboard silent.
    """
    if not device or device == "-":
        return True
    haystack = device.casefold()
    excluded = [item.strip().casefold() for item in exclude if item.strip()]
    if any(item in haystack for item in excluded):
        return False
    allowed = [item.strip().casefold() for item in allow if item.strip()]
    return not allowed or any(item in haystack for item in allowed)


def next_failure_count(failures: int, uptime: float | None) -> int:
    if uptime is not None and uptime >= HEALTHY_UPTIME_SECONDS:
        return 0
    return failures + 1


def worker_action(
    key: Any,
    pressed: set[Any],
    last_make: dict[Any, float],
    now: float,
) -> str:
    """Classify a make event as a fresh press or an OS auto-repeat.

    ``key`` is a ``(device, code)`` tuple in the worker. Tests and older
    callers may pass a bare code string; both are treated as opaque keys.
    """
    previous = last_make.get(key)
    if (
        key in pressed
        and previous is not None
        and now - previous < REPEAT_STALE_SECONDS
    ):
        return "repeat"
    return "down"


def restart_delay(failures: int) -> float:
    if failures <= 0:
        return 1.0
    return min(float(1 << (failures - 1)), RESTART_MAX_SECONDS)


def worker_authorized() -> bool:
    """Whether the worker opt-in variable is set.

    This prevents an accidental raw-key stream from a manual
    ``--input-worker`` launch. It is not a security boundary: a same-user
    process can set the variable (see SECURITY.md scope).
    """
    return os.environ.get(WORKER_ENV) == "1"


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_ARG]
    return [sys.executable, "-m", "mechkeys", WORKER_ARG]


def spawn_worker() -> subprocess.Popen:
    kwargs = {}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = CREATE_NO_WINDOW
    env = dict(os.environ)
    env[WORKER_ENV] = "1"
    return subprocess.Popen(  # type: ignore[call-overload]
        _worker_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
        **kwargs,
    )


class WindowsInputRouter:
    """Raw Input supervisor with a pynput fallback.

    This presents the same small interface as ``hook.KeyRouter`` so the app can
    treat both backends alike.
    """

    def __init__(
        self,
        on_sound: Callable[[str, str | None], None],
        on_toggle: Callable[[], None],
        settings: HookSettings | None = None,
        on_key_up: Callable[[str, str | None], None] | None = None,
        on_action: Callable[[str], None] | None = None,
        on_fallback_failed: Callable[[str], None] | None = None,
    ):
        self._on_sound = on_sound
        self._on_toggle = on_toggle
        self._on_key_up = on_key_up
        self._on_action = on_action
        self._on_fallback_failed = on_fallback_failed
        self._settings = settings or HookSettings()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._child: subprocess.Popen | None = None
        self._fallback: KeyRouter | None = None
        self._using_fallback = False
        # State is keyed by (device, code), not code alone. Two keyboards can
        # press the same physical key without stealing each other's key-up.
        self._modifier_holders: dict[str, set[tuple[str, str]]] = {}
        self._pressed: dict[tuple[str, str], float] = {}
        self._last_play: dict[tuple[str, str], float] = {}
        self._last_repeat_play: dict[tuple[str, str], float] = {}
        self._sounded: dict[tuple[str, str], tuple[str, str | None]] = {}
        self._held: dict[tuple[str, str], str] = {}
        self._last_event_time: float | None = None
        self._restarts = 0
        self._last_error_log = 0.0
        self._lock = threading.RLock()

    @property
    def is_running(self) -> bool:
        with self._lock:
            if self._using_fallback and self._fallback is not None:
                return self._fallback.is_running
            return bool(self._thread and self._thread.is_alive())

    @property
    def using_fallback(self) -> bool:
        return self._using_fallback

    def update_settings(self, settings: HookSettings) -> None:
        old_raw = self._settings.raw_input
        with self._lock:
            self._settings = settings
            if self._using_fallback and self._fallback is not None:
                self._fallback.update_settings(settings)
        if old_raw != settings.raw_input and self.is_running:
            self.stop()
            self.start()

    def start(self) -> None:
        if self.is_running:
            return
        with self._lock:
            self._stop.clear()
            self._using_fallback = False
            self._modifier_holders.clear()
            self._pressed.clear()
            self._last_play.clear()
            self._last_repeat_play.clear()
            self._sounded.clear()
            self._held.clear()
            self._last_event_time = None
            if not self._settings.raw_input or not sys.platform.startswith("win"):
                self._start_fallback_locked()
                return
            self._thread = threading.Thread(
                target=self._supervise,
                name="MechKeysRawInputHost",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        child = self._child
        self._child = None
        if child is not None:
            try:
                if child.stdin is not None:
                    child.stdin.close()
            except Exception:
                pass
            try:
                child.terminate()
            except Exception:
                pass
            try:
                child.wait(timeout=1.0)
            except Exception:
                try:
                    child.kill()
                except Exception:
                    pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
        # Keep an alive supervisor referenced so a quick stop/start cannot
        # create a second worker; it will exit on the stop event.
        if thread is None or not thread.is_alive():
            self._thread = None
        with self._lock:
            fallback = self._fallback
            self._fallback = None
            self._using_fallback = False
            self._release_all()
        if fallback is not None:
            try:
                fallback.stop()
            except Exception:
                pass

    def _start_fallback_locked(self) -> None:
        if self._fallback is not None:
            return
        try:
            fallback = KeyRouter(
                on_sound=self._on_sound,
                on_toggle=self._on_toggle,
                settings=self._settings,
                on_key_up=self._on_key_up,
                on_action=self._on_action,
            )
            fallback.start()
        except Exception:
            # Leave both fields clear so a later start() can retry instead of
            # permanently reporting a running backend that never started.
            log.exception("Fallback keyboard hook could not start")
            self._fallback = None
            self._using_fallback = False
            notifier = self._on_fallback_failed
            if notifier is not None:
                try:
                    notifier(
                        "MechKeys could not start any keyboard listener. "
                        "Restart MechKeys after granting input access."
                    )
                except Exception:
                    log.debug("Fallback failure notifier failed", exc_info=True)
            return
        self._fallback = fallback
        self._using_fallback = True
        if self._settings.raw_input:
            log.warning(
                "Windows Raw Input worker unavailable; using the pynput hook"
            )
        else:
            log.info("Windows Raw Input disabled; using the pynput hook")
        if self._settings.input_allow or self._settings.input_exclude:
            log.warning(
                "Keyboard allow/exclude filters cannot be applied by the "
                "pynput fallback; every keyboard will play sounds"
            )

    def _supervise(self) -> None:
        failures = 0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                child = spawn_worker()
            except Exception:
                log.exception("Could not start the Windows input worker")
                with self._lock:
                    if not self._stop.is_set():
                        self._start_fallback_locked()
                return
            self._child = child
            if self._stop.is_set():
                try:
                    child.terminate()
                except Exception:
                    pass
                return
            log.info("Windows Raw Input worker started (pid %s)", child.pid)
            try:
                if child.stderr is not None:
                    threading.Thread(
                        target=_drain_stderr,
                        args=(child,),
                        name="MechKeysRawInputStderr",
                        daemon=True,
                    ).start()
                self._pump_worker(child)
                exit_code = child.poll()
                if self._stop.is_set():
                    return
                log.warning("Windows Raw Input worker exited (%s)", exit_code)
            except Exception:
                log.exception("Windows Raw Input reader failed")
            finally:
                self._reap(child)
                self._child = None
                self._release_all()
            uptime = time.monotonic() - started
            failures = next_failure_count(failures, uptime)
            if failures >= MAX_RESTARTS:
                with self._lock:
                    if not self._stop.is_set():
                        log.error(
                            "Windows Raw Input failed %d times; falling back",
                            failures,
                        )
                        self._start_fallback_locked()
                return
            delay = restart_delay(failures)
            log.info("Restarting Windows input worker in %.0f s", delay)
            if self._stop.wait(delay):
                return

    def _pump_worker(self, child: subprocess.Popen) -> None:
        assert child.stdout is not None
        for line in child.stdout:
            if self._stop.is_set():
                break
            event = parse_worker_line(line)
            if event is None:
                continue
            tracing.record("worker_recv", None)
            try:
                self._on_event(event)
            except Exception:
                log.exception("Windows Raw Input event failed")

    def _reap(self, child: subprocess.Popen) -> None:
        try:
            if child.stdin is not None:
                child.stdin.close()
        except Exception:
            pass
        try:
            child.terminate()
        except Exception:
            pass
        try:
            child.wait(timeout=1.0)
        except Exception:
            try:
                child.kill()
            except Exception:
                pass

    def _expire_stale_modifiers(self, now: float | None = None) -> None:
        """Forget modifier state after a long event gap (P3-21).

        A key-up can be lost while an elevated window or the secure desktop has
        focus. The next event after a multi-minute silence is far more likely
        to be a fresh chord than a key still physically held, so clear the
        remembered modifiers and let hotkeys work again.
        """
        current = time.monotonic() if now is None else now
        previous = self._last_event_time
        self._last_event_time = current
        if (
            previous is not None
            and current - previous >= MODIFIER_STALE_SECONDS
            and self._modifier_holders
        ):
            log.info("Clearing stale keyboard modifier state after idle")
            self._modifier_holders.clear()

    def _on_event(self, event: RawKeyEvent) -> None:
        self._expire_stale_modifiers()
        code = event.code
        action = event.action
        key = (event.device, code)
        modifier = modifier_for_code(code)
        if action == "up":
            if modifier:
                holders = self._modifier_holders.get(modifier)
                if holders is not None:
                    holders.discard(key)
                    if not holders:
                        self._modifier_holders.pop(modifier, None)
            if key in self._held:
                self._held.pop(key, None)
                self._release_key(key)
            self._pressed.pop(key, None)
            self._last_repeat_play.pop(key, None)
            return

        # The hotkey is detected before the device filter, so Ctrl+Alt+M works
        # from a keyboard the user disabled for playback.
        if action == "down" and modifier is None:
            matched = self._match_hotkey(code)
            if matched is not None:
                log.debug("Hotkey pressed: %s", matched)
                self._dispatch(matched)
                return
        if modifier:
            self._modifier_holders.setdefault(modifier, set()).add(key)
        if not device_allowed(
            event.device,
            self._settings.input_allow,
            self._settings.input_exclude,
        ):
            if action == "down":
                self._held.pop(key, None)
            return
        if action == "repeat":
            if self._settings.hold_repeat and key in self._held:
                now = time.perf_counter()
                interval = max(0.02, float(self._settings.hold_repeat_ms) / 1000.0)
                last = self._last_repeat_play.get(key)
                if last is None or now - last >= interval:
                    self._last_repeat_play[key] = now
                    self._emit_sound(code, event.device)
            return
        self._last_repeat_play.pop(key, None)
        self._held[key] = event.device
        self._emit_sound(code, event.device)

    def _match_hotkey(self, code: str) -> str | None:
        hotkey_key = hotkey_key_for_code(code)
        if hotkey_key is None:
            return None
        modifiers = set(self._modifier_holders)
        for binding in self._settings.bindings:
            required_modifiers, expected = binding.hotkey
            if modifiers == set(required_modifiers) and hotkey_key == expected:
                return binding.action
        if self._settings.hotkey:
            required_modifiers, expected = self._settings.hotkey
            if modifiers == set(required_modifiers) and hotkey_key == expected:
                return "toggle"
        return None

    def _emit_sound(self, code: str, device: str) -> None:
        kind = classify_code(code)
        if kind is None:
            return
        key = (device, code)
        now = time.perf_counter()
        last = self._last_play.get(key)
        if last is not None and (now - last) * 1000.0 < self._settings.min_interval_ms:
            return
        self._last_play[key] = now
        try:
            self._on_sound(kind, code)
        except Exception:
            now = time.perf_counter()
            if now - self._last_error_log > 5.0:
                self._last_error_log = now
                log.exception("Could not play key sound")
        else:
            self._sounded[key] = (kind, code)

    def _release_key(self, key: tuple[str, str]) -> None:
        sounded = self._sounded.pop(key, None)
        if sounded is not None and self._on_key_up is not None:
            try:
                self._on_key_up(sounded[0], sounded[1])
            except Exception:
                log.exception("Could not play key-up sound")

    def _release_all(self) -> None:
        for key in list(self._held):
            self._release_key(key)
        self._held.clear()
        self._sounded.clear()
        self._modifier_holders.clear()
        self._pressed.clear()
        self._last_play.clear()
        self._last_repeat_play.clear()
        self._last_event_time = None

    def _dispatch(self, action: str) -> None:
        if self._on_action is not None:
            self._on_action(action)
            return
        if action == "toggle":
            self._on_toggle()
            return
        log.debug("No handler for hotkey action %r", action)


def _drain_stderr(child: subprocess.Popen) -> None:
    if child.stderr is None:
        return
    for line in child.stderr:
        text = line.rstrip()
        if text:
            log.warning("Windows input worker: %s", text)


# ---------------------------------------------------------------- worker side
if sys.platform.startswith("win"):

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [
            ("usUsagePage", ctypes.c_ushort),
            ("usUsage", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("hwndTarget", ctypes.c_void_p),
        ]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [
            ("dwType", ctypes.c_ulong),
            ("dwSize", ctypes.c_ulong),
            ("hDevice", ctypes.c_void_p),
            ("wParam", ctypes.c_void_p),
        ]

    class RAWKEYBOARD(ctypes.Structure):
        _fields_ = [
            ("MakeCode", ctypes.c_ushort),
            ("Flags", ctypes.c_ushort),
            ("Reserved", ctypes.c_ushort),
            ("VKey", ctypes.c_ushort),
            ("Message", ctypes.c_ulong),
            ("ExtraInformation", ctypes.c_ulong),
        ]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [
            ("header", RAWINPUTHEADER),
            ("keyboard", RAWKEYBOARD),
        ]

    class RAWINPUTDEVICELIST(ctypes.Structure):
        _fields_ = [
            ("hDevice", ctypes.c_void_p),
            ("dwType", ctypes.c_ulong),
        ]

    _WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

    WNDPROC = _WINFUNCTYPE(
        ctypes.c_ssize_t,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint),
            ("style", ctypes.c_uint),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", ctypes.c_void_p),
            ("hIcon", ctypes.c_void_p),
            ("hCursor", ctypes.c_void_p),
            ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", ctypes.c_wchar_p),
            ("lpszClassName", ctypes.c_wchar_p),
            ("hIconSm", ctypes.c_void_p),
        ]

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_ssize_t),
            ("time", ctypes.c_ulong),
            ("pt_x", ctypes.c_long),
            ("pt_y", ctypes.c_long),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.GetRawInputData.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint),
        ctypes.c_uint,
    ]
    _user32.GetRawInputData.restype = ctypes.c_uint
    _user32.RegisterRawInputDevices.argtypes = [
        ctypes.POINTER(RAWINPUTDEVICE),
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    _user32.RegisterRawInputDevices.restype = ctypes.c_int
    _user32.GetRawInputDeviceList.argtypes = [
        ctypes.POINTER(RAWINPUTDEVICELIST),
        ctypes.POINTER(ctypes.c_uint),
        ctypes.c_uint,
    ]
    _user32.GetRawInputDeviceList.restype = ctypes.c_uint
    _user32.GetRawInputDeviceInfoW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint),
    ]
    _user32.GetRawInputDeviceInfoW.restype = ctypes.c_uint
    _user32.DefWindowProcW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _user32.CreateWindowExW.argtypes = [
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _user32.CreateWindowExW.restype = ctypes.c_void_p
    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = ctypes.c_ushort
    _user32.GetMessageW.argtypes = [
        ctypes.POINTER(MSG),
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    _user32.PostThreadMessageW.argtypes = [
        ctypes.c_ulong,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    _kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    _kernel32.GetCurrentThreadId.restype = ctypes.c_ulong

    _worker_state: dict | None = None
    _worker_hwnd: int = 0

    def _device_name(handle) -> str:
        size = ctypes.c_uint(0)
        _user32.GetRawInputDeviceInfoW(
            handle, 0x20000007, None, ctypes.byref(size)
        )
        if size.value <= 1:
            return "-"
        buffer = ctypes.create_unicode_buffer(size.value + 1)
        result = _user32.GetRawInputDeviceInfoW(
            handle, 0x20000007, buffer, ctypes.byref(size)
        )
        if result <= 0:
            return "-"
        return buffer.value or "-"

    def _worker_emit(device: str, code: str, action: str) -> None:
        line = f"K\t{encode_device(device)}\t{code}\t{action}\n".encode("utf-8")
        try:
            os.write(1, line)
        except (OSError, ValueError):
            pass

    def _worker_error(message: str) -> None:
        try:
            os.write(2, (message + "\n").encode("utf-8", errors="replace"))
        except (OSError, ValueError):
            pass

    def _handle_raw_input(lparam) -> None:
        global _worker_state
        state = _worker_state
        if state is None:
            return
        size = ctypes.c_uint(0)
        _user32.GetRawInputData(
            ctypes.c_void_p(lparam), 0x10000003, None, ctypes.byref(size),
            ctypes.sizeof(RAWINPUTHEADER),
        )
        if size.value < ctypes.sizeof(RAWINPUTHEADER):
            return
        buffer = ctypes.create_string_buffer(max(size.value, ctypes.sizeof(RAWINPUT)))
        read = _user32.GetRawInputData(
            ctypes.c_void_p(lparam), 0x10000003, buffer, ctypes.byref(size),
            ctypes.sizeof(RAWINPUTHEADER),
        )
        if read != size.value:
            return
        raw = ctypes.cast(buffer, ctypes.POINTER(RAWINPUT)).contents
        if raw.header.dwType != RIM_TYPEKEYBOARD:
            return
        if not raw.header.hDevice and not state.get("allow_injected", False):
            # Software-injected keys (IME corrections, SendInput, on-screen
            # keyboards) have no physical device handle.
            return
        flags = int(raw.keyboard.Flags)
        if flags & (RI_KEY_TERMSRV_SET_LED | RI_KEY_TERMSRV_SHADOW):
            return
        is_up = bool(flags & RI_KEY_BREAK)
        is_e0 = bool(flags & RI_KEY_E0)
        code = map_vk_to_code(
            int(raw.keyboard.VKey), int(raw.keyboard.MakeCode), is_e0
        )
        if code is None:
            return
        device = state["devices"].get(raw.header.hDevice)
        if device is None:
            device = _device_name(raw.header.hDevice)
            state["devices"][raw.header.hDevice] = device
        pressed: set[tuple[str, str]] = state["pressed"]
        last_make: dict[tuple[str, str], float] = state["last_make"]
        key = (device, code)
        if is_up:
            if key in pressed:
                pressed.discard(key)
                last_make.pop(key, None)
                _worker_emit(device, code, "up")
            else:
                # A down swallowed by another app's hotkey registration still
                # produces an up; synthesize the missing down first.
                _worker_emit(device, code, "down")
                _worker_emit(device, code, "up")
        else:
            now = time.monotonic()
            action = worker_action(key, pressed, last_make, now)
            pressed.add(key)
            last_make[key] = now
            _worker_emit(device, code, action)

    def _wnd_proc(hwnd, msg, wparam, lparam):
        if msg == WM_INPUT:
            _handle_raw_input(lparam)
            return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    _wnd_proc_cb = WNDPROC(_wnd_proc)

    def run_input_worker() -> int:
        global _worker_state, _worker_hwnd
        class_name = "MechKeysRawInputListener"
        _worker_state = {
            "pressed": set(),
            "last_make": {},
            "devices": {},
            "allow_injected": os.environ.get("MECHKEYS_RAW_ALLOW_INJECTED") == "1",
        }
        thread_id = int(_kernel32.GetCurrentThreadId())

        def wait_for_stdin() -> None:
            try:
                while os.read(0, 4096):
                    pass
            except (OSError, ValueError):
                pass
            try:
                _user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass

        threading.Thread(
            target=wait_for_stdin, name="MechKeysRawInputLifeline", daemon=True
        ).start()

        hinstance = _kernel32.GetModuleHandleW(None)
        window_class = WNDCLASSEXW()
        window_class.cbSize = ctypes.sizeof(WNDCLASSEXW)
        window_class.lpfnWndProc = _wnd_proc_cb
        window_class.hInstance = hinstance
        window_class.lpszClassName = class_name
        _user32.RegisterClassExW(ctypes.byref(window_class))
        hwnd = _user32.CreateWindowExW(
            0x00000080,  # WS_EX_TOOLWINDOW
            class_name,
            "MechKeys Raw Input",
            0x80000000,  # WS_POPUP
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not hwnd:
            _worker_error("could not create the Raw Input window")
            return 1
        _worker_hwnd = hwnd
        devices = (RAWINPUTDEVICE * 1)(
            RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd)
        )
        if not _user32.RegisterRawInputDevices(
            devices, 1, ctypes.sizeof(RAWINPUTDEVICE)
        ):
            _worker_error("could not register Raw Input keyboard")
            return 1
        msg = MSG()
        while True:
            result = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result <= 0:
                break
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        return 0

    def list_keyboard_devices() -> list[str]:
        count = ctypes.c_uint(0)
        _user32.GetRawInputDeviceList(
            None, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST)
        )
        if not count.value:
            return []
        devices = (RAWINPUTDEVICELIST * count.value)()
        loaded = _user32.GetRawInputDeviceList(
            devices, ctypes.byref(count), ctypes.sizeof(RAWINPUTDEVICELIST)
        )
        result = []
        for index in range(min(loaded, count.value)):
            if int(devices[index].dwType) != RIM_TYPEKEYBOARD:
                continue
            name = _device_name(devices[index].hDevice)
            if name and name not in result:
                result.append(name)
        return sorted(result)

else:  # pragma: no cover - Windows only

    def run_input_worker() -> int:
        return 1

    def list_keyboard_devices() -> list[str]:
        return []
