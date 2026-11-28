"""Regression tests for defects found during the November 2026 bug hunt."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.app import MechKeysApp
from mechkeys.audio import MAX_SAMPLE_SECONDS, SoundBank, _read_audio_file
from mechkeys.config import Config, ConfigError, config_from_dict, read_config
from mechkeys.hook import parse_hotkey
from mechkeys.importer import (
    ImportPreview,
    PackImportError,
    _DecodedAudioCache,
    _finish_import,
    _read_audio,
    _timing_pairs,
    _unique_audio_filename,
    import_pack_folder,
    inspect_pack_folder,
)
from mechkeys.packs import (
    PackInfo,
    PackLibrary,
    _canonical_key_name,
    _infer_sounds,
    _sanitize_id,
    pack_choice_labels,
    update_pack_metadata,
)
from mechkeys.windows_input import WindowsInputRouter, worker_action


class ConfigRobustnessTests(unittest.TestCase):
    def test_non_finite_numbers_use_defaults(self):
        cfg = config_from_dict(
            {
                "volume": float("nan"),
                "random_pitch": float("inf"),
                "min_interval_ms": float("-inf"),
                "hold_repeat_ms": float("nan"),
                "volume_step": float("inf"),
                "audio_buffer": float("nan"),
                "audio_sample_rate": float("inf"),
                "key_up_volume": float("nan"),
                "stereo_variation": float("inf"),
                "category_gain": {"regular": float("nan")},
            }
        )
        self.assertEqual(cfg.volume, 0.8)
        self.assertEqual(cfg.random_pitch, 0.03)
        self.assertEqual(cfg.min_interval_ms, 10)
        self.assertEqual(cfg.hold_repeat_ms, 60)
        self.assertEqual(cfg.volume_step, 0.05)
        self.assertEqual(cfg.audio_buffer, 512)
        self.assertEqual(cfg.audio_sample_rate, 0)
        self.assertEqual(cfg.key_up_volume, 1.0)
        self.assertEqual(cfg.stereo_variation, 0.0)
        self.assertEqual(cfg.category_gain["regular"], 1.0)

    def test_non_finite_volume_steps_are_ignored(self):
        cfg = config_from_dict(
            {"volume_steps": [float("nan"), float("inf"), 55]}
        )
        self.assertEqual(cfg.volume_steps, [55])
        cfg = config_from_dict({"volume_steps": [float("nan"), float("inf")]})
        self.assertEqual(cfg.volume_steps, [20, 40, 60, 80, 100])

    def test_string_volume_steps_are_parsed(self):
        cfg = config_from_dict({"volume_steps": "10, 25, 100%"})
        self.assertEqual(cfg.volume_steps, [10, 25, 100])
        cfg = config_from_dict({"volume_steps": ["10", "25"]})
        self.assertEqual(cfg.volume_steps, [10, 25])

    def test_infinite_schema_does_not_crash(self):
        cfg = config_from_dict({"schema": float("inf"), "volume": 0.4})
        self.assertAlmostEqual(cfg.volume, 0.4)
        cfg = config_from_dict({"schema": 10**400, "volume": 0.3})
        self.assertAlmostEqual(cfg.volume, 0.3)

    def test_oversized_profile_number_uses_default(self):
        # A valid JSON integer can be far too large for a float. Loading it must
        # not raise OverflowError out of config_from_dict/load_config.
        huge = int("1" + "0" * 400)
        cfg = config_from_dict({"profiles": {"Big": {"volume": huge}}})
        self.assertEqual(cfg.profiles["Big"]["volume"], 0.8)

    def test_bom_prefixed_config_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                '\ufeff{"volume": 0.42, "sound_pack": "bom-pack"}',
                encoding="utf-8",
            )
            cfg = read_config(path)
            self.assertAlmostEqual(cfg.volume, 0.42)
            self.assertEqual(cfg.sound_pack, "bom-pack")

    def test_non_object_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("[1, 2, 3]", encoding="utf-8")
            with self.assertRaises(ConfigError):
                read_config(path)


class AudioRobustnessTests(unittest.TestCase):
    def test_missing_regular_sample_keeps_names_aligned(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            data = np.zeros((441, 2), dtype=np.float32)
            data[10:40, 0] = 0.3
            sf.write(folder / "b.wav", data, 44100, subtype="PCM_16")
            info = type(
                "Info",
                (),
                {
                    "id": "pack",
                    "name": "Pack",
                    "folder": folder,
                    "sounds": {
                        "regular": {
                            "down": ["missing.wav", "b.wav"],
                            "up": [],
                        }
                    },
                    "normalize": "none",
                    "gain": 1.0,
                    "pitch_variation": None,
                },
            )()
            bank = SoundBank.load(folder, 44100, info)
            self.assertEqual(bank.regular_names, ["b"])
            self.assertIsNotNone(bank.get("b"))

    def test_non_finite_float_wav_is_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            data = np.zeros((4410, 2), dtype=np.float32)
            data[100:200, 0] = np.nan
            data[300:400, 1] = np.inf
            data[1000:2000, 0] = 0.3
            sf.write(folder / "a.wav", data, 44100, subtype="FLOAT")
            bank = SoundBank.load(folder, 44100)
            sample = bank.get("a")
            self.assertIsNotNone(sample)
            self.assertTrue(np.isfinite(sample).all())
            self.assertGreater(float(np.max(np.abs(sample))), 0.0)


class ScheduleRobustnessTests(unittest.TestCase):
    def test_z_suffix_pause_is_parsed(self):
        from mechkeys.schedule import pause_active

        self.assertTrue(pause_active("2999-01-01T00:00:00Z"))

    def test_huge_pause_is_a_value_error(self):
        from mechkeys.schedule import pause_until_iso

        for minutes in (1e308, 1e12):
            with self.subTest(minutes=minutes):
                with self.assertRaises(ValueError):
                    pause_until_iso(minutes)


class HotkeyValidationTests(unittest.TestCase):
    def test_unsupported_characters_are_rejected(self):
        for text in ("ctrl+;", "ctrl+=", "ctrl+é", "ctrl+!", "ctrl+ "):
            self.assertIsNone(parse_hotkey(text), text)

    def test_letters_digits_and_named_keys_still_parse(self):
        self.assertEqual(
            parse_hotkey("ctrl+9"), (frozenset({"ctrl"}), "9")
        )
        self.assertEqual(
            parse_hotkey("alt+page_up"), (frozenset({"alt"}), "page_up")
        )


class UrlSafetyTests(unittest.TestCase):
    @staticmethod
    def _pack_ui():
        try:
            from mechkeys import pack_ui
        except Exception as exc:  # tkinter may be absent on headless Linux
            raise unittest.SkipTest(f"Tk is unavailable: {exc}") from exc
        return pack_ui

    def test_only_http_urls_are_opened(self):
        pack_ui = self._pack_ui()
        with mock.patch("mechkeys.pack_ui.webbrowser.open") as opened:
            for unsafe in (
                "file:///C:/Windows/System32/calc.exe",
                "javascript:alert(1)",
                "ms-settings:privacy",
                "Imported from pack.zip",
                "",
            ):
                pack_ui.open_url(unsafe)
            opened.assert_not_called()
            pack_ui.open_url("https://example.com/pack")
            opened.assert_called_once_with("https://example.com/pack")

    def test_is_web_url(self):
        pack_ui = self._pack_ui()
        self.assertTrue(pack_ui.is_web_url("https://example.com"))
        self.assertTrue(pack_ui.is_web_url("http://example.com/license"))
        self.assertFalse(pack_ui.is_web_url("file:///tmp/license"))
        self.assertFalse(pack_ui.is_web_url("example.com"))
        self.assertFalse(pack_ui.is_web_url(""))


class ImportReplacementTests(unittest.TestCase):
    @staticmethod
    def _preview() -> ImportPreview:
        return ImportPreview(path=Path("source.zip"), pack_id="pack", name="Pack")

    def test_failed_move_restores_previous_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "packs" / "pack"
            dest.mkdir(parents=True)
            (dest / "old.txt").write_text("old", encoding="utf-8")
            output = tmp_path / "output"
            output.mkdir()
            (output / "new.txt").write_text("new", encoding="utf-8")

            with mock.patch(
                "mechkeys.importer.shutil.move",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    _finish_import(output, dest, self._preview(), [], "src.zip")

            self.assertTrue((dest / "old.txt").is_file())
            self.assertFalse((dest / "new.txt").exists())
            self.assertEqual(list(dest.parent.glob(".*.replaced-*")), [])

    def test_successful_replacement_removes_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dest = tmp_path / "packs" / "pack"
            dest.mkdir(parents=True)
            (dest / "old.txt").write_text("old", encoding="utf-8")
            output = tmp_path / "output"
            output.mkdir()
            (output / "new.txt").write_text("new", encoding="utf-8")

            result = _finish_import(output, dest, self._preview(), [], "src.zip")

            self.assertEqual(result.folder, dest)
            self.assertFalse((dest / "old.txt").exists())
            self.assertEqual((dest / "new.txt").read_text(encoding="utf-8"), "new")
            self.assertEqual(list(dest.parent.glob(".*.replaced-*")), [])


class TrayStateTests(unittest.TestCase):
    @staticmethod
    def _app(config: Config) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = config
        app._lock = threading.RLock()
        app._apply_lock = threading.RLock()
        app._save_config_locked = mock.Mock()
        app._refresh_tray = mock.Mock()
        app._notify = mock.Mock()
        app.audio = mock.Mock()
        app._last_effective = True
        app._pause_is_active = mock.Mock(return_value=False)
        app._quiet_hours_active = mock.Mock(return_value=False)
        app._sounds_active = lambda: (
            bool(app.config.enabled)
            and not bool(app.config.pause_until)
            and not bool(app.config.quiet_hours_enabled)
            and not app._pause_is_active()
        )
        return app

    def test_clicking_during_quiet_hours_resumes(self):
        config = Config(enabled=True, quiet_hours_enabled=True)
        app = self._app(config)
        app._quiet_hours_active.return_value = True
        app.toggle()
        self.assertTrue(config.enabled)
        self.assertFalse(config.quiet_hours_enabled)
        self.assertEqual(config.pause_until, "")

    def test_clicking_outside_quiet_hours_still_toggles(self):
        config = Config(enabled=True, quiet_hours_enabled=False)
        app = self._app(config)
        app.toggle()
        self.assertFalse(config.enabled)

    def test_process_change_while_muted_does_not_send_an_ended_notice(self):
        app = self._app(Config())
        app._process_lock = threading.Lock()
        app._process_mute = True
        app._process_name = "Spotify"
        app._notify = mock.Mock()
        app._set_process_muted(True, "Discord")
        self.assertEqual(app._process_name, "Discord")
        app._notify.assert_not_called()
        app._set_process_muted(False, "")
        app._notify.assert_called_once()
        self.assertIn("ended", app._notify.call_args.args[1])

    def test_reset_config_returns_output_to_automatic(self):
        app = self._app(Config(output_device="Speakers"))
        app.output_hint = "Speakers"
        app.audio = mock.Mock()
        app.library = mock.Mock()
        app.library.resolve.return_value = None
        app._apply_router_settings = mock.Mock()
        app._sync_process_watch = mock.Mock()
        app._sync_mouse_sounds = mock.Mock()
        app._sync_mic_watch = mock.Mock()
        app._notify = mock.Mock()
        app._rebuild_tray_menu = mock.Mock()
        app._request_pack_switch = mock.Mock()
        app._config_error_mtime = 123

        app.reset_config()

        self.assertEqual(app.output_hint, "")
        app.audio.set_output_device.assert_called_once_with("")
        self.assertIsNone(app._config_error_mtime)

    def test_profile_with_missing_pack_keeps_current_pack(self):
        config = Config(
            sound_pack="current",
            profiles={"Ghost": {"sound_pack": "missing", "volume": 0.2}},
        )
        app = self._app(config)
        app.active_pack = mock.Mock(id="current")
        app.library = mock.Mock()
        app.library.find.return_value = None
        app._apply_router_settings = mock.Mock()
        app._rebuild_tray_menu = mock.Mock()
        app._notify = mock.Mock()
        app._request_pack_switch = mock.Mock()

        self.assertTrue(app.apply_saved_profile("Ghost"))

        self.assertEqual(config.sound_pack, "current")
        self.assertAlmostEqual(config.volume, 0.2)
        app._request_pack_switch.assert_not_called()
        messages = [call.args[1] for call in app._notify.call_args_list]
        self.assertTrue(any("missing pack" in message for message in messages))

    def test_expired_pause_is_applied_in_the_same_tick(self):
        config = Config(
            enabled=True,
            pause_until="2000-01-01T00:00:00+00:00",
        )
        app = self._app(config)
        app._last_effective = False
        app._state_stop = mock.Mock()
        app._state_stop.wait = mock.Mock(side_effect=[False, True])

        app._watch_state()

        self.assertEqual(config.pause_until, "")
        app.audio.set_enabled_volume.assert_called_once_with(config.volume, True)


class PackLabelTests(unittest.TestCase):
    def test_non_latin_pack_names_do_not_collide(self):
        first = _sanitize_id("键盘")
        second = _sanitize_id("鼠标")
        self.assertTrue(first.startswith("pack-"))
        self.assertNotEqual(first, second)
        self.assertEqual(_sanitize_id(""), "pack")

    def test_separator_aliases_are_reachable(self):
        self.assertEqual(_canonical_key_name("shift_l"), "ShiftLeft")
        self.assertEqual(_canonical_key_name("ctrl_r"), "ControlRight")
        self.assertEqual(_canonical_key_name("alt_l"), "AltLeft")
        self.assertEqual(_canonical_key_name("meta_r"), "MetaRight")
        self.assertEqual(_canonical_key_name("mouse_wheel_up"), "mouse_wheel_up")

    def test_duplicate_labels_include_the_pack_id(self):
        folder = Path(".")
        first = PackInfo(id="cream-a", name="Cream", brand="Aula", folder=folder)
        second = PackInfo(id="cream-b", name="Cream", brand="Aula", folder=folder)
        third = PackInfo(
            id="unique", name="Unique", brand="Aula", folder=folder
        )
        choices = dict(pack_choice_labels([first, second, third]))
        self.assertEqual(choices["unique"], "Aula - Unique  [unverified]")
        self.assertIn("[cream-a]", choices["cream-a"])
        self.assertIn("[cream-b]", choices["cream-b"])
        self.assertNotEqual(choices["cream-a"], choices["cream-b"])
        self.assertEqual(len(set(choices.values())), len(choices))


class PackManifestBomTests(unittest.TestCase):
    def test_corrupt_scan_cache_falls_back_to_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user = root / "packs"
            folder = user / "cached-pack"
            folder.mkdir(parents=True)
            data = np.zeros((441, 2), dtype=np.float32)
            data[10:40, 0] = 0.3
            sf.write(folder / "a.wav", data, 44100, subtype="PCM_16")
            library = PackLibrary(root / "app", user)
            library.scan()
            self.assertIsNotNone(library.find("cached-pack"))

            cache = json.loads(library.cache_path.read_text(encoding="utf-8"))
            entry = cache["packs"][str(folder)]
            entry["pack"]["sounds"] = {"regular": ["a.wav"]}
            library.cache_path.write_text(json.dumps(cache), encoding="utf-8")

            library.packs = []
            found = library.scan()
            self.assertEqual([pack.id for pack in found], ["cached-pack"])

    def test_metadata_update_preserves_sounds_from_bom_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "bom-pack"
            folder.mkdir()
            (folder / "a.wav").write_bytes(b"RIFF")
            (folder / "pack.json").write_text(
                "\ufeff"
                + json.dumps(
                    {
                        "schema": 1,
                        "id": "bom-pack",
                        "name": "Old Name",
                        "sounds": {
                            "regular": {"down": ["a.wav"], "up": []}
                        },
                    }
                ),
                encoding="utf-8",
            )
            update_pack_metadata(folder, {"name": "New Name"})
            data = json.loads(
                (folder / "pack.json").read_text(encoding="utf-8-sig")
            )
            self.assertEqual(data["name"], "New Name")
            self.assertEqual(
                data["sounds"]["regular"]["down"], ["a.wav"]
            )


class WorkerRepeatTests(unittest.TestCase):
    def test_stale_pressed_state_becomes_a_new_press(self):
        pressed = {"KeyA"}
        last_make = {"KeyA": 10.0}
        self.assertEqual(
            worker_action("KeyA", pressed, last_make, 10.5), "repeat"
        )
        self.assertEqual(
            worker_action("KeyA", pressed, last_make, 15.0), "down"
        )
        self.assertEqual(worker_action("KeyB", pressed, last_make, 10.5), "down")


class WindowsFallbackTests(unittest.TestCase):
    def test_failed_fallback_can_be_retried(self):
        router = WindowsInputRouter(lambda *args: None, lambda: None)
        broken = mock.Mock()
        broken.start.side_effect = RuntimeError("hook unavailable")
        with mock.patch(
            "mechkeys.windows_input.KeyRouter", return_value=broken
        ):
            with router._lock:
                router._start_fallback_locked()
        self.assertIsNone(router._fallback)
        self.assertFalse(router._using_fallback)

        working = mock.Mock()
        with mock.patch(
            "mechkeys.windows_input.KeyRouter", return_value=working
        ):
            with router._lock:
                router._start_fallback_locked()
        self.assertIs(router._fallback, working)
        self.assertTrue(router._using_fallback)
        working.start.assert_called_once_with()


class ConfigStatusTests(unittest.TestCase):
    def test_pause_and_quiet_hours_are_reflected(self):
        from mechkeys.app import _config_status
        from mechkeys.schedule import pause_until_iso

        paused = _config_status(Config(pause_until=pause_until_iso(30)))
        self.assertTrue(paused["paused"])
        self.assertFalse(paused["sounds_active"])

        quiet_config = Config(
            quiet_hours_enabled=True,
            quiet_hours_start="00:00",
            quiet_hours_end="23:59",
        )
        with mock.patch("mechkeys.app.in_quiet_hours", return_value=True):
            quiet = _config_status(quiet_config)
        self.assertTrue(quiet["quiet_hours"]["active"])
        self.assertFalse(quiet["sounds_active"])


class StartupPathTests(unittest.TestCase):
    def test_frozen_shortcut_working_dir_is_the_exe_folder(self):
        from mechkeys import startup

        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "MechKeys.exe"
            exe.write_text("", encoding="utf-8")
            with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
                sys, "executable", str(exe)
            ):
                self.assertEqual(
                    startup._shortcut_working_dir(), exe.parent.resolve()
                )


class PackValidationTests(unittest.TestCase):
    def test_force_keeps_existing_audio_tuning(self):
        from mechkeys.pack_creator import create_pack_scaffold

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "tuned"
            folder.mkdir()
            (folder / "a.wav").write_bytes(b"RIFF")
            (folder / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "tuned",
                        "name": "Old",
                        "normalize": "none",
                        "gain": 2.5,
                        "pitch_variation": 0.12,
                        "sounds": {"regular": {"down": ["a.wav"], "up": []}},
                    }
                ),
                encoding="utf-8",
            )
            create_pack_scaffold(folder, name="New", force=True)
            data = json.loads(
                (folder / "pack.json").read_text(encoding="utf-8")
            )
            self.assertEqual(data["name"], "New")
            self.assertEqual(data["normalize"], "none")
            self.assertEqual(data["gain"], 2.5)
            self.assertEqual(data["pitch_variation"], 0.12)
            self.assertEqual(
                data["sounds"]["regular"]["down"], ["a.wav"]
            )

    def test_creator_gives_non_latin_names_distinct_ids(self):
        from mechkeys.pack_creator import create_pack_scaffold

        ids = []
        with tempfile.TemporaryDirectory() as tmp:
            for index, name in enumerate(("键盘", "鼠标")):
                folder = create_pack_scaffold(
                    Path(tmp) / f"pack-{index}", name=name
                )
                data = json.loads(
                    (folder / "pack.json").read_text(encoding="utf-8")
                )
                ids.append(data["id"])
        self.assertTrue(all(value.startswith("pack-") for value in ids))
        self.assertNotEqual(ids[0], ids[1])

    def test_manifest_without_audio_fails_validation(self):
        from mechkeys.app import _validate_pack_source

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "empty-pack"
            folder.mkdir()
            (folder / "pack.json").write_text(
                json.dumps(
                    {"schema": 1, "id": "empty-pack", "name": "Empty Pack"}
                ),
                encoding="utf-8",
            )
            buffer = StringIO()
            with redirect_stdout(buffer):
                code = _validate_pack_source(folder, as_json=True)
            data = json.loads(buffer.getvalue())
            self.assertEqual(code, 1)
            self.assertFalse(data["ok"])
            self.assertTrue(
                any("audio" in warning.lower() for warning in data["warnings"])
            )


class ManifestAndConversionTests(unittest.TestCase):
    @staticmethod
    def _tone(path: Path, seconds: float = 0.1, rate: int = 8000) -> None:
        frames = max(1, int(rate * seconds))
        t = np.arange(frames, dtype=np.float32) / rate
        data = (np.sin(2 * np.pi * 440 * t) * 0.2).astype(np.float32)
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(path), data, rate, subtype="PCM_16")

    def test_backslash_manifest_paths_are_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            self._tone(source / "audio" / "a.flac")
            self._tone(source / "audio" / "b.wav")
            (source / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "backslash-pack",
                        "name": "Backslash",
                        "sounds": {
                            "regular": {
                                "down": ["audio\\a.flac", "audio\\b.wav"],
                                "up": [],
                            },
                            "space": {"down": ["audio\\a.flac"], "up": []},
                        },
                    }
                ),
                encoding="utf-8",
            )
            dest = root / "packs"
            result = import_pack_folder(source, dest)
            data = json.loads(
                (result.folder / "pack.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                data["sounds"]["regular"]["down"],
                ["audio/a.wav", "audio\\b.wav"],
            )
            library = PackLibrary(root / "base", dest)
            library.scan()
            pack = library.find("backslash-pack")
            self.assertIsNotNone(pack, library.errors)
            self.assertIn("audio/a.wav", pack.sounds["regular"]["down"])
            self.assertIn("audio/b.wav", pack.sounds["regular"]["down"])

    def test_conversion_does_not_overwrite_a_same_stem_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            self._tone(source / "sample.flac")
            self._tone(source / "sample.wav")
            (source / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "collision-pack",
                        "name": "Collision",
                        "sounds": {
                            "regular": {
                                "down": ["sample.flac", "sample.wav"],
                                "up": [],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            result = import_pack_folder(source, root / "packs")
            manifest = json.loads(
                (result.folder / "pack.json").read_text(encoding="utf-8")
            )
            paths = manifest["sounds"]["regular"]["down"]
            self.assertEqual(len(set(paths)), 2)
            self.assertTrue((result.folder / "sample.wav").is_file())
            self.assertTrue((result.folder / "sample-1.wav").is_file())

    def test_native_conversion_output_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            self._tone(source / "a.flac", seconds=6.0)
            self._tone(source / "b.flac", seconds=6.0)
            (source / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "native-cap",
                        "name": "Native cap",
                        "sounds": {
                            "regular": {
                                "down": ["a.flac", "b.flac"],
                                "up": [],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("mechkeys.importer.MAX_OUTPUT_SECONDS", 10.0):
                result = import_pack_folder(source, root / "packs")
            manifest = json.loads(
                (result.folder / "pack.json").read_text(encoding="utf-8")
            )
            paths = manifest["sounds"]["regular"]["down"]
            self.assertIn("a.wav", paths)
            self.assertIn("b.flac", paths)
            self.assertTrue(
                any("exceed" in warning for warning in result.warnings)
            )

    def test_v1_conversion_output_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "v1"
            self._tone(source / "a.flac", seconds=6.0)
            self._tone(source / "b.flac", seconds=6.0)
            (source / "config.json").write_text(
                json.dumps(
                    {
                        "name": "V1 cap",
                        "license": "MIT",
                        "defines": {"a": "a.flac", "b": "b.flac"},
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("mechkeys.importer.MAX_OUTPUT_SECONDS", 10.0):
                with self.assertRaises(PackImportError) as caught:
                    import_pack_folder(source, root / "packs")
            self.assertIn("exceed", str(caught.exception))

    def test_long_native_audio_is_kept_but_not_converted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            self._tone(source / "long.flac", seconds=130.0)
            (source / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "long-pack",
                        "name": "Long",
                        "sounds": {
                            "regular": {"down": ["long.flac"], "up": []}
                        },
                    }
                ),
                encoding="utf-8",
            )
            result = import_pack_folder(source, root / "packs")
            self.assertTrue((result.folder / "long.flac").is_file())
            self.assertFalse((result.folder / "long.wav").exists())
            self.assertTrue(
                any("longer than" in warning for warning in result.warnings)
            )

    def test_v2_conversion_output_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "amplify"
            self._tone(source / "sound.flac", seconds=6.0)
            definitions = {
                "KeyA": {"audio_file": "sound.flac", "timing": [[0, 6000]]},
                "KeyB": {"audio_file": "sound.flac", "timing": [[0, 6000]]},
            }
            (source / "config.json").write_text(
                json.dumps(
                    {
                        "config_version": "2",
                        "definition_method": "single",
                        "audio_file": "sound.flac",
                        "id": "amplify-pack",
                        "name": "Amplify",
                        "license": "MIT",
                        "definitions": definitions,
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch("mechkeys.importer.MAX_OUTPUT_SECONDS", 10.0):
                with self.assertRaises(PackImportError) as caught:
                    import_pack_folder(source, root / "packs")
            self.assertIn("exceed", str(caught.exception))

    def test_runtime_decode_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("long.wav", "long.flac"):
                self._tone(folder / name, seconds=10.0)
                audio, rate = _read_audio_file(folder / name)
                self.assertLessEqual(
                    len(audio), int(MAX_SAMPLE_SECONDS * rate) + 1
                )

    def test_oversized_v2_timing_is_invalid_not_a_crash(self):
        self.assertIsNone(_timing_pairs([[0, 10**400]]))

    def test_decoded_source_cache_is_bounded(self):
        cache = _DecodedAudioCache(max_bytes=8)
        cache[Path("a")] = (np.zeros(2, dtype=np.float32), 48000)
        cache[Path("b")] = (np.zeros(2, dtype=np.float32), 48000)
        self.assertNotIn(Path("a"), cache)
        self.assertIn(Path("b"), cache)
        self.assertEqual(cache.bytes, 8)
        cache[Path("b")] = (np.zeros(1, dtype=np.float32), 48000)
        self.assertEqual(cache.bytes, 4)

        cache = _DecodedAudioCache(max_bytes=16)
        cache[Path("a")] = (np.zeros(2, dtype=np.float32), 48000)
        cache[Path("b")] = (np.zeros(2, dtype=np.float32), 48000)
        cache[Path("a")] = (np.zeros(3, dtype=np.float32), 48000)
        self.assertIn(Path("a"), cache)
        self.assertNotIn(Path("b"), cache)
        self.assertEqual(cache.bytes, 12)

    def test_converted_name_fallbacks_recheck_collisions(self):
        used = {"a.wav", "a-1.wav"}
        self.assertEqual(_unique_audio_filename("a.wav", used), "a-2.wav")
        self.assertIn("a-2.wav", used)

    def test_v2_source_duration_is_checked_before_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "long.flac"
            self._tone(path, seconds=130.0)
            with self.assertRaises(PackImportError) as caught:
                _read_audio(path, {})
            self.assertIn("longer than", str(caught.exception))

    def test_library_reads_top_level_config_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user = root / "packs"
            self._tone(user / "download-123" / "KeyA.wav")
            (user / "download-123" / "config.json").write_text(
                json.dumps(
                    {
                        "id": "original-id",
                        "name": "Thock style",
                        "author": "Someone",
                        "description": "From a config-only pack",
                        "license": "MIT",
                        "sounds": {
                            "KeyA": {"down": ["KeyA.wav"], "up": []}
                        },
                    }
                ),
                encoding="utf-8",
            )
            library = PackLibrary(root / "base", user)
            library.scan()
            pack = library.find("original-id")
            self.assertIsNotNone(pack, library.errors)
            self.assertEqual(pack.name, "Thock style")
            self.assertEqual(pack.author, "Someone")
            self.assertEqual(pack.description, "From a config-only pack")

    def test_edit_preserves_a_config_pack_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user = root / "packs"
            folder = user / "download-123"
            self._tone(folder / "KeyA.wav")
            (folder / "config.json").write_text(
                json.dumps(
                    {
                        "id": "original-id",
                        "name": "Original",
                        "sounds": {
                            "KeyA": {"down": ["KeyA.wav"], "up": []}
                        },
                    }
                ),
                encoding="utf-8",
            )
            library = PackLibrary(root / "base", user)
            library.scan()
            self.assertIsNotNone(library.find("original-id"))

            update_pack_metadata(folder, {"name": "Edited"})

            library.scan(force=True)
            pack = library.find("original-id")
            self.assertIsNotNone(pack, library.errors)
            self.assertEqual(pack.name, "Edited")

    def test_numbered_regular_variations_join_the_regular_pool(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("KeyA.wav", "regular1.wav", "regular2.wav"):
                self._tone(folder / name)
            sounds = _infer_sounds(folder)
            regular = sounds["regular"]["down"]
            self.assertIn("KeyA.wav", regular)
            self.assertIn("regular1.wav", regular)
            self.assertIn("regular2.wav", regular)

    def test_unusable_manifest_references_fail_validation_and_import(self):
        from mechkeys.app import _validate_pack_source

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "bad"
            self._tone(source / "unused.wav")
            (source / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "bad-refs",
                        "name": "Bad refs",
                        "sounds": {
                            "regular": {
                                "down": ["../outside.wav", "missing.wav"],
                                "up": [],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            buffer = StringIO()
            with redirect_stdout(buffer):
                code = _validate_pack_source(source, as_json=True)
            data = json.loads(buffer.getvalue())
            self.assertEqual(code, 1)
            self.assertTrue(
                any(
                    "No usable audio file" in warning
                    for warning in data["warnings"]
                )
            )
            preview = inspect_pack_folder(source)
            self.assertTrue(
                any(
                    "No usable audio file" in warning
                    for warning in preview.warnings
                )
            )
            with self.assertRaises(PackImportError):
                import_pack_folder(source, root / "packs")


if __name__ == "__main__":
    unittest.main(verbosity=2)
