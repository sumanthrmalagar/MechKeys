"""Tests for the 1.4 feature set: scheduling, hotkeys, cache, packs and control."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import wave
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf
from pynput import keyboard

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.audio import (
    SoundBank,
    SoundBankCache,
    _gated_rms,
    _normalize_pack,
)
from mechkeys.categories import category_enabled, category_gain, group_for_kind
from mechkeys.config import CONFIG_SCHEMA, Config, config_from_dict
from mechkeys.control import ControlServer, send_action
from mechkeys.diagnostics import export_diagnostics
from mechkeys.hook import HotkeyBinding, HookSettings, KeyRouter, parse_hotkey
from mechkeys.packs import (
    PackLibrary,
    remove_pack_to_trash,
    update_pack_metadata,
)
from mechkeys.schedule import (
    PAUSE_FOREVER,
    in_quiet_hours,
    parse_hhmm,
    pause_active,
    pause_until_iso,
)
from mechkeys.app import build_parser


def _write_wav(path: Path, seconds: float = 0.12, rate: int = 44100, gain: float = 0.3):
    frames = max(1, int(rate * seconds))
    t = np.arange(frames, dtype=np.float32) / rate
    data = (np.sin(2 * np.pi * 440 * t) * np.exp(-20 * t) * gain).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((data * 32767).astype("<i2").tobytes())


class ConfigFeatureTests(unittest.TestCase):
    def test_new_fields_roundtrip_and_validate(self):
        cfg = config_from_dict(
            {
                "schema": 1,
                "hotkey": "ctrl+alt+f9",
                "action_hotkeys": {
                    "volume_up": "ctrl+alt+up",
                    "next_pack": "ctrl+alt+n",
                },
                "quiet_hours_enabled": True,
                "quiet_hours_start": "22:15",
                "quiet_hours_end": "07:05",
                "pause_until": "2030-01-01T00:00:00+00:00",
                "category_enabled": {"modifiers": False, "unknown": False},
                "category_gain": {"regular": 1.5, "media": 0.25, "unknown": 2.0},
                "key_up_volume": 0.5,
                "loudness_match": True,
            }
        )
        self.assertEqual(cfg.action_hotkeys["volume_up"], "ctrl+alt+up")
        self.assertTrue(cfg.quiet_hours_enabled)
        self.assertEqual(cfg.quiet_hours_start, "22:15")
        self.assertEqual(cfg.pause_until, "2030-01-01T00:00:00+00:00")
        self.assertEqual(cfg.category_enabled, {"modifiers": False})
        self.assertAlmostEqual(cfg.category_gain["regular"], 1.5)
        self.assertNotIn("unknown", cfg.category_gain)
        self.assertAlmostEqual(cfg.key_up_volume, 0.5)
        self.assertTrue(cfg.loudness_match)
        data = cfg.to_dict()
        self.assertEqual(data["schema"], CONFIG_SCHEMA)
        self.assertIn("action_hotkeys", data)
        self.assertEqual(data["volume_steps"], [20, 40, 60, 80, 100])

    def test_invalid_times_and_pause_are_ignored(self):
        cfg = config_from_dict(
            {
                "quiet_hours_start": "25:00",
                "quiet_hours_end": "nope",
                "pause_until": "not-a-date",
            }
        )
        self.assertEqual(cfg.quiet_hours_start, "22:00")
        self.assertEqual(cfg.quiet_hours_end, "07:00")
        self.assertEqual(cfg.pause_until, "")

    def test_toggle_in_action_hotkeys_overrides_legacy_hotkey(self):
        cfg = config_from_dict(
            {
                "hotkey": "ctrl+alt+f9",
                "action_hotkeys": {"toggle": "ctrl+shift+f8"},
            }
        )
        self.assertEqual(cfg.hotkey, "ctrl+shift+f8")
        self.assertNotIn("toggle", cfg.action_hotkeys)


class ScheduleTests(unittest.TestCase):
    def test_parse_hhmm(self):
        self.assertEqual(parse_hhmm("22:00").hour, 22)
        self.assertIsNone(parse_hhmm("7:00"))
        self.assertIsNone(parse_hhmm("24:00"))
        self.assertIsNone(parse_hhmm(None))

    def test_overnight_quiet_hours(self):
        self.assertTrue(in_quiet_hours(datetime(2026, 1, 1, 23, 30), "22:00", "07:00"))
        self.assertTrue(in_quiet_hours(datetime(2026, 1, 1, 6, 30), "22:00", "07:00"))
        self.assertFalse(in_quiet_hours(datetime(2026, 1, 1, 12, 0), "22:00", "07:00"))

    def test_pause_helpers(self):
        now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        text = pause_until_iso(30, now)
        self.assertTrue(pause_active(text, now))
        self.assertFalse(pause_active(text, now + timedelta(hours=1)))
        self.assertFalse(pause_active("bad"))
        self.assertEqual(pause_until_iso(0, now), "")
        self.assertTrue(pause_active(PAUSE_FOREVER, now))


class HotkeyActionTests(unittest.TestCase):
    def test_action_binding_dispatches_without_clicking_hotkey(self):
        actions = []
        sounds = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: actions.append("toggle"),
            on_action=actions.append,
            settings=HookSettings(
                bindings=(
                    HotkeyBinding(
                        action="volume_up",
                        hotkey=parse_hotkey("ctrl+alt+up"),
                    ),
                ),
                min_interval_ms=0,
            ),
        )
        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(keyboard.Key.alt_l)
        router._on_press(keyboard.Key.up)
        self.assertEqual(actions, ["volume_up"])
        self.assertEqual(sounds, ["ctrl", "alt"])

    def test_legacy_hotkey_still_works(self):
        actions = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: None,
            on_toggle=lambda: actions.append("toggle"),
            settings=HookSettings(hotkey=parse_hotkey("ctrl+alt+m"), min_interval_ms=0),
        )
        router._on_press(keyboard.Key.ctrl_l)
        router._on_press(keyboard.Key.alt_l)
        router._on_press(keyboard.KeyCode.from_char("m"))
        self.assertEqual(actions, ["toggle"])


class CategoryTests(unittest.TestCase):
    def test_group_mapping_and_gain(self):
        cfg = Config(
            category_enabled={"modifiers": False},
            category_gain={"regular": 0.5, "media": 1.5},
        )
        self.assertEqual(group_for_kind("ctrl"), "modifiers")
        self.assertFalse(category_enabled(cfg, "ctrl"))
        self.assertTrue(category_enabled(cfg, "space"))
        self.assertAlmostEqual(category_gain(cfg, "KeyA"), 0.5)
        self.assertAlmostEqual(category_gain(cfg, "media"), 1.5)
        self.assertAlmostEqual(category_gain(cfg, "enter"), 1.0)


class AudioFeatureTests(unittest.TestCase):
    def test_bank_cache_hit_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pack"
            _write_wav(folder / "a.wav")
            cache = SoundBankCache(max_entries=2)
            first = SoundBank.load(folder, 44100, cache=cache)
            second = SoundBank.load(folder, 44100, cache=cache)
            self.assertIs(first, second)
            self.assertTrue(second.cached)
            self.assertEqual(cache.stats()["entries"], 1)

            _write_wav(folder / "a.wav", gain=0.15)
            os.utime(folder / "a.wav", (time.time() + 5, time.time() + 5))
            third = SoundBank.load(folder, 44100, cache=cache)
            self.assertIsNot(first, third)
            self.assertFalse(third.cached)

    def test_loudness_matching_uses_one_gain(self):
        quiet = np.full((2048, 2), 0.02, dtype=np.float32)
        loud = np.full((2048, 2), 0.2, dtype=np.float32)
        _normalize_pack({"regular": [quiet], "space": [loud]}, {}, "loudness", 1.0)
        # One gain is applied to the whole pack, so Space stays louder than a
        # letter key while the pack's overall RMS lands near the target.
        self.assertAlmostEqual(_gated_rms([quiet, loud]), 0.08, places=3)
        self.assertAlmostEqual(
            float(np.max(np.abs(loud))) / float(np.max(np.abs(quiet))),
            10.0,
            places=3,
        )
        self.assertLessEqual(
            max(float(np.max(np.abs(quiet))), float(np.max(np.abs(loud)))),
            0.98,
        )

    def test_float_wav_and_flac_are_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pack"
            folder.mkdir()
            data = np.zeros((441, 2), dtype=np.float32)
            data[10:20] = 0.3
            sf.write(folder / "regular.flac", data, 44100, subtype="PCM_16")
            bank = SoundBank.load(folder, 44100)
            self.assertIsNotNone(bank.get("regular"))

            float_wav = Path(tmp) / "float-pack"
            float_wav.mkdir()
            sf.write(float_wav / "a.wav", data, 44100, subtype="FLOAT")
            float_bank = SoundBank.load(float_wav, 44100)
            self.assertIsNotNone(float_bank.get("a"))


class AudioPlaybackTests(unittest.TestCase):
    def test_play_up_accepts_gain(self):
        from types import SimpleNamespace

        from mechkeys.audio import AudioEngine
        from mechkeys.packs import PackLibrary

        with tempfile.TemporaryDirectory() as tmp:
            library = PackLibrary(ROOT, Path(tmp) / "user")
            library.scan()
            pack = library.find("gateron-ink-red")
            self.assertIsNotNone(pack)
            engine = AudioEngine(pack.folder, volume=0.8, random_pitch=0.0, pack_info=pack)
            engine._bank = SoundBank.load(pack.folder, 44100, pack)
            engine._stream = SimpleNamespace(active=True)
            engine.play_up("space", "Space", gain=0.5)
            self.assertTrue(engine._pending)


class PackFeatureTests(unittest.TestCase):
    def _v2_folder(self, root: Path) -> Path:
        pack = root / "user" / "v2-pack"
        pack.mkdir(parents=True)
        _write_wav(pack / "sound.wav", seconds=0.5)
        config = {
            "config_version": "2",
            "id": "v2-pack",
            "name": "V2 Pack",
            "author": "Tester",
            "license": {"type": "MIT", "url": "https://example.com/license"},
            "definition_method": "single",
            "audio_file": "sound.wav",
            "definitions": {
                "KeyA": {"timing": [[0, 100]]},
                "Space": {"timing": [[100, 200]]},
            },
        }
        (pack / "config.json").write_text(json.dumps(config), encoding="utf-8")
        return pack

    def test_v2_folder_is_converted_into_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = self._v2_folder(tmp)
            with mock.patch("mechkeys.packs.data_dir", return_value=tmp / "data"):
                library = PackLibrary(tmp / "base", tmp / "user")
                library.scan()
            pack = library.find("v2-pack")
            self.assertIsNotNone(pack, library.errors)
            self.assertEqual(pack.converted_from, str(source))
            self.assertTrue((pack.folder / "pack.json").is_file())
            self.assertIn("KeyA", pack.sounds)
            bank = SoundBank.load(pack.folder, 44100, pack)
            self.assertIsNotNone(bank.get("KeyA"))

    def test_metadata_update_and_trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "my-pack"
            folder.mkdir()
            _write_wav(folder / "a.wav")
            update_pack_metadata(
                folder,
                {"name": "New Name", "author": "Me", "gain": 1.25, "normalize": "loudness"},
            )
            data = json.loads((folder / "pack.json").read_text(encoding="utf-8"))
            self.assertEqual(data["name"], "New Name")
            self.assertEqual(data["author"], "Me")
            self.assertAlmostEqual(data["gain"], 1.25)
            self.assertEqual(data["normalize"], "loudness")

            trash = Path(tmp) / "trash"
            destination = remove_pack_to_trash(folder, trash)
            self.assertFalse(folder.exists())
            self.assertTrue((destination / "pack.json").is_file())

    def test_native_compressed_zip_is_imported(self):
        from mechkeys.importer import import_pack_zip

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            data = np.zeros((4410, 2), dtype=np.float32)
            data[10:100] = 0.3
            source = tmp / "sound.flac"
            sf.write(source, data, 44100, subtype="PCM_16")
            zip_path = tmp / "pack.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr(
                    "pack.json",
                    json.dumps({"schema": 1, "id": "flac-pack", "name": "FLAC Pack"}),
                )
                archive.writestr("KeyA.flac", source.read_bytes())
            result = import_pack_zip(zip_path, tmp / "packs")
            # Compressed native audio is converted to WAV at import time.
            self.assertTrue((result.folder / "KeyA.wav").is_file())
            self.assertFalse((result.folder / "KeyA.flac").exists())
            library = PackLibrary(tmp, tmp / "packs")
            library.scan()
            pack = library.find("flac-pack")
            self.assertIsNotNone(pack)
            bank = SoundBank.load(pack.folder, 44100, pack)
            self.assertIsNotNone(bank.get("KeyA"))


class ControlChannelTests(unittest.TestCase):
    def test_command_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "mechkeys.control.local_appdata_dir", return_value=Path(tmp)
            ):
                stop = threading.Event()
                server = ControlServer(
                    lambda action, payload: {
                        "message": f"did {action}",
                        "data": {"value": payload.get("value")},
                    },
                    stop,
                )
                server.start()
                try:
                    result = send_action("ping", timeout=2.0, value=42)
                finally:
                    server.stop()
                self.assertIsNotNone(result)
                self.assertTrue(result["ok"])
                self.assertEqual(result["message"], "did ping")
                self.assertEqual(result["data"]["value"], 42)


class CLITests(unittest.TestCase):
    def test_new_flags_parse(self):
        args = build_parser().parse_args(
            [
                "--status",
                "--json",
                "--set-volume",
                "0.5",
                "--pause",
                "30",
                "--export-diagnostics",
                "bundle.zip",
            ]
        )
        self.assertTrue(args.status)
        self.assertTrue(args.json)
        self.assertAlmostEqual(args.set_volume, 0.5)
        self.assertAlmostEqual(args.pause, 30)
        self.assertEqual(args.export_diagnostics, "bundle.zip")


class DiagnosticsTests(unittest.TestCase):
    def test_bundle_contains_expected_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "diagnostics.zip"
            log = Path(tmp) / "mechkeys.log"
            log.write_text("hello\n", encoding="utf-8")
            path = export_diagnostics(
                target,
                Config(),
                version="1.4.0",
                config_path=Path(tmp) / "config.json",
                log_path=log,
                doctor_text="doctor",
                packs_text="packs",
                active_pack="cherry-mx-blue",
            )
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
            self.assertIn("config.json", names)
            self.assertIn("doctor.txt", names)
            self.assertIn("packs.txt", names)
            self.assertIn("log.txt", names)


if __name__ == "__main__":
    unittest.main()
