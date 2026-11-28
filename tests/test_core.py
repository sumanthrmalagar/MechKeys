"""Unit tests for MechKeys (no audio device required)."""

from __future__ import annotations

import atexit
import json
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf
from pynput import keyboard

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.audio import AudioEngine, AudioError, SoundBank, _normalize_pack, _pitch_shift
from mechkeys.config import (
    Config,
    ConfigError,
    config_from_dict,
    load_config,
    parse_min_interval_ms,
    read_config,
    resolve_sounds_dir,
    save_config,
)
from mechkeys.hook import (
    HookSettings,
    KeyRouter,
    classify_key,
    key_id,
    parse_hotkey,
    w3c_key_name,
)
from mechkeys.icon import ensure_icons
from mechkeys.packs import DEFAULT_PACK_ID, PackLibrary
from mechkeys import startup, utils

PACKS = ROOT / "sounds" / "packs"


def _make_test_sound_pack() -> Path:
    """Build a tiny self-contained pack so audio tests don't depend on a
    specific bundled pack."""
    folder = Path(tempfile.mkdtemp(prefix="mechkeys-test-pack-"))
    atexit.register(shutil.rmtree, folder, True)
    rate = 44100
    rng = np.random.default_rng(7)
    t = np.arange(int(rate * 0.30)) / rate
    decay = np.exp(-t / 0.08)
    for index, name in enumerate(
        ("a", "b", "c", "d", "e", "f", "space", "enter", "backspace", "tab", "shift")
    ):
        tone = np.sin(2 * np.pi * (900 + 110 * index) * t)
        data = (0.6 * rng.standard_normal(t.size) + 0.4 * tone) * decay
        data = (data / np.max(np.abs(data)) * 0.6).astype(np.float32)
        sf.write(folder / f"{name}.wav", data, rate, subtype="PCM_16")
    return folder


SOUNDS = _make_test_sound_pack()


class ConfigTests(unittest.TestCase):
    def test_roundtrip_and_extra_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = Config(
                enabled=False,
                key_up=False,
                volume=0.42,
                hotkey="ctrl+shift+f8",
                sound_pack="cherry-mx-blue",
            )
            cfg.extra["custom"] = {"keep": True}
            save_config(cfg, path)
            loaded = read_config(path)
            self.assertFalse(loaded.enabled)
            self.assertFalse(loaded.key_up)
            self.assertAlmostEqual(loaded.volume, 0.42)
            self.assertEqual(loaded.hotkey, "ctrl+shift+f8")
            self.assertEqual(loaded.sound_pack, "cherry-mx-blue")
            self.assertEqual(loaded.extra["custom"], {"keep": True})

    def test_validation_clamps_and_defaults(self):
        cfg = config_from_dict(
            {
                "enabled": "yes",
                "volume": 5,
                "random_pitch": -2,
                "min_interval_ms": 99999,
                "hotkey": 42,
                "sounds_dir": None,
            }
        )
        self.assertTrue(cfg.enabled)  # non-bool falls back to default
        self.assertTrue(cfg.key_up)
        self.assertEqual(cfg.volume, 1.0)
        self.assertEqual(cfg.random_pitch, 0.0)
        self.assertEqual(cfg.min_interval_ms, 1000)
        self.assertEqual(cfg.hotkey, "ctrl+alt+f9")
        self.assertEqual(cfg.sound_pack, DEFAULT_PACK_ID)
        self.assertEqual(cfg.sounds_dir, "")
        self.assertEqual(cfg.output_device, "")

    def test_output_device_setting(self):
        cfg = config_from_dict({"output_device": "  SteelSeries  "})
        self.assertEqual(cfg.output_device, "SteelSeries")
        cfg = config_from_dict({"output_device": 123})
        self.assertEqual(cfg.output_device, "")

    def test_invalid_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{ not json", encoding="utf-8")
            with self.assertRaises(ConfigError):
                read_config(path)

    def test_invalid_config_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            original = "{ not json"
            path.write_text(original, encoding="utf-8")
            cfg = load_config(path)
            self.assertIsNotNone(cfg.load_error)
            with self.assertRaises(ConfigError):
                save_config(cfg, path)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_non_utf8_config_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            original = b"\xff\xfe{"
            path.write_bytes(original)
            cfg = load_config(path)
            self.assertIsNotNone(cfg.load_error)
            with self.assertRaises(ConfigError):
                save_config(cfg, path)
            self.assertEqual(path.read_bytes(), original)

    def test_parse_min_interval_ms_rejects_non_finite(self):
        self.assertEqual(parse_min_interval_ms("25"), 25)
        self.assertEqual(parse_min_interval_ms(" 25.9 "), 25)
        for value in ("inf", "-inf", "nan", "1e400", "nope", None):
            self.assertIsNone(parse_min_interval_ms(value), repr(value))

    def test_relative_sounds_dir(self):
        base = Path("C:/app")
        cfg = Config(sounds_dir="packs/cream")
        self.assertEqual(
            resolve_sounds_dir(cfg, base), (base / "packs" / "cream").resolve()
        )
        self.assertEqual(resolve_sounds_dir(Config(), base), (base / "sounds").resolve())


class PackLibraryTests(unittest.TestCase):
    def _library(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        library = PackLibrary(ROOT, Path(tmp.name) / "user-packs")
        library.scan()
        return library

    def test_bundled_packs_are_discovered(self):
        library = self._library()
        allowed = {
            line.strip()
            for line in (ROOT / "sounds" / "RELEASE_PACKS.txt").read_text(
                encoding="utf-8"
            ).splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
        self.assertEqual({pack.id for pack in library.packs}, allowed)
        self.assertEqual(library.errors, [])
        ids = [pack.id for pack in library.packs]
        self.assertEqual(len(ids), len(set(ids)))
        for pack in library.packs:
            self.assertTrue(pack.name)
            self.assertTrue(pack.folder.is_dir())
            self.assertGreater(pack.sample_count, 0)
            self.assertTrue(pack.license, pack.id)
            self.assertTrue(pack.author, pack.id)
            self.assertTrue(pack.source, pack.id)
            self.assertTrue(pack.license_url, pack.id)
            self.assertTrue(pack.attribution, pack.id)
            self.assertTrue(pack.copyright, pack.id)
            self.assertTrue(pack.verified, pack.id)
            self.assertIn("verified", pack.provenance.casefold(), pack.id)
            self.assertTrue(pack.verification_note, pack.id)
        self.assertIsNotNone(library.find("cherry-mx-blue"))
        self.assertIsNotNone(library.find("gateron-ink-red"))

    def test_default_and_configured_pack_resolution(self):
        library = self._library()
        self.assertEqual(library.resolve(Config()).id, DEFAULT_PACK_ID)
        cfg = Config(sound_pack="cherry-mx-blue")
        self.assertEqual(library.resolve(cfg).id, "cherry-mx-blue")

        cfg = Config(
            sound_pack="cherry-mx-blue",
            sounds_dir=str(PACKS / "cherry-mx-brown"),
        )
        # sounds_dir takes precedence; the folder's own manifest id is used.
        self.assertEqual(library.resolve(cfg).id, "cherry-mx-brown")

    def test_per_key_and_category_samples(self):
        library = self._library()
        pack = library.find("cherry-mx-blue")
        bank = SoundBank.load(pack.folder, 44100, pack)
        self.assertIn("KeyA", bank.down)
        self.assertIn("Space", bank.down)
        self.assertIn("ShiftLeft", bank.down)
        self.assertIn("regular", bank.down)
        self.assertIs(bank.choose("regular", "KeyA"), bank.get("KeyA"))
        self.assertIs(bank.choose("space", "Space"), bank.get("Space"))
        self.assertIsNotNone(bank.choose("regular"))

    def test_thock_style_config_is_supported(self):
        library = self._library()
        pack = library.find("gateron-ink-red")
        bank = SoundBank.load(pack.folder, 44100, pack)
        self.assertIn("default", bank.down)
        self.assertIn("space", bank.down)
        self.assertIn("enter", bank.down)
        self.assertIn("backspace", bank.down)
        self.assertIsNotNone(bank.choose("regular"))
        self.assertIsNotNone(bank.choose("regular", "KeyA"))

    def test_key_up_samples_are_loaded(self):
        library = self._library()
        pack = library.find("gateron-ink-red")
        self.assertTrue(pack.supports_key_up)
        bank = SoundBank.load(pack.folder, 44100, pack)
        for name in ("default", "space", "enter", "backspace"):
            self.assertIn(name, bank.up, name)
            self.assertIsNotNone(bank.choose_up(name))
        # A regular key without its own release sample falls back to default.
        self.assertIsNotNone(bank.choose_up("regular", "KeyA"))

    def test_pack_level_normalization_preserves_dynamics(self):
        library = self._library()
        pack = library.find("cherry-mx-blue")
        bank = SoundBank.load(pack.folder, 44100, pack)
        peaks = {
            name: float(np.max(np.abs(bank.down[name][0])))
            for name in ("regular", "space", "enter", "backspace")
        }
        self.assertLessEqual(max(peaks.values()), 0.91)
        self.assertGreater(max(peaks.values()), 0.85)
        self.assertGreater(max(peaks.values()) - min(peaks.values()), 0.01)

    def test_shared_down_up_sample_is_normalized_once(self):
        sample = np.zeros(64, dtype=np.float32)
        sample[0] = 0.5
        _normalize_pack({"space": [sample]}, {"space": [sample]}, "pack", 1.0)
        self.assertAlmostEqual(float(np.max(np.abs(sample))), 0.9, places=5)

        sample = np.zeros(64, dtype=np.float32)
        sample[0] = 0.5
        _normalize_pack({"space": [sample]}, {"space": [sample]}, "none", 0.5)
        self.assertAlmostEqual(float(np.max(np.abs(sample))), 0.25, places=5)

    def test_malformed_sounds_manifest_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            user = tmp / "user-packs"
            bad = user / "bad-pack"
            bad.mkdir(parents=True)
            (bad / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "bad-pack",
                        "name": "Bad Pack",
                        "sounds": {"regular": {"down": 5}},
                    }
                ),
                encoding="utf-8",
            )
            library = PackLibrary(tmp / "base", user)
            library.scan()
            self.assertIsNone(library.find("bad-pack"))
            self.assertTrue(library.errors)


class SoundTests(unittest.TestCase):
    def test_load_bank(self):
        bank = SoundBank.load(SOUNDS, 44100)
        self.assertEqual(bank.rate, 44100)
        self.assertEqual(bank.regular_names, ["a", "b", "c", "d", "e", "f"])
        for name in bank.regular_names + ["space", "enter", "backspace", "tab"]:
            sample = bank.get(name)
            self.assertIsNotNone(sample, name)
            self.assertEqual(sample.shape[1], 2)
            self.assertGreater(len(sample), 1000)
            peak = float(np.max(np.abs(sample)))
            self.assertLessEqual(peak, 0.91)
            self.assertGreater(peak, 0.85)

    def test_resample_to_stream_rate(self):
        bank = SoundBank.load(SOUNDS, 48000)
        self.assertEqual(bank.rate, 48000)
        self.assertGreater(len(bank.get("a")), 8000)

    def test_pitch_shift_length(self):
        sample = np.ones((1000, 2), dtype=np.float32)
        self.assertAlmostEqual(len(_pitch_shift(sample, 1.1)), 909, delta=1)
        self.assertAlmostEqual(len(_pitch_shift(sample, 0.9)), 1111, delta=1)
        self.assertIs(_pitch_shift(sample, 1.0), sample)

    def test_mixer_plays_and_clips_safely(self):
        engine = AudioEngine(SOUNDS, volume=0.8, random_pitch=0.0)
        engine._bank = SoundBank.load(SOUNDS, 44100)
        engine._stream = types.SimpleNamespace(active=True)
        engine.play("a")
        out = np.zeros((512, 2), dtype=np.float32)
        engine._callback(out, 512, None, None)
        self.assertGreater(float(np.max(np.abs(out))), 0.0)
        self.assertLessEqual(float(np.max(np.abs(out))), 1.0)

        # Queue many overlapping sounds; output must stay in range.
        for _ in range(80):
            engine.play("regular")
        out = np.zeros((512, 2), dtype=np.float32)
        engine._callback(out, 512, None, None)
        self.assertLessEqual(float(np.max(np.abs(out))), 1.0)

    def test_muted_engine_is_silent(self):
        engine = AudioEngine(SOUNDS, volume=0.8, random_pitch=0.0)
        engine._bank = SoundBank.load(SOUNDS, 44100)
        engine._stream = types.SimpleNamespace(active=True)
        engine.set_enabled_volume(0.8, False)
        engine.play("a")
        out = np.ones((512, 2), dtype=np.float32)
        engine._callback(out, 512, None, None)
        self.assertEqual(float(np.max(np.abs(out))), 0.0)

    def test_failed_device_switch_keeps_old_stream(self):
        engine = AudioEngine(SOUNDS, volume=0.8, random_pitch=0.0)
        old_stream = mock.Mock()
        engine._stream = old_stream
        engine._stream_rate = 48000
        engine._bank = SoundBank.load(SOUNDS, 48000)
        engine._device_hint = ""
        candidate = (
            None,
            {
                "name": "Broken",
                "default_samplerate": 48000,
                "max_output_channels": 2,
                "hostapi": 0,
            },
            "test",
        )
        with mock.patch.object(engine, "_candidate_devices", return_value=[candidate]):
            with mock.patch(
                "mechkeys.audio.sd.OutputStream",
                side_effect=RuntimeError("no device"),
            ):
                with self.assertRaises(AudioError):
                    engine.set_output_device("broken")
        self.assertIs(engine._stream, old_stream)
        self.assertEqual(engine._device_hint, "")

    def test_device_switch_stops_old_stream_after_success(self):
        engine = AudioEngine(SOUNDS, volume=0.8, random_pitch=0.0)
        old_stream = mock.Mock()
        old_stream.active = True
        engine._stream = old_stream
        engine._stream_rate = 44100
        engine._bank = SoundBank.load(SOUNDS, 44100)
        engine._device_hint = ""
        new_stream = mock.Mock()
        new_stream.latency = 0.01
        candidate = (
            None,
            {
                "name": "Fake",
                "default_samplerate": 48000,
                "max_output_channels": 2,
                "hostapi": 0,
            },
            "test",
        )
        with mock.patch.object(engine, "_candidate_devices", return_value=[candidate]):
            with mock.patch(
                "mechkeys.audio.sd.OutputStream", return_value=new_stream
            ):
                with mock.patch(
                    "mechkeys.audio.SoundBank.load", return_value=mock.Mock()
                ):
                    engine.set_output_device("Fake")
        self.assertIs(engine._stream, new_stream)
        self.assertEqual(engine._device_hint, "Fake")
        self.assertEqual(engine._stream_rate, 48000)
        old_stream.stop.assert_called_once()
        old_stream.close.assert_called_once()

    def test_device_switch_loads_bank_before_starting_new_stream(self):
        engine = AudioEngine(SOUNDS, volume=0.8, random_pitch=0.0)
        order = []
        old_stream = mock.Mock()
        old_stream.active = True
        old_stream.stop.side_effect = lambda: order.append("old_stop")
        engine._stream = old_stream
        engine._stream_rate = 44100
        engine._bank = SoundBank.load(SOUNDS, 44100)
        new_stream = mock.Mock()
        new_stream.start.side_effect = lambda: order.append("start")
        candidate = (
            None,
            {
                "name": "Fake",
                "default_samplerate": 48000,
                "max_output_channels": 2,
                "hostapi": 0,
            },
            "test",
        )
        with mock.patch.object(engine, "_candidate_devices", return_value=[candidate]):
            with mock.patch(
                "mechkeys.audio.sd.OutputStream", return_value=new_stream
            ):
                with mock.patch(
                    "mechkeys.audio.SoundBank.load",
                    side_effect=lambda *a, **k: order.append("load") or mock.Mock(),
                ):
                    engine.set_output_device("Fake")
        self.assertEqual(order, ["load", "old_stop", "start"])

    def test_special_and_fallback_samples(self):
        bank = SoundBank.load(SOUNDS, 44100)
        engine = AudioEngine(SOUNDS, volume=0.8, random_pitch=0.0)
        engine._bank = bank
        engine._stream = types.SimpleNamespace(active=True)

        engine.play("shift")
        sample, _, _ = engine._pending[0]
        self.assertIs(sample, bank.get("shift"))

        # Delete falls back to Backspace when the pack has no delete sample.
        engine._pending.clear()
        engine.play("delete")
        sample, _, _ = engine._pending[0]
        self.assertIs(sample, bank.get("backspace"))

        # Missing category samples fall back to the regular rotation.
        engine._pending.clear()
        engine.play("ctrl")
        sample, _, _ = engine._pending[0]
        self.assertTrue(
            any(sample is bank.get(name) for name in bank.regular_names)
        )


class HotkeyTests(unittest.TestCase):
    def test_parse_hotkey(self):
        self.assertEqual(parse_hotkey("ctrl+alt+m"), (frozenset({"ctrl", "alt"}), "m"))
        self.assertEqual(parse_hotkey(" Ctrl + Shift + F8 "), (frozenset({"ctrl", "shift"}), "f8"))
        self.assertIsNone(parse_hotkey("m"))
        self.assertIsNone(parse_hotkey("ctrl+alt+"))
        self.assertIsNone(parse_hotkey("ctrl+alt+ab"))
        self.assertIsNone(parse_hotkey("bogus+m"))
        self.assertIsNone(parse_hotkey(""))

    def test_classification(self):
        self.assertEqual(classify_key(keyboard.Key.space), "space")
        self.assertEqual(classify_key(keyboard.Key.enter), "enter")
        self.assertEqual(classify_key(keyboard.Key.backspace), "backspace")
        self.assertEqual(classify_key(keyboard.Key.delete), "delete")
        self.assertEqual(classify_key(keyboard.Key.tab), "tab")
        self.assertEqual(classify_key(keyboard.KeyCode.from_char("a")), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode.from_char("A")), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode.from_char("\x13")), None)
        self.assertEqual(classify_key(keyboard.Key.shift), "shift")
        self.assertEqual(classify_key(keyboard.Key.ctrl), "ctrl")
        self.assertEqual(classify_key(keyboard.Key.alt), "alt")
        self.assertEqual(classify_key(keyboard.Key.cmd), "win")
        self.assertEqual(classify_key(keyboard.Key.esc), "esc")
        self.assertEqual(classify_key(keyboard.Key.up), "arrow")
        self.assertEqual(classify_key(keyboard.Key.home), "nav")
        numpad5 = keyboard.KeyCode(vk=0x65, char="5")
        self.assertEqual(classify_key(numpad5), "numpad")
        self.assertEqual(w3c_key_name(numpad5), "Numpad5")
        self.assertEqual(classify_key(keyboard.Key.f8), "function")
        self.assertEqual(classify_key(keyboard.Key.caps_lock), "lock")
        self.assertEqual(classify_key(keyboard.Key.print_screen), "print_screen")
        self.assertEqual(classify_key(keyboard.Key.media_volume_up), "media")
        # Unknown physical VKs still click; VK_PACKET is Unicode input.
        self.assertEqual(classify_key(keyboard.KeyCode(vk=0x92, char=None)), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode(vk=0xE7, char=None)), None)
        self.assertEqual(key_id(keyboard.KeyCode.from_char("A")), "a")

    @unittest.skipUnless(sys.platform.startswith("win"), "Windows virtual-key mapping")
    def test_windows_vk_identifiers(self):
        # pynput exposes Windows VKs on Windows; other platforms use their own
        # key symbols, so these assertions only apply to the Windows backend.
        self.assertEqual(key_id(keyboard.Key.f8), "vk119")
        # Aliases must share an identifier so their releases always match.
        self.assertEqual(key_id(keyboard.Key.alt_r), key_id(keyboard.Key.alt_gr))

    def test_w3c_key_names(self):
        self.assertEqual(w3c_key_name(keyboard.KeyCode.from_char("a")), "KeyA")
        self.assertEqual(w3c_key_name(keyboard.KeyCode(vk=0x31, char="1")), "Digit1")
        self.assertEqual(w3c_key_name(keyboard.Key.space), "Space")
        self.assertEqual(w3c_key_name(keyboard.Key.enter), "Enter")
        self.assertEqual(w3c_key_name(keyboard.Key.shift), "ShiftLeft")
        self.assertEqual(w3c_key_name(keyboard.Key.ctrl), "ControlLeft")
        self.assertEqual(w3c_key_name(keyboard.Key.up), "ArrowUp")
        self.assertEqual(w3c_key_name(keyboard.Key.f8), "F8")
        self.assertEqual(w3c_key_name(keyboard.KeyCode(vk=0xBA, char=";")), "Semicolon")

    def test_router_forwards_key_names_and_key_up(self):
        events = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: events.append(("down", kind, key)),
            on_toggle=lambda: None,
            on_key_up=lambda kind, key=None: events.append(("up", kind, key)),
            settings=HookSettings(min_interval_ms=0),
        )
        router._on_press(keyboard.KeyCode.from_char("a"))
        router._on_release(keyboard.KeyCode.from_char("a"))
        router._on_press(keyboard.Key.space)
        router._on_release(keyboard.Key.space)
        self.assertEqual(
            events,
            [
                ("down", "regular", "KeyA"),
                ("up", "regular", "KeyA"),
                ("down", "space", "Space"),
                ("up", "space", "Space"),
            ],
        )

    def test_control_shortcuts_classify_as_regular(self):
        # Ctrl+C arrives as a control character, but the VK identifies C.
        ctrl_c = keyboard.KeyCode(vk=0x43, char="\x03")
        self.assertEqual(classify_key(ctrl_c), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode(vk=0x56, char="\x16")), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode(vk=0x5A, char="\x1a")), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode(vk=0x31, char="\x01")), "regular")
        self.assertEqual(classify_key(keyboard.KeyCode(vk=0xBA, char="\x1e")), "regular")
        # The identifier must not change when Ctrl is released before the key.
        self.assertEqual(key_id(ctrl_c), key_id(keyboard.KeyCode(vk=0x43, char="c")))

    def test_hotkey_fires_once_per_press(self):
        toggles = []
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(
                hotkey=parse_hotkey("ctrl+alt+m"), min_interval_ms=0
            ),
        )
        ctrl = keyboard.Key.ctrl_l
        alt = keyboard.Key.alt_l
        m = keyboard.KeyCode.from_char("m")

        router._on_press(ctrl)
        router._on_press(alt)
        router._on_press(m)
        self.assertEqual(toggles, [1])
        self.assertEqual(sounds, ["ctrl", "alt"])

        # Auto-repeat should not toggle or click repeatedly.
        router._on_press(m)
        self.assertEqual(toggles, [1])
        self.assertEqual(sounds, ["ctrl", "alt"])

        router._on_release(m)
        router._on_release(alt)
        router._on_release(ctrl)
        router._on_press(ctrl)
        router._on_press(alt)
        router._on_press(m)
        self.assertEqual(toggles, [1, 1])
        self.assertEqual(sounds, ["ctrl", "alt", "ctrl", "alt"])

    def test_hotkey_survives_duplicate_modifier_release(self):
        toggles = []
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(
                hotkey=parse_hotkey("ctrl+alt+f9"), min_interval_ms=0
            ),
        )
        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(keyboard.Key.ctrl_r)
        router._on_release(keyboard.Key.ctrl_l)
        router._on_press(keyboard.Key.alt_l)
        router._on_press(keyboard.Key.f9)
        self.assertEqual(toggles, [1])
        self.assertEqual(sounds, ["ctrl", "ctrl", "alt"])

    def test_hotkey_matches_vk_when_altgr_changes_char(self):
        toggles = []
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: toggles.append(1),
            settings=HookSettings(hotkey=parse_hotkey("ctrl+alt+m")),
        )
        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(keyboard.Key.alt_l)
        # Ctrl+Alt acts as AltGr, so the character may no longer be "m".
        router._on_press(keyboard.KeyCode(vk=0x4D, char="?"))
        self.assertEqual(toggles, [1])
        self.assertEqual(sounds, ["ctrl", "alt"])

    def test_typing_sounds(self):
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: None,
            settings=HookSettings(min_interval_ms=0),
        )
        for key in (
            keyboard.KeyCode.from_char("a"),
            keyboard.Key.space,
            keyboard.Key.enter,
            keyboard.Key.backspace,
            keyboard.Key.delete,
            keyboard.Key.tab,
            keyboard.Key.shift,
            keyboard.Key.ctrl,
            keyboard.Key.alt,
            keyboard.Key.cmd,
            keyboard.Key.up,
            keyboard.Key.esc,
            keyboard.Key.f8,
        ):
            router._on_press(key)
        self.assertEqual(
            sounds,
            [
                "regular",
                "space",
                "enter",
                "backspace",
                "delete",
                "tab",
                "shift",
                "ctrl",
                "alt",
                "win",
                "arrow",
                "esc",
                "function",
            ],
        )

    def test_chord_keys_are_not_rate_limited(self):
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: None,
            settings=HookSettings(min_interval_ms=10),
        )
        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(keyboard.KeyCode(vk=0x43, char="\x03"))
        self.assertEqual(sounds, ["ctrl", "regular"])

    def test_control_shortcut_releases_cleanly(self):
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: None,
            settings=HookSettings(min_interval_ms=0),
        )
        ctrl_c_press = keyboard.KeyCode(vk=0x43, char="\x03")
        ctrl_c_release = keyboard.KeyCode(vk=0x43, char="c")

        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(ctrl_c_press)
        # Release Ctrl first, as many users do. The C release now reports "c".
        router._on_release(keyboard.Key.ctrl_l)
        router._on_release(ctrl_c_release)

        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(ctrl_c_press)
        self.assertEqual(sounds, ["ctrl", "regular", "ctrl", "regular"])

    def test_auto_repeat_is_silent(self):
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: None,
            settings=HookSettings(min_interval_ms=0),
        )
        a = keyboard.KeyCode(vk=0x41, char="a")
        router._on_press(a)
        router._on_press(a)
        router._on_press(a)
        self.assertEqual(sounds, ["regular"])

        router._on_release(a)
        router._on_press(a)
        self.assertEqual(sounds, ["regular", "regular"])

    def test_same_key_double_press_is_rate_limited(self):
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: None,
            settings=HookSettings(min_interval_ms=1000),
        )
        a = keyboard.KeyCode(vk=0x41, char="a")
        router._on_press(a)
        router._on_release(a)
        router._on_press(a)
        self.assertEqual(sounds, ["regular"])


class PlatformTests(unittest.TestCase):
    def test_xdg_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = {
                "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_DATA_HOME": str(tmp_path / "data"),
                "XDG_STATE_HOME": str(tmp_path / "state"),
            }
            with mock.patch.object(utils, "IS_WINDOWS", False), mock.patch.object(
                utils, "IS_LINUX", True
            ), mock.patch.dict("os.environ", env, clear=False):
                self.assertEqual(
                    utils.appdata_dir(create=True),
                    tmp_path / "config" / "MechKeys",
                )
                self.assertEqual(
                    utils.data_dir(create=True),
                    tmp_path / "data" / "MechKeys",
                )
                self.assertEqual(
                    utils.local_appdata_dir(create=True),
                    tmp_path / "state" / "MechKeys",
                )
                self.assertEqual(
                    utils.log_file_path(),
                    tmp_path / "state" / "MechKeys" / "logs" / "mechkeys.log",
                )

    def test_linux_autostart_desktop_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = {
                "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_DATA_HOME": str(tmp_path / "data"),
            }
            with mock.patch.object(startup, "IS_LINUX", True), mock.patch.dict(
                "os.environ", env, clear=False
            ):
                startup_path = startup.startup_shortcut_path()
                menu_path = startup.start_menu_shortcut_path()
                self.assertEqual(
                    startup_path.parts[-2:], ("autostart", "mechkeys.desktop")
                )
                startup.enable_startup()
                self.assertTrue(startup_path.exists())
                body = startup_path.read_text(encoding="utf-8")
                self.assertIn("[Desktop Entry]", body)
                self.assertIn("Exec=", body)
                self.assertIn("X-GNOME-Autostart-enabled=true", body)
                self.assertTrue(startup.is_startup_enabled())
                startup.disable_startup()
                self.assertFalse(startup_path.exists())

                startup.create_start_menu_shortcut()
                self.assertTrue(menu_path.exists())
                startup.remove_start_menu_shortcut()
                self.assertFalse(menu_path.exists())


class IconTests(unittest.TestCase):
    def test_icon_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            icons = ensure_icons(Path(tmp))
            self.assertTrue(icons.ico_path.exists())
            self.assertIsNotNone(icons.png_path)
            self.assertTrue(icons.png_path.exists())
            self.assertEqual(icons.on.size, (256, 256))
            self.assertEqual(icons.on.mode, "RGBA")
            self.assertNotEqual(
                icons.on.tobytes(), icons.off.tobytes()
            )


class AboutDialogTests(unittest.TestCase):
    def test_about_does_not_block_on_the_dialog(self):
        from mechkeys.app import MechKeysApp

        app = object.__new__(MechKeysApp)
        app._about_lock = threading.Lock()
        app.config = Config()
        app.config_file = Path("config.json")
        app.audio = mock.Mock()
        app.audio.describe.return_value = {
            "device": "test",
            "sample_rate": 48000,
            "latency_ms": 10.0,
            "configured_device": "",
            "sounds": 1,
            "pack_name": "Test",
            "pack_brand": "Test",
            "pack_license": "MIT",
            "pack_verified": True,
        }
        shown = threading.Event()
        release = threading.Event()

        def fake_show_message(*args, **kwargs):
            shown.set()
            release.wait(2.0)

        with mock.patch(
            "mechkeys.app.show_message", side_effect=fake_show_message
        ), mock.patch(
            "mechkeys.about_ui.run_about", side_effect=fake_show_message
        ), mock.patch(
            "mechkeys.app.is_startup_enabled", return_value=False
        ), mock.patch(
            "mechkeys.app.log_file_path", return_value=Path("mechkeys.log")
        ):
            started = time.monotonic()
            app._about()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5)
            self.assertTrue(shown.wait(2.0))
            self.assertTrue(app._about_lock.locked())
            release.set()
            for _ in range(100):
                if not app._about_lock.locked():
                    break
                time.sleep(0.01)
            self.assertFalse(app._about_lock.locked())


if __name__ == "__main__":
    unittest.main(verbosity=2)
