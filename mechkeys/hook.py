"""Global keyboard listener and key classification."""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from pynput import keyboard

log = logging.getLogger(__name__)

# A held key repeats at the OS level. Treat presses within this window as
# auto-repeat so one physical press makes one sound. The timeout also recovers
# if a key-up event is missed (for example while switching windows).
REPEAT_WINDOW_SECONDS = 2.0


def _key(name: str):
    return getattr(keyboard.Key, name, None)


def _vk_of(key_value) -> int | None:
    """Windows virtual-key code of a pynput Key/KeyCode, when available."""
    value = getattr(key_value, "value", key_value)
    vk = getattr(value, "vk", None)
    return int(vk) if vk is not None else None


MODIFIER_KEYS = {}
for _name, _modifier in (
    ("ctrl", "ctrl"),
    ("ctrl_l", "ctrl"),
    ("ctrl_r", "ctrl"),
    ("alt", "alt"),
    ("alt_l", "alt"),
    ("alt_r", "alt"),
    ("alt_gr", "alt"),
    ("shift", "shift"),
    ("shift_l", "shift"),
    ("shift_r", "shift"),
    ("cmd", "win"),
    ("cmd_l", "win"),
    ("cmd_r", "win"),
):
    _key_value = _key(_name)
    if _key_value is not None:
        MODIFIER_KEYS[_key_value] = _modifier

MODIFIER_SOUNDS = {
    "ctrl": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
}

MODIFIER_VKS = {}
for _key_value, _modifier in MODIFIER_KEYS.items():
    _vk = _vk_of(_key_value)
    if _vk is not None:
        MODIFIER_VKS[_vk] = _modifier

SPECIAL_KEYS = {}
for _name, _sound in (
    ("space", "space"),
    ("enter", "enter"),
    ("backspace", "backspace"),
    ("tab", "tab"),
    ("delete", "delete"),
):
    _key_value = _key(_name)
    if _key_value is not None:
        SPECIAL_KEYS[_key_value] = _sound

NAMED_HOTKEY_KEYS = {}
for _name in (
    ["space", "enter", "tab", "backspace", "delete", "insert", "home", "end",
     "page_up", "page_down", "up", "down", "left", "right", "esc", "pause",
     "print_screen", "scroll_lock", "num_lock", "caps_lock", "menu"]
    + [f"f{i}" for i in range(1, 25)]
):
    _key_value = _key(_name)
    if _key_value is not None:
        NAMED_HOTKEY_KEYS[_name] = _key_value

# Named keys that are not modifiers but should still click. Categories without
# a bundled sample fall back to a regular key sound in the audio engine.
NAMED_SOUNDS = [
    ("esc", "esc"),
    ("up", "arrow"),
    ("down", "arrow"),
    ("left", "arrow"),
    ("right", "arrow"),
    ("home", "nav"),
    ("end", "nav"),
    ("page_up", "nav"),
    ("page_down", "nav"),
    ("insert", "nav"),
    ("caps_lock", "lock"),
    ("num_lock", "lock"),
    ("scroll_lock", "lock"),
    ("print_screen", "print_screen"),
    ("pause", "pause"),
    ("menu", "menu"),
    ("media_play_pause", "media"),
    ("media_stop", "media"),
    ("media_volume_mute", "media"),
    ("media_volume_down", "media"),
    ("media_volume_up", "media"),
    ("media_previous", "media"),
    ("media_next", "media"),
]
NAMED_SOUNDS.extend((f"f{i}", "function") for i in range(1, 25))

NAMED_KEY_SOUNDS = {}
for _name, _sound in NAMED_SOUNDS:
    _key_value = _key(_name)
    if _key_value is not None:
        NAMED_KEY_SOUNDS[_key_value] = _sound

# VK ranges for keys that should sound like ordinary typing keys. This is what
# makes shortcuts such as Ctrl+C work: pynput reports the character as a
# control code (e.g. "\x03") while Ctrl is held, but the VK still says "C".
TYPING_VK_RANGES = (
    (0x30, 0x39),  # 0-9
    (0x41, 0x5A),  # A-Z
    (0xBA, 0xC2),  # ; = , - . / ` [ \ ] ' and ABNT keys
    (0xDB, 0xDF),  # OEM punctuation
)
TYPING_VKS = frozenset({0xE2})  # OEM_102 (extra <> key)
NUMPAD_VK_RANGE = (0x60, 0x6F)  # numpad 0-9, * + - . /
MISC_VK_SOUNDS = {
    0x03: "regular",  # Ctrl+Break
    0x0C: "nav",      # Clear / numpad 5 with NumLock off
    0x2F: "nav",      # Help
    0x5F: "media",    # Sleep
}
MEDIA_VK_RANGE = (0xA6, 0xB7)  # browser, volume, media and launch keys

VK_SOUNDS: dict[int, str] = {}
for _mapping in (MODIFIER_KEYS, SPECIAL_KEYS, NAMED_KEY_SOUNDS):
    for _key_value, _sound in _mapping.items():
        _vk = _vk_of(_key_value)
        if _vk is not None:
            VK_SOUNDS[_vk] = _sound


def _vk_sound(vk: int) -> str | None:
    sound = VK_SOUNDS.get(vk)
    if sound is not None:
        return sound
    if NUMPAD_VK_RANGE[0] <= vk <= NUMPAD_VK_RANGE[1]:
        return "numpad"
    for low, high in TYPING_VK_RANGES:
        if low <= vk <= high:
            return "regular"
    if vk in TYPING_VKS:
        return "regular"
    if MEDIA_VK_RANGE[0] <= vk <= MEDIA_VK_RANGE[1]:
        return "media"
    sound = MISC_VK_SOUNDS.get(vk)
    if sound is not None:
        return sound
    # Any other real virtual key still gets a click (IME keys, less common
    # layout keys, etc.). VK_PACKET is Unicode input, not a physical key.
    if 0x01 <= vk <= 0xFE and vk != 0xE7:
        return "regular"
    return None


def modifier_of(key) -> str | None:
    modifier = MODIFIER_KEYS.get(key)
    if modifier is not None:
        return modifier
    vk = key_vk(key)
    if vk is not None:
        return MODIFIER_VKS.get(vk)
    return None


def _named_key_name(key) -> str | None:
    for name, value in NAMED_HOTKEY_KEYS.items():
        if key == value:
            return name
    return None


def key_id(key) -> str | None:
    """A stable identifier for press/release tracking.

    Virtual-key codes are preferred because the character reported by pynput
    changes when modifiers change: Ctrl+C is "\\x03" on press but can be "c" on
    release if Ctrl is released first.
    """
    if isinstance(key, keyboard.KeyCode):
        vk = key.vk
        if vk and int(vk) != 0xE7:  # VK_PACKET is Unicode input, not a key
            return f"vk{int(vk)}"
        char = key.char
        if isinstance(char, str) and len(char) == 1:
            return char.lower()
        return None
    vk = _vk_of(key)
    if vk is not None:
        return f"vk{vk}"
    named = _named_key_name(key)
    if named:
        return named
    text = str(key)
    if text.startswith("Key."):
        return text[4:]
    return None


def key_vk(key) -> int | None:
    """Virtual-key code for a key, when available."""
    if isinstance(key, keyboard.KeyCode):
        return int(key.vk) if key.vk is not None else None
    return _vk_of(key)


# Windows virtual-key -> W3C UI Events key name, used for per-key samples.
W3C_VK_NAMES = {
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x13: "Pause",
    0x14: "CapsLock",
    0x1B: "Escape",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "ArrowLeft",
    0x26: "ArrowUp",
    0x27: "ArrowRight",
    0x28: "ArrowDown",
    0x2C: "PrintScreen",
    0x2D: "Insert",
    0x2E: "Delete",
    0x5B: "MetaLeft",
    0x5C: "MetaRight",
    0x5D: "ContextMenu",
    0x5F: "Sleep",
    0x6A: "NumpadMultiply",
    0x6B: "NumpadAdd",
    0x6C: "NumpadComma",
    0x6D: "NumpadSubtract",
    0x6E: "NumpadDecimal",
    0x6F: "NumpadDivide",
    0x90: "NumLock",
    0x91: "ScrollLock",
    0xA0: "ShiftLeft",
    0xA1: "ShiftRight",
    0xA2: "ControlLeft",
    0xA3: "ControlRight",
    0xA4: "AltLeft",
    0xA5: "AltRight",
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
    0xBA: "Semicolon",
    0xBB: "Equal",
    0xBC: "Comma",
    0xBD: "Minus",
    0xBE: "Period",
    0xBF: "Slash",
    0xC0: "Backquote",
    0xC1: "IntlRo",
    0xC2: "IntlYen",
    0xDB: "BracketLeft",
    0xDC: "Backslash",
    0xDD: "BracketRight",
    0xDE: "Quote",
    0xDF: "IntlBackslash",
    0xE2: "IntlBackslash",
}

_NAMED_W3C = {
    "space": "Space",
    "enter": "Enter",
    "tab": "Tab",
    "backspace": "Backspace",
    "delete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "page_up": "PageUp",
    "page_down": "PageDown",
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "esc": "Escape",
    "pause": "Pause",
    "print_screen": "PrintScreen",
    "scroll_lock": "ScrollLock",
    "num_lock": "NumLock",
    "caps_lock": "CapsLock",
    "menu": "ContextMenu",
}

_W3C_NAMED_KEYS = {}
for _name, _w3c in (
    ("ctrl", "ControlLeft"),
    ("ctrl_l", "ControlLeft"),
    ("ctrl_r", "ControlRight"),
    ("shift", "ShiftLeft"),
    ("shift_l", "ShiftLeft"),
    ("shift_r", "ShiftRight"),
    ("alt", "AltLeft"),
    ("alt_l", "AltLeft"),
    ("alt_r", "AltRight"),
    ("alt_gr", "AltRight"),
    ("cmd", "MetaLeft"),
    ("cmd_l", "MetaLeft"),
    ("cmd_r", "MetaRight"),
    ("esc", "Escape"),
    ("up", "ArrowUp"),
    ("down", "ArrowDown"),
    ("left", "ArrowLeft"),
    ("right", "ArrowRight"),
    ("home", "Home"),
    ("end", "End"),
    ("page_up", "PageUp"),
    ("page_down", "PageDown"),
    ("insert", "Insert"),
    ("delete", "Delete"),
    ("caps_lock", "CapsLock"),
    ("num_lock", "NumLock"),
    ("scroll_lock", "ScrollLock"),
    ("print_screen", "PrintScreen"),
    ("pause", "Pause"),
    ("menu", "ContextMenu"),
    ("media_play_pause", "MediaPlayPause"),
    ("media_stop", "MediaStop"),
    ("media_volume_mute", "AudioVolumeMute"),
    ("media_volume_down", "AudioVolumeDown"),
    ("media_volume_up", "AudioVolumeUp"),
    ("media_previous", "MediaTrackPrevious"),
    ("media_next", "MediaTrackNext"),
):
    _key_value = _key(_name)
    if _key_value is not None:
        _W3C_NAMED_KEYS[_key_value] = _w3c

_CHAR_W3C = {
    " ": "Space",
    "\r": "Enter",
    "\n": "Enter",
    "\t": "Tab",
    ";": "Semicolon",
    ":": "Semicolon",
    "=": "Equal",
    "+": "Equal",
    ",": "Comma",
    "<": "Comma",
    "-": "Minus",
    "_": "Minus",
    ".": "Period",
    ">": "Period",
    "/": "Slash",
    "?": "Slash",
    "`": "Backquote",
    "~": "Backquote",
    "[": "BracketLeft",
    "{": "BracketLeft",
    "\\": "Backslash",
    "|": "Backslash",
    "]": "BracketRight",
    "}": "BracketRight",
    "'": "Quote",
    '"': "Quote",
    "!": "Digit1",
    "@": "Digit2",
    "#": "Digit3",
    "$": "Digit4",
    "%": "Digit5",
    "^": "Digit6",
    "&": "Digit7",
    "*": "Digit8",
    "(": "Digit9",
    ")": "Digit0",
}


def w3c_key_name(key) -> str | None:
    """W3C key name for per-key samples (e.g. KeyA, Digit1, ShiftLeft)."""
    vk = key_vk(key)
    if vk is not None:
        name = W3C_VK_NAMES.get(vk)
        if name is not None:
            return name
        if 0x41 <= vk <= 0x5A:
            return f"Key{chr(vk)}"
        if 0x30 <= vk <= 0x39:
            return f"Digit{chr(vk)}"
        if 0x70 <= vk <= 0x87:
            return f"F{vk - 0x6F}"
        if 0x60 <= vk <= 0x69:
            return f"Numpad{vk - 0x60}"

    direct = _W3C_NAMED_KEYS.get(key)
    if direct is not None:
        return direct

    named = _named_key_name(key)
    if named is not None:
        if named.startswith("f") and named[1:].isdigit():
            return f"F{int(named[1:])}"
        return _NAMED_W3C.get(named)

    if isinstance(key, keyboard.KeyCode) and isinstance(key.char, str):
        char = key.char
        if len(char) == 1:
            if char.isalpha():
                return f"Key{char.upper()}"
            if char.isdigit():
                return f"Digit{char}"
            return _CHAR_W3C.get(char)
    return None


def hotkey_vk(name: str) -> int | None:
    """Windows VK for a hotkey key (letters/digits/named keys)."""
    if len(name) == 1:
        if "a" <= name <= "z":
            return ord(name.upper())
        if "0" <= name <= "9":
            return ord(name)
        return None
    named = NAMED_HOTKEY_KEYS.get(name)
    if named is not None:
        return _vk_of(named)
    return None


def key_matches_hotkey(key, hotkey_key: str) -> bool:
    """Match a physical key to a hotkey, tolerating AltGr character changes."""
    if key_id(key) == hotkey_key:
        return True
    expected_vk = hotkey_vk(hotkey_key)
    actual_vk = key_vk(key)
    if expected_vk is not None and actual_vk is not None:
        return expected_vk == actual_vk
    if isinstance(key, keyboard.KeyCode) and isinstance(key.char, str):
        return key.char.lower() == hotkey_key
    return False


def classify_key(key) -> str | None:
    """Return a sound category for a key, or None when it should be silent."""
    sound = SPECIAL_KEYS.get(key)
    if sound is not None:
        return sound

    modifier = modifier_of(key)
    if modifier is not None:
        return MODIFIER_SOUNDS.get(modifier)

    named = NAMED_KEY_SOUNDS.get(key)
    if named is not None:
        return named

    if isinstance(key, keyboard.KeyCode):
        vk = key_vk(key)
        if vk is not None:
            sound = _vk_sound(vk)
            if sound is not None:
                return sound

        char = key.char
        if not isinstance(char, str) or not char:
            return None
        if char == " ":
            return "space"
        if char in ("\r", "\n"):
            return "enter"
        if char == "\t":
            return "tab"
        if len(char) == 1 and char.isprintable():
            return "regular"
    return None


def parse_hotkey(text: str) -> tuple[frozenset[str], str] | None:
    """Parse 'ctrl+alt+m' into (modifiers, key). Requires a modifier."""
    if not text or not text.strip():
        return None

    modifiers: set[str] = set()
    hotkey_key: str | None = None
    parts = [part.strip().lower() for part in text.split("+")]

    for part in parts:
        if not part:
            return None
        if part in ("ctrl", "control"):
            modifiers.add("ctrl")
        elif part == "alt":
            modifiers.add("alt")
        elif part == "shift":
            modifiers.add("shift")
        elif part in ("win", "cmd", "super", "meta"):
            modifiers.add("win")
        elif part in NAMED_HOTKEY_KEYS:
            if hotkey_key is not None:
                return None
            hotkey_key = part
        elif len(part) == 1 and part.isascii() and part.isalnum():
            if hotkey_key is not None:
                return None
            hotkey_key = part
        else:
            return None

    # A bare key (or only modifiers) would fire while typing, so require a
    # non-shift modifier for safety.
    if hotkey_key is None or not (modifiers - {"shift"}):
        return None
    return frozenset(modifiers), hotkey_key


def hotkey_conflicts(hotkeys: dict[str, str | None]) -> list[str]:
    """Return human-readable invalid/duplicate hotkey messages.

    ``hotkeys`` maps action names to chord text. Empty values are ignored.
    """
    problems: list[str] = []
    seen: dict[tuple[frozenset[str], str], str] = {}
    for action, text in hotkeys.items():
        value = (text or "").strip()
        if not value:
            continue
        parsed = parse_hotkey(value)
        if parsed is None:
            problems.append(
                f"{action}: {value!r} needs at least one of Ctrl/Alt/Win and a "
                "supported key (a-z, 0-9, F1-F24 or a named key)"
            )
            continue
        other = seen.get(parsed)
        if other is not None:
            problems.append(
                f"{action}: {value!r} is already assigned to {other}"
            )
        else:
            seen[parsed] = action
    return problems


@dataclass(frozen=True)
class HotkeyBinding:
    """One action bound to a parsed hotkey."""

    action: str
    hotkey: tuple[frozenset[str], str]


@dataclass(frozen=True)
class HookSettings:
    # ``hotkey`` is the legacy mute binding. ``bindings`` adds extra actions.
    hotkey: tuple[frozenset[str], str] | None = None
    bindings: tuple[HotkeyBinding, ...] = ()
    min_interval_ms: float = 10.0
    # Optional: play a click for OS auto-repeat while a key is held down.
    hold_repeat: bool = False
    hold_repeat_ms: float = 60.0
    # Windows: use the keyboard-only Raw Input worker instead of pynput.
    raw_input: bool = True
    # Device filters: case-insensitive substrings matched against the device
    # path and name. An allowlist restricts capture to matching keyboards; an
    # exclude list always wins. Linux matches evdev names/paths; Windows
    # matches Raw Input device paths.
    input_allow: tuple[str, ...] = ()
    input_exclude: tuple[str, ...] = ()


class KeyRouter:
    """Listens globally and forwards sound categories to a callback."""

    def __init__(
        self,
        on_sound: Callable[[str, str | None], None],
        on_toggle: Callable[[], None],
        settings: HookSettings | None = None,
        on_key_up: Callable[[str, str | None], None] | None = None,
        on_action: Callable[[str], None] | None = None,
    ):
        self._on_sound = on_sound
        self._on_toggle = on_toggle
        self._on_key_up = on_key_up
        self._on_action = on_action
        self._settings = settings or HookSettings()
        self._listener: keyboard.Listener | None = None
        # Category -> physical holders. Two keys (e.g. CtrlLeft and CtrlRight)
        # can hold the same category; release only clears it when the last one
        # is let go.
        self._modifier_holders: dict[str, set[str]] = {}
        self._pressed: dict[str, float] = {}
        self._last_play: dict[str, float] = {}
        self._last_repeat_play: dict[str, float] = {}
        self._sounded: dict[str, tuple[str, str | None]] = {}
        self._last_error_log = 0.0
        self._stopping = False
        self._monitor: threading.Thread | None = None
        self._monitor_stop = threading.Event()
        self._restarts = 0

    @property
    def is_running(self) -> bool:
        return bool(self._listener and self._listener.is_alive())

    def update_settings(self, settings: HookSettings) -> None:
        self._settings = settings

    def start(self) -> None:
        if self.is_running:
            return
        self._stopping = False
        self._modifier_holders.clear()
        self._pressed.clear()
        self._last_play.clear()
        self._last_repeat_play.clear()
        self._sounded.clear()
        self._listener = keyboard.Listener(
            on_press=self._on_press, on_release=self._on_release
        )
        self._listener.daemon = True
        self._listener.name = "MechKeysKeyboardHook"
        self._listener.start()
        self._monitor_stop.clear()
        self._monitor = threading.Thread(
            target=self._watch_listener,
            name="MechKeysKeyboardWatchdog",
            daemon=True,
        )
        self._monitor.start()
        log.info("Global keyboard hook started")

    def _watch_listener(self) -> None:
        """Restart the low-level hook if pynput's listener dies.

        Windows can silently lose a WH_KEYBOARD_LL hook after a session
        transition (lock/unlock, fast user switching). Restarting from a
        watchdog keeps the app working without requiring a manual relaunch.
        """
        while not self._monitor_stop.wait(5.0):
            if self._stopping:
                return
            listener = self._listener
            if listener is not None:
                try:
                    alive = bool(listener.is_alive())
                except Exception:
                    alive = False
                if alive:
                    continue
            log.warning("Keyboard hook is not running; restarting it")
            try:
                replacement = keyboard.Listener(
                    on_press=self._on_press, on_release=self._on_release
                )
                replacement.daemon = True
                replacement.name = "MechKeysKeyboardHook"
                replacement.start()
                self._listener = replacement
                self._restarts += 1
                self._modifier_holders.clear()
                self._pressed.clear()
                self._last_play.clear()
                self._last_repeat_play.clear()
                self._sounded.clear()
                log.info(
                    "Keyboard hook restarted (%d restart(s))", self._restarts
                )
            except Exception:
                log.exception("Could not restart the keyboard hook")

    def stop(self) -> None:
        self._stopping = True
        self._monitor_stop.set()
        monitor = self._monitor
        self._monitor = None
        if monitor is not None and monitor.is_alive():
            try:
                monitor.join(timeout=2.0)
            except Exception:
                pass
        listener = self._listener
        self._listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
            try:
                listener.join(timeout=2.0)
            except Exception:
                pass
        self._modifier_holders.clear()
        self._pressed.clear()
        self._last_play.clear()
        self._last_repeat_play.clear()
        self._sounded.clear()
        log.info("Global keyboard hook stopped")

    def _on_press(self, key) -> None:
        try:
            identifier = key_id(key)
            modifier = modifier_of(key)
            if modifier:
                holder = identifier or str(key)
                self._modifier_holders.setdefault(modifier, set()).add(holder)

            now = time.perf_counter()
            is_repeat = False
            if identifier is not None:
                last_press = self._pressed.get(identifier)
                is_repeat = (
                    last_press is not None
                    and (now - last_press) < REPEAT_WINDOW_SECONDS
                )
                self._pressed[identifier] = now

            settings = self._settings
            if not is_repeat and identifier is not None:
                action = self._match_hotkey(key, settings)
                if action is not None:
                    log.debug("Hotkey pressed: %s", action)
                    self._dispatch(action)
                    return

            # Auto-repeat while holding a key is not a new physical press.
            if is_repeat:
                if settings.hold_repeat and identifier is not None:
                    self._play_repeat(identifier, key, now, settings)
                return
            if identifier is not None:
                self._last_repeat_play.pop(identifier, None)

            kind = classify_key(key)
            if kind is None:
                return

            # Throttle only the same physical key, so chords such as Ctrl+C
            # keep both clicks even when they arrive within a few milliseconds.
            rate_key = identifier or kind
            last_play = self._last_play.get(rate_key)
            if (
                last_play is not None
                and (now - last_play) * 1000.0 < settings.min_interval_ms
            ):
                return
            self._last_play[rate_key] = now

            key_name = w3c_key_name(key)
            try:
                self._on_sound(kind, key_name)
            except Exception:
                # Never take down the keyboard hook because audio failed.
                now = time.perf_counter()
                if now - self._last_error_log > 5.0:
                    self._last_error_log = now
                    log.exception("Could not play key sound")
            else:
                self._sounded[rate_key] = (kind, key_name)
        except Exception:
            log.exception("Unexpected error in keyboard hook")

    def _play_repeat(
        self,
        identifier: str,
        key,
        now: float,
        settings: HookSettings,
    ) -> None:
        """Play an optional click for one OS auto-repeat event."""
        kind = classify_key(key)
        if kind is None:
            return
        interval = max(0.02, float(settings.hold_repeat_ms) / 1000.0)
        last = self._last_repeat_play.get(identifier)
        if last is not None and now - last < interval:
            return
        self._last_repeat_play[identifier] = now
        key_name = w3c_key_name(key)
        try:
            self._on_sound(kind, key_name)
        except Exception:
            if now - self._last_error_log > 5.0:
                self._last_error_log = now
                log.exception("Could not play repeat sound")
        else:
            self._sounded[identifier] = (kind, key_name)

    def _match_hotkey(self, key, settings: HookSettings) -> str | None:
        """Return the action whose modifier set and key match, if any."""
        modifiers = set(self._modifier_holders)
        for binding in settings.bindings:
            required_modifiers, hotkey_key = binding.hotkey
            if modifiers == set(required_modifiers) and key_matches_hotkey(
                key, hotkey_key
            ):
                return binding.action
        if settings.hotkey:
            required_modifiers, hotkey_key = settings.hotkey
            if modifiers == set(required_modifiers) and key_matches_hotkey(
                key, hotkey_key
            ):
                return "toggle"
        return None

    def _dispatch(self, action: str) -> None:
        if self._on_action is not None:
            self._on_action(action)
            return
        if action == "toggle":
            self._on_toggle()
            return
        log.debug("No handler for hotkey action %r", action)

    def _on_release(self, key) -> None:
        try:
            identifier = key_id(key)
            modifier = modifier_of(key)
            if modifier:
                holder = identifier or str(key)
                holders = self._modifier_holders.get(modifier)
                if holders is not None:
                    holders.discard(holder)
                    if not holders:
                        self._modifier_holders.pop(modifier, None)
            if identifier is not None:
                self._pressed.pop(identifier, None)
                self._last_repeat_play.pop(identifier, None)
                sounded = self._sounded.pop(identifier, None)
                if sounded is not None and self._on_key_up is not None:
                    kind, key_name = sounded
                    try:
                        self._on_key_up(kind, key_name)
                    except Exception:
                        now = time.perf_counter()
                        if now - self._last_error_log > 5.0:
                            self._last_error_log = now
                            log.exception("Could not play key-up sound")
        except Exception:
            log.exception("Unexpected error in keyboard release handler")

def create_key_router(
    on_sound: Callable[[str, str | None], None],
    on_toggle: Callable[[], None],
    settings: HookSettings | None = None,
    on_key_up: Callable[[str, str | None], None] | None = None,
    on_action: Callable[[str], None] | None = None,
    on_fallback_failed: Callable[[str], None] | None = None,
):
    """Create the native keyboard backend for this platform."""
    if sys.platform.startswith("linux"):
        from .linux_hook import LinuxKeyRouter

        return LinuxKeyRouter(
            on_sound=on_sound,
            on_toggle=on_toggle,
            settings=settings,
            on_key_up=on_key_up,
            on_action=on_action,
        )
    if sys.platform.startswith("win"):
        from .windows_input import WindowsInputRouter

        return WindowsInputRouter(
            on_sound=on_sound,
            on_toggle=on_toggle,
            settings=settings,
            on_key_up=on_key_up,
            on_action=on_action,
            on_fallback_failed=on_fallback_failed,
        )
    return KeyRouter(
        on_sound=on_sound,
        on_toggle=on_toggle,
        settings=settings,
        on_key_up=on_key_up,
        on_action=on_action,
    )
