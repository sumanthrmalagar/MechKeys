"""Optional mouse button and wheel sounds.

The Windows backend uses pynput's mouse listener. The Linux backend reads the
same evdev devices as the keyboard hook, so it also works on Wayland. Mouse
sounds are opt-in; keyboard-only users never start a listener.
"""

from __future__ import annotations

import logging
import select
import sys
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

MOUSE_SOUNDS = (
    "mouse_left",
    "mouse_right",
    "mouse_middle",
    "mouse_side",
    "mouse_wheel_up",
    "mouse_wheel_down",
)

# pynput names buttons "Button.left" etc.; plain names make this easy to test.
_BUTTON_NAMES = {
    "left": "mouse_left",
    "button.left": "mouse_left",
    "right": "mouse_right",
    "button.right": "mouse_right",
    "middle": "mouse_middle",
    "button.middle": "mouse_middle",
    "x1": "mouse_side",
    "x2": "mouse_side",
    "button.x1": "mouse_side",
    "button.x2": "mouse_side",
    "back": "mouse_side",
    "forward": "mouse_side",
}


def sound_for_button(button: object) -> str | None:
    """Map a pynput/evdev button name to a sound category."""
    name = str(button).strip().casefold()
    if name.startswith("button."):
        name = name[7:]
    return _BUTTON_NAMES.get(name)


def sound_for_wheel(dx: float = 0.0, dy: float = 0.0) -> str | None:
    """Map wheel deltas to a sound category (vertical wins over horizontal)."""
    try:
        x = float(dx)
        y = float(dy)
    except (TypeError, ValueError):
        return None
    if y > 0:
        return "mouse_wheel_up"
    if y < 0:
        return "mouse_wheel_down"
    if x > 0:
        return "mouse_wheel_up"
    if x < 0:
        return "mouse_wheel_down"
    return None


class PynputMouseRouter:
    """Windows mouse listener (also usable on X11 when pynput supports it)."""

    def __init__(self, on_sound: Callable[[str], None]):
        self._on_sound = on_sound
        self._listener = None
        self._last_play: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        listener = self._listener
        return bool(listener and listener.is_alive())

    def start(self) -> None:
        if self.running:
            return
        from pynput import mouse

        listener = mouse.Listener(
            on_click=self._on_click, on_scroll=self._on_scroll
        )
        if listener is None:
            raise RuntimeError("Could not create the mouse listener")
        listener.daemon = True
        listener.name = "MechKeysMouseHook"
        listener.start()
        self._listener = listener
        log.info("Mouse sound listener started")

    def stop(self) -> None:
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
        log.info("Mouse sound listener stopped")

    def _play(self, sound: str | None) -> None:
        if not sound:
            return
        # Coalesce duplicate press events some drivers emit for one click.
        now = time.perf_counter()
        with self._lock:
            last = self._last_play.get(sound, 0.0)
            if now - last < 0.02:
                return
            self._last_play[sound] = now
        try:
            self._on_sound(sound)
        except Exception:
            log.exception("Could not play mouse sound")

    def _on_click(self, x, y, button, pressed) -> None:
        if pressed:
            self._play(sound_for_button(button))

    def _on_scroll(self, x, y, dx, dy) -> None:
        self._play(sound_for_wheel(dx, dy))


class LinuxMouseRouter:
    """evdev mouse listener with the same reconnect behaviour as the keyboard."""

    def __init__(self, on_sound: Callable[[str], None]):
        self._on_sound = on_sound
        self._devices: list = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_play: dict[str, float] = {}
        self._lock = threading.Lock()
        self._evdev_warned = False

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.running:
            return
        try:
            from evdev import InputDevice  # noqa: F401
        except Exception as exc:
            raise RuntimeError(
                "Mouse sounds on Linux need the evdev package. "
                "Install it with: sudo apt install python3-evdev"
            ) from exc
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="MechKeysEvdevMouse", daemon=True
        )
        self._thread.start()
        log.info("Linux evdev mouse listener started")

    def stop(self) -> None:
        self._stop.set()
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
        log.info("Linux evdev mouse listener stopped")

    def _open_devices(self) -> None:
        try:
            from evdev import InputDevice, ecodes, list_devices
        except Exception as exc:
            if not self._evdev_warned:
                log.warning("Mouse sounds need the evdev package on Linux: %s", exc)
                self._evdev_warned = True
            return
        known = {getattr(device, "path", "") for device in self._devices}
        for path in list(list_devices()):
            if path in known:
                continue
            try:
                device = InputDevice(path)
            except (PermissionError, OSError):
                continue
            except Exception:
                continue
            try:
                capabilities = device.capabilities(verbose=False)
                keys = set(capabilities.get(ecodes.EV_KEY, []))
                rel = set(capabilities.get(ecodes.EV_REL, []))
                buttons = {
                    int(getattr(ecodes, name))
                    for name in (
                        "BTN_LEFT",
                        "BTN_RIGHT",
                        "BTN_MIDDLE",
                        "BTN_SIDE",
                        "BTN_EXTRA",
                    )
                    if hasattr(ecodes, name)
                }
                if keys & buttons or ecodes.REL_WHEEL in rel:
                    self._devices.append(device)
                    log.info("Linux mouse: %s (%s)", device.name, device.path)
                    continue
            except Exception:
                pass
            try:
                device.close()
            except Exception:
                pass

    def _run(self) -> None:
        last_scan = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_scan >= 3.0:
                self._refresh()
                last_scan = now
            if not self._devices:
                self._stop.wait(0.5)
                continue
            try:
                ready, _, _ = select.select(self._devices, [], [], 0.5)
            except (OSError, ValueError):
                self._drop_all()
                continue
            for device in ready:
                try:
                    while True:
                        event = device.read_one()
                        if event is None:
                            break
                        self._handle(event)
                except OSError:
                    self._drop(device)
                except Exception:
                    log.exception("Linux mouse event failed")

    def _handle(self, event) -> None:
        try:
            from evdev import ecodes
        except Exception:
            return
        if event.type == ecodes.EV_KEY and int(event.value) == 1:
            code = int(event.code)
            for name, sound in (
                ("BTN_LEFT", "mouse_left"),
                ("BTN_RIGHT", "mouse_right"),
                ("BTN_MIDDLE", "mouse_middle"),
                ("BTN_SIDE", "mouse_side"),
                ("BTN_EXTRA", "mouse_side"),
            ):
                if hasattr(ecodes, name) and code == int(getattr(ecodes, name)):
                    self._play(sound)
                    return
        elif event.type == ecodes.EV_REL:
            code = int(event.code)
            if code == int(getattr(ecodes, "REL_WHEEL", -1)):
                self._play("mouse_wheel_up" if int(event.value) > 0 else "mouse_wheel_down")
            elif code == int(getattr(ecodes, "REL_HWHEEL", -999)):
                self._play("mouse_wheel_up" if int(event.value) > 0 else "mouse_wheel_down")

    def _play(self, sound: str) -> None:
        now = time.perf_counter()
        with self._lock:
            if now - self._last_play.get(sound, 0.0) < 0.02:
                return
            self._last_play[sound] = now
        try:
            self._on_sound(sound)
        except Exception:
            log.exception("Could not play mouse sound")

    def _drop(self, device) -> None:
        try:
            self._devices.remove(device)
        except ValueError:
            pass
        try:
            device.close()
        except Exception:
            pass

    def _drop_all(self) -> None:
        for device in list(self._devices):
            self._drop(device)

    def _refresh(self) -> None:
        self._open_devices()
        try:
            from evdev import list_devices

            existing = set(list_devices())
        except Exception:
            return
        for device in list(self._devices):
            if getattr(device, "path", "") not in existing:
                self._drop(device)


def create_mouse_router(on_sound: Callable[[str], None]):
    """Create the native mouse backend for this platform."""
    if sys.platform.startswith("linux"):
        return LinuxMouseRouter(on_sound)
    return PynputMouseRouter(on_sound)
