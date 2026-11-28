"""Linux global keyboard backend using evdev (X11 and Wayland compatible)."""

from __future__ import annotations

import logging
import select
import threading
import time
from dataclasses import dataclass

try:
    from evdev import InputDevice, ecodes, list_devices
except Exception as exc:  # pragma: no cover - Linux only
    InputDevice = None  # type: ignore[assignment]
    ecodes = None  # type: ignore[assignment]
    list_devices = None  # type: ignore[assignment]
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None

from .hook import HookSettings

log = logging.getLogger(__name__)

REPEAT_WINDOW_SECONDS = 2.0
# Recover from a key-up lost to a device that disappeared without an unplug
# event. Five minutes of total silence is not a realistic held modifier.
MODIFIER_STALE_SECONDS = 300.0

if ecodes is not None:
    _KEY_INFO: dict[int, tuple[str | None, str | None]] = {}
    _HOTKEY_CODES: dict[str, int] = {}
    _MODIFIER_CODES: dict[int, str] = {}

    def _add(code_name: str, w3c: str | None, category: str | None) -> None:
        code = getattr(ecodes, code_name, None)
        if code is not None:
            _KEY_INFO[int(code)] = (w3c, category)

    def _add_hotkey(name: str, code_name: str) -> None:
        code = getattr(ecodes, code_name, None)
        if code is not None:
            _HOTKEY_CODES[name] = int(code)

    # Letters and digits
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        _add(f"KEY_{letter}", f"Key{letter}", "regular")
        _add_hotkey(letter.lower(), f"KEY_{letter}")
    for digit in "1234567890":
        _add(f"KEY_{digit}", f"Digit{digit}", "regular")
        _add_hotkey(digit, f"KEY_{digit}")

    # Function keys
    for number in range(1, 25):
        _add(f"KEY_F{number}", f"F{number}", "function")
        _add_hotkey(f"f{number}", f"KEY_F{number}")

    # Main special keys
    for code_name, w3c, category in (
        ("KEY_ESC", "Escape", "esc"),
        ("KEY_SPACE", "Space", "space"),
        ("KEY_ENTER", "Enter", "enter"),
        ("KEY_BACKSPACE", "Backspace", "backspace"),
        ("KEY_TAB", "Tab", "tab"),
        ("KEY_DELETE", "Delete", "delete"),
        ("KEY_INSERT", "Insert", "nav"),
        ("KEY_HOME", "Home", "nav"),
        ("KEY_END", "End", "nav"),
        ("KEY_PAGEUP", "PageUp", "nav"),
        ("KEY_PAGEDOWN", "PageDown", "nav"),
        ("KEY_UP", "ArrowUp", "arrow"),
        ("KEY_DOWN", "ArrowDown", "arrow"),
        ("KEY_LEFT", "ArrowLeft", "arrow"),
        ("KEY_RIGHT", "ArrowRight", "arrow"),
        ("KEY_CAPSLOCK", "CapsLock", "lock"),
        ("KEY_NUMLOCK", "NumLock", "lock"),
        ("KEY_SCROLLLOCK", "ScrollLock", "lock"),
        ("KEY_SYSRQ", "PrintScreen", "print_screen"),
        ("KEY_PAUSE", "Pause", "pause"),
        ("KEY_COMPOSE", "ContextMenu", "menu"),
    ):
        _add(code_name, w3c, category)

    for name, code_name in (
        ("space", "KEY_SPACE"),
        ("enter", "KEY_ENTER"),
        ("tab", "KEY_TAB"),
        ("backspace", "KEY_BACKSPACE"),
        ("delete", "KEY_DELETE"),
        ("insert", "KEY_INSERT"),
        ("home", "KEY_HOME"),
        ("end", "KEY_END"),
        ("page_up", "KEY_PAGEUP"),
        ("page_down", "KEY_PAGEDOWN"),
        ("up", "KEY_UP"),
        ("down", "KEY_DOWN"),
        ("left", "KEY_LEFT"),
        ("right", "KEY_RIGHT"),
        ("esc", "KEY_ESC"),
        ("pause", "KEY_PAUSE"),
        ("print_screen", "KEY_SYSRQ"),
        ("scroll_lock", "KEY_SCROLLLOCK"),
        ("num_lock", "KEY_NUMLOCK"),
        ("caps_lock", "KEY_CAPSLOCK"),
        ("menu", "KEY_COMPOSE"),
    ):
        _add_hotkey(name, code_name)

    # Punctuation
    for code_name, w3c in (
        ("KEY_GRAVE", "Backquote"),
        ("KEY_MINUS", "Minus"),
        ("KEY_EQUAL", "Equal"),
        ("KEY_LEFTBRACE", "BracketLeft"),
        ("KEY_RIGHTBRACE", "BracketRight"),
        ("KEY_BACKSLASH", "Backslash"),
        ("KEY_SEMICOLON", "Semicolon"),
        ("KEY_APOSTROPHE", "Quote"),
        ("KEY_COMMA", "Comma"),
        ("KEY_DOT", "Period"),
        ("KEY_SLASH", "Slash"),
        ("KEY_102ND", "IntlBackslash"),
        ("KEY_RO", "IntlRo"),
        ("KEY_YEN", "IntlYen"),
    ):
        _add(code_name, w3c, "regular")

    # Keypad
    for digit in range(10):
        _add(f"KEY_KP{digit}", f"Numpad{digit}", "numpad")
    for code_name, w3c, category in (
        ("KEY_KPASTERISK", "NumpadMultiply", "numpad"),
        ("KEY_KPPLUS", "NumpadAdd", "numpad"),
        ("KEY_KPMINUS", "NumpadSubtract", "numpad"),
        ("KEY_KPDOT", "NumpadDecimal", "numpad"),
        ("KEY_KPSLASH", "NumpadDivide", "numpad"),
        ("KEY_KPENTER", "NumpadEnter", "enter"),
        ("KEY_KPEQUAL", "NumpadEqual", "numpad"),
        ("KEY_KPCOMMA", "NumpadComma", "numpad"),
    ):
        _add(code_name, w3c, category)

    # Modifiers
    for code_name, w3c, modifier in (
        ("KEY_LEFTCTRL", "ControlLeft", "ctrl"),
        ("KEY_RIGHTCTRL", "ControlRight", "ctrl"),
        ("KEY_LEFTALT", "AltLeft", "alt"),
        ("KEY_RIGHTALT", "AltRight", "alt"),
        ("KEY_LEFTSHIFT", "ShiftLeft", "shift"),
        ("KEY_RIGHTSHIFT", "ShiftRight", "shift"),
        ("KEY_LEFTMETA", "MetaLeft", "win"),
        ("KEY_RIGHTMETA", "MetaRight", "win"),
    ):
        code = getattr(ecodes, code_name, None)
        if code is not None:
            _MODIFIER_CODES[int(code)] = modifier
            _KEY_INFO[int(code)] = (w3c, modifier)

    # Media and browser keys
    for code_name, w3c, category in (
        ("KEY_MUTE", "AudioVolumeMute", "media"),
        ("KEY_VOLUMEDOWN", "AudioVolumeDown", "media"),
        ("KEY_VOLUMEUP", "AudioVolumeUp", "media"),
        ("KEY_PLAYPAUSE", "MediaPlayPause", "media"),
        ("KEY_NEXTSONG", "MediaTrackNext", "media"),
        ("KEY_PREVIOUSSONG", "MediaTrackPrevious", "media"),
        ("KEY_STOPCD", "MediaStop", "media"),
        ("KEY_WWW", "BrowserHome", "media"),
        ("KEY_BACK", "BrowserBack", "media"),
        ("KEY_FORWARD", "BrowserForward", "media"),
        ("KEY_REFRESH", "BrowserRefresh", "media"),
        ("KEY_STOP", "BrowserStop", "media"),
        ("KEY_SEARCH", "BrowserSearch", "media"),
        ("KEY_BOOKMARKS", "BrowserFavorites", "media"),
        ("KEY_HOMEPAGE", "BrowserHome", "media"),
    ):
        _add(code_name, w3c, category)


def _require_evdev() -> None:
    if _IMPORT_ERROR is not None:
        raise RuntimeError(
            "The Linux keyboard backend needs the 'evdev' package. "
            "Install it with: sudo apt install python3-evdev (or pip install evdev)"
        ) from _IMPORT_ERROR


def _is_keyboard(device) -> bool:
    try:
        keys = set(device.capabilities(verbose=False).get(ecodes.EV_KEY, []))
    except Exception:
        return False
    return (
        int(ecodes.KEY_A) in keys
        and int(ecodes.KEY_SPACE) in keys
        and int(ecodes.KEY_ENTER) in keys
    )


def input_diagnostics() -> tuple[int, int, str]:
    """Return (readable keyboards, total event devices, permission error)."""
    if _IMPORT_ERROR is not None or list_devices is None or InputDevice is None:
        return 0, 0, str(_IMPORT_ERROR or "evdev is unavailable")
    paths = list(list_devices())
    readable = 0
    permission_error = ""
    for path in paths:
        try:
            device = InputDevice(path)
        except PermissionError:
            permission_error = (
                "Permission denied reading /dev/input. Add your user to the "
                "'input' group and log out/in."
            )
            continue
        except Exception:
            continue
        try:
            if _is_keyboard(device):
                readable += 1
        finally:
            try:
                device.close()
            except Exception:
                pass
    return readable, len(paths), permission_error


def classify_evdev(code: int) -> str | None:
    if ecodes is None:
        return None
    info = _KEY_INFO.get(int(code))
    return info[1] if info else None


def w3c_evdev_name(code: int) -> str | None:
    if ecodes is None:
        return None
    info = _KEY_INFO.get(int(code))
    return info[0] if info else None


def modifier_evdev(code: int) -> str | None:
    if ecodes is None:
        return None
    return _MODIFIER_CODES.get(int(code))


def _hotkey_matches(code: int, hotkey_key: str) -> bool:
    if ecodes is None:
        return False
    expected = _HOTKEY_CODES.get(hotkey_key)
    if expected is None and len(hotkey_key) == 1 and hotkey_key.isalpha():
        expected = _HOTKEY_CODES.get(hotkey_key.lower())
    return expected is not None and int(code) == expected


@dataclass
class _SoundedKey:
    category: str
    key_name: str | None


class LinuxKeyRouter:
    """Global keyboard router backed by /dev/input/event* (X11 and Wayland)."""

    def __init__(
        self,
        on_sound,
        on_toggle,
        settings: HookSettings | None = None,
        on_key_up=None,
        on_action=None,
    ):
        self._on_sound = on_sound
        self._on_toggle = on_toggle
        self._on_key_up = on_key_up
        self._on_action = on_action
        self._settings = settings or HookSettings()
        self._devices: list = []
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        # Category -> physical (device path, key code) holders. Two keys can
        # hold the same category; only the last release clears it.
        self._modifier_holders: dict[str, set[tuple[str, int]]] = {}
        self._pressed: dict[tuple[str, int], float] = {}
        self._sounded: dict[tuple[str, int], _SoundedKey] = {}
        self._last_play: dict[tuple[str, int], float] = {}
        self._last_repeat_play: dict[tuple[str, int], float] = {}
        self._last_activity: float | None = None
        self._last_error_log = 0.0

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def update_settings(self, settings: HookSettings) -> None:
        self._settings = settings

    def _device_allowed(self, device) -> bool:
        path = str(getattr(device, "path", ""))
        name = str(getattr(device, "name", ""))
        haystack = f"{path} {name}".casefold()
        allow = tuple(
            item.strip().casefold()
            for item in self._settings.input_allow
            if item.strip()
        )
        exclude = tuple(
            item.strip().casefold()
            for item in self._settings.input_exclude
            if item.strip()
        )
        if any(item in haystack for item in exclude):
            return False
        if allow and not any(item in haystack for item in allow):
            return False
        return True

    def _forget_device(self, path: str) -> None:
        """Drop per-key state for a device that disappeared or was filtered.

        A modifier held on an unplugged keyboard would otherwise stay in
        ``_modifier_holders`` forever and make every later hotkey chord fail.
        """
        for category, holders in list(self._modifier_holders.items()):
            remaining = {holder for holder in holders if holder[0] != path}
            if remaining:
                self._modifier_holders[category] = remaining
            else:
                self._modifier_holders.pop(category, None)
        for mapping in (
            self._pressed,
            self._sounded,
            self._last_play,
            self._last_repeat_play,
        ):
            for key in [key for key in mapping if key[0] == path]:
                mapping.pop(key, None)

    def _open_devices(self) -> list:
        _require_evdev()
        devices = []
        permission_error = ""
        for path in list_devices():
            try:
                device = InputDevice(path)
            except PermissionError:
                permission_error = path
                continue
            except Exception:
                continue
            if _is_keyboard(device) and self._device_allowed(device):
                devices.append(device)
                log.info("Linux keyboard: %s (%s)", device.name, device.path)
            else:
                device.close()
        if not devices:
            if permission_error:
                raise RuntimeError(
                    "Permission denied reading /dev/input. Add your user to "
                    "the 'input' group and log out/in:\n\n"
                    "  sudo usermod -aG input $USER"
                )
            if self._settings.input_allow:
                log.warning(
                    "No readable keyboard matched input_allow (%s); waiting "
                    "for a matching device to be plugged in",
                    ", ".join(self._settings.input_allow),
                )
            else:
                log.warning(
                    "No readable keyboard devices were found in /dev/input; "
                    "waiting for a keyboard to appear"
                )
        return devices

    def _refresh_devices(self) -> None:
        """Pick up newly plugged keyboards and drop removed ones."""
        if _IMPORT_ERROR is not None or list_devices is None or InputDevice is None:
            return
        try:
            paths = list(list_devices())
        except Exception:
            return
        by_path = {getattr(device, "path", ""): device for device in self._devices}
        for path in paths:
            if path in by_path:
                continue
            try:
                device = InputDevice(path)
            except (PermissionError, OSError):
                continue
            except Exception:
                continue
            try:
                if _is_keyboard(device) and self._device_allowed(device):
                    self._devices.append(device)
                    by_path[path] = device
                    log.info("Linux keyboard added: %s (%s)", device.name, device.path)
                else:
                    device.close()
            except Exception:
                try:
                    device.close()
                except Exception:
                    pass

        existing = set(paths)
        for device in list(self._devices):
            path = getattr(device, "path", "")
            if path in existing and self._device_allowed(device):
                continue
            self._forget_device(str(path))
            try:
                self._devices.remove(device)
            except ValueError:
                pass
            try:
                device.close()
            except Exception:
                pass
            log.info("Linux keyboard removed: %s", path)

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        self._modifier_holders.clear()
        self._pressed.clear()
        self._sounded.clear()
        self._last_play.clear()
        self._last_repeat_play.clear()
        self._last_activity = None
        self._devices = self._open_devices()
        self._thread = threading.Thread(
            target=self._run, name="MechKeysEvdevHook", daemon=True
        )
        self._thread.start()
        log.info("Linux evdev keyboard hook started (%d devices)", len(self._devices))

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
        for device in list(self._devices):
            try:
                device.close()
            except Exception:
                pass
        self._devices.clear()
        self._modifier_holders.clear()
        self._pressed.clear()
        self._sounded.clear()
        self._last_play.clear()
        self._last_repeat_play.clear()
        self._last_activity = None
        log.info("Linux evdev keyboard hook stopped")

    def _run(self) -> None:
        last_scan = 0.0
        while not self._stop_event.is_set():
            now = time.monotonic()
            if now - last_scan >= 3.0:
                self._refresh_devices()
                last_scan = now
            if not self._devices:
                # Keep the thread alive: a keyboard may be plugged in later.
                self._stop_event.wait(0.2)
                continue
            try:
                ready, _, _ = select.select(self._devices, [], [], 0.2)
            except (OSError, ValueError):
                if not self._stop_event.is_set():
                    self._refresh_devices()
                self._stop_event.wait(0.2)
                continue
            for device in ready:
                try:
                    while True:
                        event = device.read_one()
                        if event is None:
                            break
                        if event.type != ecodes.EV_KEY:
                            continue
                        self._handle(device, int(event.code), int(event.value))
                except OSError:
                    log.warning("Keyboard device disappeared: %s", device.path)
                    self._forget_device(str(getattr(device, "path", "")))
                    try:
                        self._devices.remove(device)
                    except ValueError:
                        pass
                    try:
                        device.close()
                    except Exception:
                        pass
                except Exception:
                    log.exception("Linux keyboard event failed")

    def _expire_stale_modifiers(self, now: float | None = None) -> None:
        """Drop modifier state after a long event gap (P3-21).

        Devices that vanish without a remove event can leave a modifier held
        forever. Clearing after several minutes of silence restores hotkeys
        without affecting normal typing or a genuinely held chord.
        """
        current = time.monotonic() if now is None else now
        previous = self._last_activity
        self._last_activity = current
        if (
            previous is not None
            and current - previous >= MODIFIER_STALE_SECONDS
            and self._modifier_holders
        ):
            log.info("Clearing stale keyboard modifier state after idle")
            self._modifier_holders.clear()

    def _handle(self, device, code: int, value: int) -> None:
        self._expire_stale_modifiers()
        key = (getattr(device, "path", ""), code)
        if value == 2:  # kernel auto-repeat
            if self._settings.hold_repeat:
                self._play_repeat(key, code)
            return
        if value == 1:
            self._press(device, key, code)
        elif value == 0:
            self._release(device, key, code)

    def _press(self, device, key: tuple[str, int], code: int) -> None:
        modifier = modifier_evdev(code)
        if modifier:
            self._modifier_holders.setdefault(modifier, set()).add(key)

        now = time.perf_counter()
        if key in self._pressed:
            # Some devices emit press events for repeats instead of value 2.
            if now - self._pressed[key] < REPEAT_WINDOW_SECONDS:
                if self._settings.hold_repeat:
                    self._play_repeat(key, code)
                return
        self._pressed[key] = now
        self._last_repeat_play.pop(key, None)

        settings = self._settings
        if not modifier:
            action = self._match_hotkey(code, settings)
            if action is not None:
                log.debug("Hotkey pressed: %s", action)
                try:
                    self._dispatch(action)
                except Exception:
                    log.exception("Hotkey handler failed")
                return

        category = classify_evdev(code)
        if category is None:
            return
        last_play = self._last_play.get(key)
        if (
            last_play is not None
            and (now - last_play) * 1000.0 < settings.min_interval_ms
        ):
            return
        self._last_play[key] = now

        key_name = w3c_evdev_name(code)
        try:
            self._on_sound(category, key_name)
        except Exception:
            if now - self._last_error_log > 5.0:
                self._last_error_log = now
                log.exception("Could not play key sound")
        else:
            self._sounded[key] = _SoundedKey(category, key_name)

    def _play_repeat(self, key: tuple[str, int], code: int) -> None:
        category = classify_evdev(code)
        if category is None:
            return
        now = time.perf_counter()
        interval = max(0.02, float(self._settings.hold_repeat_ms) / 1000.0)
        last = self._last_repeat_play.get(key)
        if last is not None and now - last < interval:
            return
        self._last_repeat_play[key] = now
        key_name = w3c_evdev_name(code)
        try:
            self._on_sound(category, key_name)
        except Exception:
            if now - self._last_error_log > 5.0:
                self._last_error_log = now
                log.exception("Could not play repeat sound")
        else:
            self._sounded[key] = _SoundedKey(category, key_name)

    def _match_hotkey(self, code: int, settings: HookSettings) -> str | None:
        modifiers = set(self._modifier_holders)
        for binding in settings.bindings:
            required_modifiers, hotkey_key = binding.hotkey
            if modifiers == set(required_modifiers) and _hotkey_matches(
                code, hotkey_key
            ):
                return binding.action
        if settings.hotkey:
            required_modifiers, hotkey_key = settings.hotkey
            if modifiers == set(required_modifiers) and _hotkey_matches(
                code, hotkey_key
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

    def _release(self, device, key: tuple[str, int], code: int) -> None:
        modifier = modifier_evdev(code)
        if modifier:
            holders = self._modifier_holders.get(modifier)
            if holders is not None:
                holders.discard(key)
                if not holders:
                    self._modifier_holders.pop(modifier, None)
        self._pressed.pop(key, None)
        self._last_repeat_play.pop(key, None)
        sounded = self._sounded.pop(key, None)
        if sounded is not None and self._on_key_up is not None:
            try:
                self._on_key_up(sounded.category, sounded.key_name)
            except Exception:
                now = time.perf_counter()
                if now - self._last_error_log > 5.0:
                    self._last_error_log = now
                    log.exception("Could not play key-up sound")
