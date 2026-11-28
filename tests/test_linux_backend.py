"""Linux evdev backend tests using a fake evdev module (runs on any OS)."""

from __future__ import annotations

import os
import sys
import time
import types
import unittest
from unittest import mock

from mechkeys.hook import HookSettings, parse_hotkey


class _FakeEcodes:
    EV_KEY = 1

    def __init__(self):
        self._codes: dict[str, int] = {}

    def __getattr__(self, name: str) -> int:
        if name.startswith("KEY_") or name.startswith("EV_"):
            if name not in self._codes:
                self._codes[name] = 1000 + len(self._codes)
            return self._codes[name]
        raise AttributeError(name)


class _FakeDevice:
    def __init__(self, path: str):
        self.path = path
        self.name = "Fake Keyboard"
        self.events: list[types.SimpleNamespace] = []
        self._read_fd, self._write_fd = os.pipe()

    def fileno(self):
        return self._read_fd

    def capabilities(self, verbose: bool = False):
        return {1: [ecodes.KEY_A, ecodes.KEY_SPACE, ecodes.KEY_ENTER]}

    def read_one(self):
        return self.events.pop(0) if self.events else None

    def close(self):
        for fd in (self._read_fd, self._write_fd):
            try:
                os.close(fd)
            except OSError:
                pass


ecodes = _FakeEcodes()
fake_evdev = types.ModuleType("evdev")
fake_evdev.ecodes = ecodes
fake_evdev.InputDevice = _FakeDevice
fake_evdev.list_devices = lambda: ["/dev/input/event0"]


class LinuxBackendTests(unittest.TestCase):
    def setUp(self):
        self._modules = mock.patch.dict(
            sys.modules, {"evdev": fake_evdev}, clear=False
        )
        self._modules.start()
        sys.modules.pop("mechkeys.linux_hook", None)
        from mechkeys import linux_hook

        self.linux_hook = linux_hook

    def tearDown(self):
        sys.modules.pop("mechkeys.linux_hook", None)
        self._modules.stop()

    def test_device_allow_and_exclude_filters(self):
        game = self.linux_hook
        router = game.LinuxKeyRouter(lambda *args: None, lambda: None)
        device = types.SimpleNamespace(
            path="/dev/input/event7", name="USB Keyboard"
        )
        router.update_settings(HookSettings(input_allow=("usb",)))
        self.assertTrue(router._device_allowed(device))
        router.update_settings(
            HookSettings(input_allow=("usb",), input_exclude=("keyboard",))
        )
        self.assertFalse(router._device_allowed(device))
        router.update_settings(HookSettings(input_allow=("bluetooth",)))
        self.assertFalse(router._device_allowed(device))
        router.update_settings(HookSettings())
        self.assertTrue(router._device_allowed(device))

    def test_hook_thread_survives_when_every_keyboard_disappears(self):
        game = self.linux_hook
        router = game.LinuxKeyRouter(lambda *args: None, lambda: None)
        with mock.patch.object(router, "_open_devices", return_value=[]):
            with mock.patch.object(router, "_refresh_devices", return_value=None):
                router.start()
                try:
                    time.sleep(0.25)
                    self.assertTrue(router.is_running)
                    self.assertEqual(router._devices, [])
                finally:
                    router.stop()

    def test_key_mapping(self):
        game = self.linux_hook
        self.assertEqual(game.classify_evdev(ecodes.KEY_A), "regular")
        self.assertEqual(game.w3c_evdev_name(ecodes.KEY_A), "KeyA")
        self.assertEqual(game.classify_evdev(ecodes.KEY_SPACE), "space")
        self.assertEqual(game.w3c_evdev_name(ecodes.KEY_SPACE), "Space")
        self.assertEqual(game.classify_evdev(ecodes.KEY_LEFTSHIFT), "shift")
        self.assertEqual(game.w3c_evdev_name(ecodes.KEY_LEFTSHIFT), "ShiftLeft")
        self.assertEqual(game.classify_evdev(ecodes.KEY_F9), "function")
        self.assertEqual(game.w3c_evdev_name(ecodes.KEY_F9), "F9")
        self.assertEqual(game.classify_evdev(ecodes.KEY_KP5), "numpad")
        self.assertEqual(game.w3c_evdev_name(ecodes.KEY_KP5), "Numpad5")
        self.assertEqual(game.modifier_evdev(ecodes.KEY_LEFTCTRL), "ctrl")

    def test_press_and_release_events(self):
        events = []
        router = self.linux_hook.LinuxKeyRouter(
            on_sound=lambda kind, key=None: events.append(("down", kind, key)),
            on_toggle=lambda: None,
            on_key_up=lambda kind, key=None: events.append(("up", kind, key)),
            settings=HookSettings(min_interval_ms=0),
        )
        device = _FakeDevice("/dev/input/event0")
        router._handle(device, ecodes.KEY_A, 1)
        router._handle(device, ecodes.KEY_A, 2)  # kernel repeat
        router._handle(device, ecodes.KEY_A, 0)
        self.assertEqual(
            events,
            [("down", "regular", "KeyA"), ("up", "regular", "KeyA")],
        )

    def test_hotkey_suppresses_key_sound(self):
        toggles = []
        sounds = []
        router = self.linux_hook.LinuxKeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(
                hotkey=parse_hotkey("ctrl+alt+f9"), min_interval_ms=0
            ),
        )
        device = _FakeDevice("/dev/input/event0")
        for code in (ecodes.KEY_LEFTCTRL, ecodes.KEY_LEFTALT, ecodes.KEY_F9):
            router._handle(device, code, 1)
        self.assertEqual(toggles, [1])
        self.assertEqual(sounds, ["ctrl", "alt"])

    def test_hotkey_survives_duplicate_modifier_release(self):
        toggles = []
        sounds = []
        router = self.linux_hook.LinuxKeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(
                hotkey=parse_hotkey("ctrl+alt+f9"), min_interval_ms=0
            ),
        )
        device = _FakeDevice("/dev/input/event0")
        for code in (ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL):
            router._handle(device, code, 1)
        router._handle(device, ecodes.KEY_LEFTCTRL, 0)
        for code in (ecodes.KEY_LEFTALT, ecodes.KEY_F9):
            router._handle(device, code, 1)
        self.assertEqual(toggles, [1])
        self.assertEqual(sounds, ["ctrl", "ctrl", "alt"])

    def test_removed_device_does_not_leave_modifiers_held(self):
        toggles = []
        router = self.linux_hook.LinuxKeyRouter(
            on_sound=lambda kind, key=None: None,
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(
                hotkey=parse_hotkey("ctrl+alt+f9"), min_interval_ms=0
            ),
        )
        device = _FakeDevice("/dev/input/event0")
        try:
            router._handle(device, ecodes.KEY_LEFTCTRL, 1)
            router._handle(device, ecodes.KEY_A, 1)
            router._forget_device(device.path)
            self.assertEqual(router._modifier_holders, {})
            self.assertEqual(router._pressed, {})

            # A stale Ctrl would make this chord match and toggle.
            router._handle(device, ecodes.KEY_LEFTALT, 1)
            router._handle(device, ecodes.KEY_F9, 1)
            self.assertEqual(toggles, [])
            router._handle(device, ecodes.KEY_F9, 0)
            router._handle(device, ecodes.KEY_LEFTALT, 0)

            for code in (
                ecodes.KEY_LEFTCTRL,
                ecodes.KEY_LEFTALT,
                ecodes.KEY_F9,
            ):
                router._handle(device, code, 1)
            self.assertEqual(toggles, [1])
        finally:
            device.close()

    def test_stale_modifier_state_recovers_after_idle(self):
        toggles = []
        router = self.linux_hook.LinuxKeyRouter(
            on_sound=lambda kind, key=None: None,
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(
                hotkey=parse_hotkey("ctrl+alt+f9"), min_interval_ms=0
            ),
        )
        device = _FakeDevice("/dev/input/event0")
        try:
            router._modifier_holders["ctrl"] = {(device.path, ecodes.KEY_LEFTCTRL)}
            router._last_activity = (
                time.monotonic() - self.linux_hook.MODIFIER_STALE_SECONDS - 1.0
            )
            router._handle(device, ecodes.KEY_A, 1)
            self.assertEqual(router._modifier_holders, {})
        finally:
            device.close()

    def test_start_and_stop_thread(self):
        router = self.linux_hook.LinuxKeyRouter(
            on_sound=lambda kind, key=None: None,
            on_toggle=lambda: None,
        )
        router.start()
        self.assertTrue(router.is_running)
        router.stop()
        self.assertFalse(router.is_running)

    def test_input_diagnostics(self):
        keyboards, total, error = self.linux_hook.input_diagnostics()
        self.assertEqual(keyboards, 1)
        self.assertEqual(total, 1)
        self.assertEqual(error, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
