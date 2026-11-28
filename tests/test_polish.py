"""Tests for the remaining audit features: profiles, app mute, mouse, repeat."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from pynput import keyboard

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.apps import ProcessWatcher, normalize_process_name, process_matches
from mechkeys.audio import AudioEngine, SoundBank, _stereo_gains
from mechkeys.benchmark import benchmark_pack
from mechkeys.config import CONFIG_SCHEMA, Config, config_from_dict, migrate_config
from mechkeys.diagnostics import read_log_tail
from mechkeys.hook import HookSettings, KeyRouter
from mechkeys.importer import (
    import_pack_folder,
    inspect_pack_folder,
    installed_source_hash,
)
from mechkeys.mouse import sound_for_button, sound_for_wheel
from mechkeys.pack_creator import create_pack_scaffold
from mechkeys.packs import _infer_sounds
from mechkeys.profiles import (
    apply_profile,
    capture_profile,
    next_profile_name,
    sanitize_profile,
    sanitize_profiles,
)
from mechkeys.utils import appdata_dir, portable_dir


def _write_wav(path: Path, seconds: float = 0.1, rate: int = 44100) -> None:
    frames = max(1, int(rate * seconds))
    t = np.arange(frames, dtype=np.float32) / rate
    data = (np.sin(2 * np.pi * 440 * t) * np.exp(-20 * t) * 0.3).astype(np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((data * 32767).astype("<i2").tobytes())


class ConfigSchemaTests(unittest.TestCase):
    def test_schema_two_migrates_to_three_with_defaults(self):
        migrated = migrate_config({"schema": 2, "volume": 0.4})
        self.assertEqual(migrated["schema"], CONFIG_SCHEMA)
        self.assertFalse(migrated["hold_repeat"])
        self.assertFalse(migrated["mouse_sounds"])
        self.assertEqual(migrated["hold_repeat_ms"], 60)
        config = config_from_dict(migrated)
        self.assertAlmostEqual(config.volume, 0.4)

    def test_new_fields_roundtrip(self):
        config = config_from_dict(
            {
                "schema": 3,
                "hold_repeat": True,
                "hold_repeat_ms": 45,
                "mouse_sounds": True,
                "per_app_mute_enabled": True,
                "per_app_mute": ["Spotify", "discord"],
                "stereo_variation": 0.4,
                "profiles": {
                    "Work": {
                        "sound_pack": "cherry-mx-blue",
                        "volume": 0.3,
                        "category_enabled": {"media": False},
                    }
                },
                "active_profile": "Work",
            }
        )
        data = config.to_dict()
        self.assertTrue(data["hold_repeat"])
        self.assertEqual(data["hold_repeat_ms"], 45)
        self.assertTrue(data["mouse_sounds"])
        self.assertEqual(data["per_app_mute"], ["Spotify", "discord"])
        self.assertAlmostEqual(data["stereo_variation"], 0.4)
        self.assertIn("Work", data["profiles"])
        self.assertEqual(data["active_profile"], "Work")

    def test_unknown_active_profile_is_cleared(self):
        config = config_from_dict(
            {"profiles": {"A": {"volume": 0.5}}, "active_profile": "Missing"}
        )
        self.assertEqual(config.active_profile, "")


class ProfileTests(unittest.TestCase):
    def test_capture_and_apply(self):
        source = Config(
            sound_pack="cherry-mx-blue",
            volume=0.35,
            random_pitch=0.05,
            key_up=False,
            category_enabled={"media": False},
            category_gain={"regular": 0.8},
        )
        profile = capture_profile(source)
        self.assertEqual(profile["sound_pack"], "cherry-mx-blue")
        target = Config()
        self.assertTrue(apply_profile(target, profile))
        self.assertEqual(target.sound_pack, "cherry-mx-blue")
        self.assertAlmostEqual(target.volume, 0.35)
        self.assertFalse(target.key_up)
        self.assertFalse(target.category_enabled["media"])
        self.assertAlmostEqual(target.category_gain["regular"], 0.8)

    def test_invalid_profiles_are_dropped(self):
        profiles = sanitize_profiles(
            {
                "Good": {"volume": 0.4, "category_gain": {"bad": 1.0}},
                "": {"volume": 0.2},
                "Bad": {"volume": "loud"},
                "Empty": {},
            }
        )
        self.assertEqual(list(profiles), ["Good"])
        self.assertAlmostEqual(profiles["Good"]["volume"], 0.4)
        self.assertEqual(profiles["Good"]["category_gain"], {})

    def test_next_profile_wraps(self):
        self.assertEqual(next_profile_name({"a": {}, "b": {}}, "a"), "b")
        self.assertEqual(next_profile_name({"a": {}, "b": {}}, "b"), "a")
        self.assertEqual(next_profile_name({"a": {}, "b": {}}, ""), "a")
        self.assertEqual(next_profile_name({}, ""), "")

    def test_sanitize_profile_limits(self):
        profile = sanitize_profile(
            {
                "volume": 5,
                "random_pitch": -1,
                "min_interval_ms": 5000,
                "stereo_variation": 9,
            }
        )
        self.assertEqual(profile["volume"], 1.0)
        self.assertEqual(profile["random_pitch"], 0.0)
        self.assertEqual(profile["min_interval_ms"], 1000)
        self.assertEqual(profile["stereo_variation"], 1.0)


class ProcessMatchTests(unittest.TestCase):
    def test_normalization_accepts_paths_and_extensions(self):
        self.assertEqual(
            normalize_process_name(r"C:\Program Files\Spotify\Spotify.exe"),
            "spotify",
        )
        self.assertEqual(normalize_process_name("/usr/bin/firefox"), "firefox")
        self.assertEqual(normalize_process_name('"discord.exe"'), "discord")
        self.assertEqual(normalize_process_name(""), "")

    def test_matching_is_exact_and_case_insensitive(self):
        self.assertTrue(process_matches("Spotify.exe", ["spotify"]))
        self.assertTrue(process_matches("zoom", ["Zoom.exe"]))
        self.assertFalse(process_matches("notepad.exe", ["pad"]))
        self.assertFalse(process_matches("", ["spotify"]))

    def test_watcher_reports_only_changes(self):
        states: list[tuple[bool, str]] = []
        values = iter(["chrome", "chrome", "spotify", "steam"])
        watcher = ProcessWatcher(
            ["spotify"],
            lambda muted, name: states.append((muted, name)),
            probe=lambda: next(values, "steam"),
        )
        watcher.poll_once()
        watcher.poll_once()
        watcher.poll_once()
        watcher.poll_once()
        self.assertEqual(states, [(False, "chrome"), (True, "spotify"), (False, "steam")])
        self.assertFalse(watcher.muted)


class MouseMappingTests(unittest.TestCase):
    def test_buttons(self):
        self.assertEqual(sound_for_button("Button.left"), "mouse_left")
        self.assertEqual(sound_for_button("right"), "mouse_right")
        self.assertEqual(sound_for_button("x1"), "mouse_side")
        self.assertIsNone(sound_for_button("unknown"))

    def test_wheel(self):
        self.assertEqual(sound_for_wheel(0, 1), "mouse_wheel_up")
        self.assertEqual(sound_for_wheel(0, -1), "mouse_wheel_down")
        self.assertEqual(sound_for_wheel(1, 0), "mouse_wheel_up")
        self.assertIsNone(sound_for_wheel(0, 0))


class HoldRepeatTests(unittest.TestCase):
    def _router(self, hold_repeat: bool) -> tuple[KeyRouter, list[str]]:
        sounds: list[str] = []
        router = KeyRouter(
            on_sound=lambda kind, key=None: sounds.append(kind),
            on_toggle=lambda: None,
            settings=HookSettings(
                min_interval_ms=0,
                hold_repeat=hold_repeat,
                hold_repeat_ms=20,
            ),
        )
        return router, sounds

    def test_repeat_is_off_by_default(self):
        router, sounds = self._router(False)
        key = keyboard.KeyCode.from_char("a")
        router._on_press(key)
        router._on_press(key)
        self.assertEqual(sounds, ["regular"])

    def test_repeat_plays_at_the_configured_interval(self):
        router, sounds = self._router(True)
        key = keyboard.KeyCode.from_char("b")
        router._on_press(key)
        time.sleep(0.03)
        router._on_press(key)
        time.sleep(0.03)
        router._on_press(key)
        router._on_release(key)
        self.assertEqual(sounds, ["regular", "regular", "regular"])


class StereoTests(unittest.TestCase):
    def test_stereo_gains_are_centered_when_disabled(self):
        self.assertEqual(_stereo_gains(0.0), (1.0, 1.0))
        for _ in range(20):
            left, right = _stereo_gains(1.0)
            self.assertLessEqual(abs(left - right), 0.5)
            self.assertGreater(left, 0.7)
            self.assertLess(right, 1.3)

    def test_engine_queues_per_channel_gains(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pack"
            _write_wav(folder / "a.wav")
            engine = AudioEngine(folder, random_pitch=0.0, stereo_variation=1.0)
            engine._bank = SoundBank.load(folder, 44100)
            engine._stream = type("Stream", (), {"active": True})()
            engine.play("regular")
            _, gain_l, gain_r = engine._pending[0]
            self.assertNotEqual(gain_l, gain_r)


class PortableModeTests(unittest.TestCase):
    def test_env_path_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"MECHKEYS_PORTABLE": tmp}):
                self.assertEqual(portable_dir(), Path(tmp).resolve())
                self.assertEqual(appdata_dir().resolve(), Path(tmp).resolve())

    def test_truthy_env_uses_app_data_folder(self):
        with mock.patch.dict(os.environ, {"MECHKEYS_PORTABLE": "1"}):
            path = portable_dir()
            self.assertIsNotNone(path)
            self.assertEqual(path.name, "data")


class PackLifecycleTests(unittest.TestCase):
    def test_mouse_sample_names_are_inferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("mouse_left", "mouse_wheel_up", "KeyA"):
                (folder / f"{name}.wav").write_bytes(b"x")
            sounds = _infer_sounds(folder)
            self.assertIn("mouse_left", sounds)
            self.assertIn("mouse_wheel_up", sounds)

    def test_creator_scaffolds_a_valid_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "my-pack"
            created = create_pack_scaffold(
                folder,
                name="My Pack",
                author="Tester",
                license="MIT",
            )
            self.assertEqual(created, folder)
            self.assertTrue((folder / "pack.json").is_file())
            preview = inspect_pack_folder(folder)
            self.assertEqual(preview.pack_id, "my-pack")
            self.assertEqual(preview.name, "My Pack")

    def test_source_hash_detects_identical_imports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            _write_wav(source / "KeyA.wav")
            preview = inspect_pack_folder(source)
            self.assertTrue(preview.source_hash)
            result = import_pack_folder(source, root / "packs")
            self.assertEqual(installed_source_hash(result.folder), preview.source_hash)
            self.assertEqual(
                inspect_pack_folder(source).source_hash, preview.source_hash
            )

    def test_benchmark_reports_load_and_shift(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pack"
            _write_wav(folder / "a.wav")
            report = benchmark_pack(folder, rate=44100, iterations=1)
            self.assertEqual(report["samples"], 1)
            self.assertGreaterEqual(report["load_ms"]["avg"], 0.0)
            self.assertGreaterEqual(report["pitch_shift_ms"]["avg"], 0.0)


class LogTailTests(unittest.TestCase):
    def test_tail_returns_the_end_of_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.txt"
            path.write_text("old\n" + "x" * 5000 + "\nnew\n", encoding="utf-8")
            tail = read_log_tail(path, max_bytes=1024)
            self.assertTrue(tail.strip().endswith("new"))
            self.assertNotIn("old", tail)
            self.assertTrue(read_log_tail(Path(tmp) / "missing.txt") == "")


class ProfileThreadSafetyTests(unittest.TestCase):
    def test_profiles_roundtrip_does_not_mutate_source(self):
        source = Config(profiles={"A": {"volume": 0.3}})
        copied = dict(source.profiles)
        apply_profile(source, copied["A"])
        self.assertAlmostEqual(source.volume, 0.3)
        self.assertEqual(copied["A"]["volume"], 0.3)


class CliParserTests(unittest.TestCase):
    def test_new_commands_parse(self):
        from mechkeys.app import build_parser

        args = build_parser().parse_args(
            [
                "--list-profiles",
                "--save-profile",
                "Work",
                "--profile",
                "Work",
                "--delete-profile",
                "Old",
                "--next-profile",
                "--create-pack",
                "C:\\Pack",
                "--name",
                "Pack",
                "--author",
                "Me",
                "--benchmark",
                "2.5",
                "--check-updates",
            ]
        )
        self.assertTrue(args.list_profiles)
        self.assertEqual(args.save_profile, "Work")
        self.assertEqual(args.profile, "Work")
        self.assertEqual(args.delete_profile, "Old")
        self.assertTrue(args.next_profile)
        self.assertEqual(args.create_pack, "C:\\Pack")
        self.assertEqual(args.name, "Pack")
        self.assertEqual(args.author, "Me")
        self.assertEqual(args.benchmark, 2.5)
        self.assertTrue(args.check_updates)

    def test_benchmark_without_value_uses_default(self):
        from mechkeys.app import build_parser

        args = build_parser().parse_args(["--benchmark"])
        self.assertEqual(args.benchmark, 3.0)


if __name__ == "__main__":
    unittest.main()
