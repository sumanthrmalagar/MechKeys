"""Tests for smooth voice eviction, Windows Raw Input and mic auto-mute."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from urllib.parse import quote

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.audio import AudioEngine
from mechkeys.config import config_from_dict
from mechkeys.hook import HookSettings, parse_hotkey
from mechkeys.mic_activity import (
    MicWatcher,
    alsa_status_is_running,
    pulse_source_outputs,
    wanted_mic_mute,
)
from mechkeys.windows_input import (
    MODIFIER_STALE_SECONDS,
    RawKeyEvent,
    WindowsInputRouter,
    classify_code,
    device_allowed,
    hotkey_key_for_code,
    map_vk_to_code,
    next_failure_count,
    parse_worker_line,
    restart_delay,
    worker_action,
)


class VoiceEvictionTests(unittest.TestCase):
    def _engine(self, voices: int):
        engine = AudioEngine(Path("."), random_pitch=0.0)
        engine._stream_rate = 48000
        sample = np.full((4800, 2), 0.05, dtype=np.float32)
        engine._voices = [[sample, 0, 1.0, 1.0, 0, 0] for _ in range(voices)]
        return engine

    def test_overflow_marks_voices_and_fades_before_removal(self):
        engine = self._engine(60)
        out = np.zeros((64, 2), dtype=np.float32)
        engine._callback(out, 64, None, None)
        self.assertEqual(engine._evictions, 12)
        self.assertEqual(len(engine._voices), 60)
        self.assertTrue(np.any(out))

        # Run past the 10 ms curve and confirm the evicted voices are gone.
        for _ in range(10):
            engine._callback(out, 64, None, None)
        self.assertLessEqual(len(engine._voices), 48)

    def test_no_overflow_keeps_voices_unchanged(self):
        engine = self._engine(3)
        out = np.zeros((64, 2), dtype=np.float32)
        engine._callback(out, 64, None, None)
        self.assertEqual(engine._evictions, 0)
        self.assertEqual(len(engine._voices), 3)


class WindowsMappingTests(unittest.TestCase):
    def test_letters_specials_modifiers_and_media(self):
        self.assertEqual(map_vk_to_code(0x41, 0x1E, False), "KeyA")
        self.assertEqual(map_vk_to_code(0x31, 0x02, False), "Digit1")
        self.assertEqual(map_vk_to_code(0x70, 0x3B, False), "F1")
        self.assertEqual(map_vk_to_code(0x0D, 0x1C, True), "NumpadEnter")
        self.assertEqual(map_vk_to_code(0xA3, 0x1D, True), "ControlRight")
        self.assertEqual(map_vk_to_code(0x2C, 0x37, True), "PrintScreen")
        self.assertEqual(map_vk_to_code(0xAF, 0x30, True), "AudioVolumeUp")
        self.assertIsNone(map_vk_to_code(0xFF, 0, False))

    def test_categories_and_hotkey_names(self):
        self.assertEqual(classify_code("KeyA"), "regular")
        self.assertEqual(classify_code("ShiftLeft"), "shift")
        self.assertEqual(classify_code("Numpad5"), "numpad")
        self.assertEqual(classify_code("MediaPlayPause"), "media")
        self.assertEqual(hotkey_key_for_code("F9"), "f9")
        self.assertEqual(hotkey_key_for_code("Space"), "space")
        self.assertEqual(hotkey_key_for_code("ArrowUp"), "up")
        self.assertIsNone(hotkey_key_for_code("ShiftLeft"))

    def test_worker_wire_and_device_filter(self):
        path = r"\\?\HID#VID_046D&PID_C31C#8&1234&0&0000"
        event = parse_worker_line(
            f"K\t{quote(path, safe='')}\tKeyA\tdown\n"
        )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual(event.device, path)
        self.assertEqual(event.code, "KeyA")
        self.assertEqual(event.action, "down")
        self.assertIsNone(parse_worker_line("M\tx\tMouseLeft\tdown"))
        self.assertIsNone(parse_worker_line("K\tx\tKeyA\tsideways"))

        self.assertTrue(device_allowed(path, ("VID_046D",), ()))
        self.assertFalse(
            device_allowed(path, ("VID_046D",), ("C31C",))
        )
        self.assertTrue(device_allowed(path, (), ("KEYBOARD",)))
        self.assertTrue(device_allowed("-", ("VID_046D",), ()))

    def test_restart_backoff(self):
        self.assertEqual(restart_delay(0), 1.0)
        self.assertEqual(restart_delay(1), 1.0)
        self.assertEqual(restart_delay(2), 2.0)
        self.assertEqual(restart_delay(3), 4.0)
        self.assertEqual(restart_delay(4), 8.0)
        self.assertEqual(restart_delay(9), 8.0)
        self.assertEqual(next_failure_count(3, 1.0), 4)
        self.assertEqual(next_failure_count(4, 31.0), 0)


class RawRouterTests(unittest.TestCase):
    def _router(self, settings=None, excluded=False):
        sounds = []
        releases = []
        actions = []
        settings = settings or HookSettings(
            min_interval_ms=0, hold_repeat=True, hold_repeat_ms=10
        )
        if excluded:
            settings = HookSettings(
                min_interval_ms=0,
                input_exclude=("BLOCKED",),
            )
        router = WindowsInputRouter(
            on_sound=lambda kind, key=None: sounds.append((kind, key)),
            on_toggle=lambda: actions.append("toggle"),
            settings=settings,
            on_key_up=lambda kind, key=None: releases.append((kind, key)),
            on_action=actions.append,
        )
        return router, sounds, releases, actions

    def test_press_repeat_and_release(self):
        router, sounds, releases, _ = self._router()
        router._on_event(RawKeyEvent("keyboard", "KeyA", "down"))
        router._on_event(RawKeyEvent("keyboard", "KeyA", "repeat"))
        router._on_event(RawKeyEvent("keyboard", "KeyA", "up"))
        self.assertEqual(sounds, [("regular", "KeyA"), ("regular", "KeyA")])
        self.assertEqual(releases, [("regular", "KeyA")])

    def test_device_filter_blocks_press_repeat_and_release(self):
        router, sounds, releases, _ = self._router(excluded=True)
        for action in ("down", "repeat", "up"):
            router._on_event(RawKeyEvent("BLOCKED-KEYBOARD", "KeyA", action))
        self.assertEqual(sounds, [])
        self.assertEqual(releases, [])

    def test_hotkey_matches_raw_codes(self):
        router, sounds, _, actions = self._router(
            HookSettings(
                hotkey=parse_hotkey("ctrl+alt+m"),
                min_interval_ms=0,
            )
        )
        router._on_event(RawKeyEvent("kb", "ControlLeft", "down"))
        router._on_event(RawKeyEvent("kb", "AltLeft", "down"))
        router._on_event(RawKeyEvent("kb", "KeyM", "down"))
        self.assertEqual(actions, ["toggle"])
        self.assertNotIn(("regular", "KeyM"), sounds)

    def test_two_keyboards_keep_independent_key_state(self):
        router, sounds, releases, _ = self._router()
        router._on_event(RawKeyEvent("kb1", "KeyA", "down"))
        router._on_event(RawKeyEvent("kb2", "KeyA", "down"))
        self.assertEqual(
            sounds, [("regular", "KeyA"), ("regular", "KeyA")]
        )
        router._on_event(RawKeyEvent("kb1", "KeyA", "up"))
        self.assertEqual(releases, [("regular", "KeyA")])
        router._on_event(RawKeyEvent("kb2", "KeyA", "up"))
        self.assertEqual(len(releases), 2)

    def test_stale_modifiers_are_cleared_after_idle(self):
        router, _, _, _ = self._router()
        router._last_event_time = (
            time.monotonic() - MODIFIER_STALE_SECONDS - 1.0
        )
        router._modifier_holders["ctrl"] = {("kb", "ControlLeft")}
        router._on_event(RawKeyEvent("kb", "KeyA", "down"))
        self.assertEqual(router._modifier_holders, {})

    def test_worker_repeat_state_is_per_device(self):
        key = ("kb1", "KeyA")
        pressed = {key}
        last_make = {key: 10.0}
        self.assertEqual(worker_action(key, pressed, last_make, 10.5), "repeat")
        self.assertEqual(
            worker_action(("kb2", "KeyA"), pressed, last_make, 10.5), "down"
        )


class MicActivityTests(unittest.TestCase):
    def test_wanted_state(self):
        self.assertFalse(wanted_mic_mute(False, True))
        self.assertTrue(wanted_mic_mute(True, True))
        self.assertFalse(wanted_mic_mute(True, False))

    def test_pulse_parser(self):
        text = """
Source Output #1
    Source: alsa_input.pci-0000_00_1f.3.analog-stereo
    Corked: no
    application.name = "Zoom"
Source Output #2
    Source: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
    Corked: no
"""
        outputs = pulse_source_outputs(text)
        self.assertEqual(len(outputs), 2)
        self.assertEqual(outputs[0]["application"], "Zoom")
        self.assertEqual(outputs[1]["source"].split(".")[-1], "monitor")

    def test_alsa_status(self):
        self.assertTrue(alsa_status_is_running("state: RUNNING\n"))
        self.assertFalse(alsa_status_is_running("state: PREPARED\n"))

    def test_watcher_reports_transitions(self):
        events = []
        state = {"in_use": False}

        class Detector:
            def microphone_in_use(self):
                return state["in_use"]

            def close(self):
                pass

        watcher = MicWatcher(
            lambda: True,
            events.append,
            interval=0.01,
            detector=Detector(),
        )
        watcher.start()
        state["in_use"] = True
        deadline = time.time() + 2.0
        while not events and time.time() < deadline:
            time.sleep(0.01)
        state["in_use"] = False
        deadline = time.time() + 2.0
        while len(events) < 2 and time.time() < deadline:
            time.sleep(0.01)
        watcher.stop()
        self.assertEqual(events, [True, False])


class ConfigInputTests(unittest.TestCase):
    def test_new_input_fields_roundtrip(self):
        config = config_from_dict(
            {
                "schema": 4,
                "windows_raw_input": False,
                "mic_mute_enabled": True,
                "trace_enabled": True,
            }
        )
        self.assertFalse(config.windows_raw_input)
        self.assertTrue(config.mic_mute_enabled)
        self.assertTrue(config.trace_enabled)
        data = config.to_dict()
        self.assertFalse(data["windows_raw_input"])
        self.assertTrue(data["mic_mute_enabled"])
        self.assertTrue(data["trace_enabled"])


if __name__ == "__main__":
    unittest.main()
