"""Tests for the 1.5 upgrade pass: config, packs, importer and audio options."""

from __future__ import annotations

import json
import random
import sys
import tempfile
import threading
import time
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.app import MechKeysApp
from mechkeys.audio import AudioEngine, _pitch_shift, _resample
from mechkeys.config import (
    CONFIG_SCHEMA,
    Config,
    config_from_dict,
    config_lock,
    migrate_config,
    save_config,
    update_config,
)
from mechkeys.hook import hotkey_conflicts
from mechkeys.importer import (
    PackImportError,
    import_pack_folder,
    import_pack_source,
    import_pack_zip,
    inspect_pack_folder,
    inspect_pack_source,
    inspect_pack_zip,
)
from mechkeys.packs import PackLibrary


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


class PackTextRegressionTests(unittest.TestCase):
    def test_v2_phase_two_message_is_gone(self):
        source = (ROOT / "mechkeys" / "packs.py").read_text(encoding="utf-8")
        self.assertNotIn("Phase 2", source)
        self.assertNotIn("not supported yet", source.casefold())


class ConfigMigrationTests(unittest.TestCase):
    def test_schema_one_is_migrated_with_new_defaults(self):
        migrated = migrate_config(
            {"schema": 1, "volume": 0.5, "hotkey": "ctrl+alt+f9"}
        )
        self.assertEqual(migrated["schema"], CONFIG_SCHEMA)
        self.assertEqual(migrated["volume_steps"], [20, 40, 60, 80, 100])
        self.assertEqual(migrated["audio_buffer"], 512)
        config = config_from_dict(migrated)
        self.assertTrue(config.hotkey)

    def test_missing_schema_is_treated_as_one(self):
        config = config_from_dict({"volume": 0.25})
        self.assertIn(0.25, (config.volume,))
        self.assertEqual(config.volume_steps, [20, 40, 60, 80, 100])

    def test_newer_schema_keeps_known_fields(self):
        config = config_from_dict({"schema": 99, "volume": 0.4})
        self.assertAlmostEqual(config.volume, 0.4)
        self.assertEqual(config.volume_steps, [20, 40, 60, 80, 100])

    def test_volume_steps_and_favorites_are_sanitized(self):
        config = config_from_dict(
            {
                "volume_steps": [10, "55", 90, 55, -5, 250],
                "favorite_packs": ["a", "a", "", " b "],
                "recent_packs": [f"p{i}" for i in range(20)],
                "volume_step": 1.0,
            }
        )
        self.assertEqual(config.volume_steps, [0, 10, 55, 90, 100])
        self.assertEqual(config.favorite_packs, ["a", "b"])
        self.assertEqual(len(config.recent_packs), 8)
        self.assertLessEqual(config.volume_step, 0.25)


class ConfigLockTests(unittest.TestCase):
    def test_update_config_reads_modifies_and_saves_under_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(Config(volume=0.2), path)
            update_config(lambda cfg: setattr(cfg, "enabled", False), path)
            update_config(lambda cfg: setattr(cfg, "volume", 0.55), path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], CONFIG_SCHEMA)
            self.assertFalse(data["enabled"])
            self.assertAlmostEqual(data["volume"], 0.55)
            self.assertTrue(path.with_name(path.name + ".lock").exists())

    def test_concurrent_updates_do_not_lose_each_others_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(Config(), path)
            barrier = threading.Barrier(2)

            def set_volume() -> None:
                barrier.wait(2.0)
                update_config(
                    lambda cfg: setattr(cfg, "volume", 0.42), path
                )

            def set_enabled() -> None:
                barrier.wait(2.0)
                update_config(
                    lambda cfg: setattr(cfg, "enabled", False), path
                )

            workers = [
                threading.Thread(target=set_volume),
                threading.Thread(target=set_enabled),
            ]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(5.0)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(data["volume"], 0.42)
            self.assertFalse(data["enabled"])

    def test_update_config_can_abort_with_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(Config(volume=0.3), path)
            update_config(lambda cfg: False, path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(data["volume"], 0.3)

    def test_config_lock_is_reentrant_for_nested_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            started = time.monotonic()
            with config_lock(path, timeout=1.0):
                with config_lock(path, timeout=1.0):
                    save_config(Config(volume=0.35), path)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.5)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(data["volume"], 0.35)


class TrayVolumeTests(unittest.TestCase):
    def test_custom_steps_and_arbitrary_volume_label(self):
        app = object.__new__(MechKeysApp)
        app.config = Config(volume_steps=[10, 25, 50, 75], volume=0.55)
        self.assertEqual(app._volume_steps(), [10, 25, 50, 75])
        self.assertFalse(app._volume_on_step())
        self.assertEqual(app._custom_volume_label(), "Custom: 55%")
        self.assertTrue(app._custom_volume_checked())
        app.config.volume = 0.5
        self.assertTrue(app._volume_on_step())
        self.assertEqual(app._custom_volume_label(), "Custom volume...")
        self.assertFalse(app._custom_volume_checked())

    def test_empty_steps_fall_back_to_defaults(self):
        app = object.__new__(MechKeysApp)
        app.config = Config(volume_steps=[])
        self.assertEqual(app._volume_steps(), [20, 40, 60, 80, 100])


class TrayThreadingTests(unittest.TestCase):
    def test_reload_config_returns_before_decoding(self):
        app = object.__new__(MechKeysApp)
        app._reload_lock = threading.Lock()
        app._busy_label = ""
        app._refresh_tray = mock.Mock()
        started = threading.Event()
        release = threading.Event()

        def reload_now() -> None:
            started.set()
            release.wait(2.0)

        app._reload_config_now = reload_now
        before = time.monotonic()
        app.reload_config()
        self.assertLess(time.monotonic() - before, 0.5)
        self.assertTrue(started.wait(2.0))
        self.assertTrue(app._reload_lock.locked())
        release.set()
        for _ in range(100):
            if not app._reload_lock.locked():
                break
            time.sleep(0.01)
        self.assertFalse(app._reload_lock.locked())
        self.assertEqual(app._busy_label, "")

    def test_import_flow_runs_on_a_worker_and_rejects_overlap(self):
        app = object.__new__(MechKeysApp)
        app._import_lock = threading.Lock()
        app._notify = mock.Mock()
        started = threading.Event()
        release = threading.Event()

        def flow(folder: bool) -> None:
            started.set()
            release.wait(2.0)

        app._import_pack_flow = flow
        before = time.monotonic()
        app._import_pack(folder=False)
        self.assertLess(time.monotonic() - before, 0.5)
        self.assertTrue(started.wait(2.0))
        self.assertTrue(app._import_lock.locked())
        app._import_pack(folder=False)
        app._notify.assert_called_once()
        release.set()
        for _ in range(100):
            if not app._import_lock.locked():
                break
            time.sleep(0.01)
        self.assertFalse(app._import_lock.locked())


class ScanCacheTests(unittest.TestCase):
    def _library(self, tmp: Path) -> PackLibrary:
        base = tmp / "app"
        user = tmp / "packs"
        user.mkdir(parents=True)
        pack = user / "cached-pack"
        pack.mkdir()
        _write_wav(pack / "KeyA.wav")
        return PackLibrary(base=base, user_dir=user)

    def test_second_scan_uses_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = self._library(Path(tmp))
            library.scan()
            self.assertEqual(len(library.packs), 1)
            with mock.patch.object(
                library, "_read_pack", wraps=library._read_pack
            ) as read:
                library.scan()
            read.assert_not_called()
            self.assertTrue(library.cache_path.exists())

    def test_layout_change_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = self._library(Path(tmp))
            library.scan()
            _write_wav(Path(tmp) / "packs" / "cached-pack" / "Space.wav")
            with mock.patch.object(
                library, "_read_pack", wraps=library._read_pack
            ) as read:
                library.scan()
            read.assert_called_once()

    def test_manifest_edit_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = self._library(Path(tmp))
            pack = Path(tmp) / "packs" / "cached-pack"
            (pack / "pack.json").write_text(
                json.dumps({"schema": 1, "id": "cached-pack", "name": "One"}),
                encoding="utf-8",
            )
            library.scan()
            (pack / "pack.json").write_text(
                json.dumps({"schema": 1, "id": "cached-pack", "name": "Two"}),
                encoding="utf-8",
            )
            with mock.patch.object(
                library, "_read_pack", wraps=library._read_pack
            ) as read:
                library.scan()
            read.assert_called_once()
            self.assertEqual(library.packs[0].name, "Two")

    def test_force_scan_ignores_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = self._library(Path(tmp))
            library.scan()
            with mock.patch.object(
                library, "_read_pack", wraps=library._read_pack
            ) as read:
                library.scan(force=True)
            read.assert_called_once()


class HotkeyConflictTests(unittest.TestCase):
    def test_duplicates_and_invalid_chords_are_reported(self):
        problems = hotkey_conflicts(
            {
                "toggle": "ctrl+alt+f9",
                "volume_up": "ctrl+alt+f9",
                "volume_down": "shift+x",
                "next_pack": "ctrl+alt+m",
                "previous_pack": "",
            }
        )
        self.assertTrue(any("already assigned" in item for item in problems))
        self.assertTrue(any("Ctrl/Alt/Win" in item for item in problems))

    def test_clean_map_has_no_problems(self):
        self.assertEqual(
            hotkey_conflicts(
                {"toggle": "ctrl+alt+f9", "volume_up": "ctrl+alt+up"}
            ),
            [],
        )


class FolderImportTests(unittest.TestCase):
    def test_native_folder_import_converts_flac_and_rewrites_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            source.mkdir()
            data = np.zeros((4410, 1), dtype=np.float32)
            data[10:100] = 0.3
            sf.write(source / "KeyA.flac", data, 44100, subtype="PCM_16")
            (source / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "folder-pack",
                        "name": "Folder Pack",
                        "license": "MIT",
                        "sounds": {"KeyA": {"down": ["KeyA.flac"]}},
                    }
                ),
                encoding="utf-8",
            )
            preview = inspect_pack_folder(source)
            self.assertEqual(preview.kind, "native")
            result = import_pack_folder(source, tmp / "packs")
            self.assertTrue((result.folder / "KeyA.wav").is_file())
            manifest = json.loads(
                (result.folder / "pack.json").read_text(encoding="utf-8")
            )
            self.assertEqual(
                manifest["sounds"]["KeyA"]["down"], ["KeyA.wav"]
            )

    def test_v2_folder_is_importable_from_a_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "v2"
            _write_wav(source / "sound.wav", seconds=0.3)
            (source / "config.json").write_text(
                json.dumps(
                    {
                        "config_version": "2",
                        "id": "v2-folder",
                        "name": "V2 Folder",
                        "author": "Tester",
                        "license": "MIT",
                        "definition_method": "single",
                        "audio_file": "sound.wav",
                        "definitions": {
                            "KeyA": {"timing": [[0, 100]]},
                            "Space": {"timing": [[100, 200]]},
                        },
                    }
                ),
                encoding="utf-8",
            )
            preview = inspect_pack_source(source)
            self.assertEqual(preview.kind, "mechvibes-v2")
            result = import_pack_source(source, tmp / "packs")
            self.assertTrue(result.folder.is_dir())
            library = PackLibrary(tmp, tmp / "packs")
            library.scan()
            pack = library.find("v2-folder")
            self.assertIsNotNone(pack)
            self.assertTrue(pack.converted_from == "" or Path(pack.converted_from).is_dir())

    def test_malformed_sources_raise_pack_import_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            bad_zip = tmp / "bad.zip"
            bad_zip.write_bytes(b"not really a zip")
            with self.assertRaises(PackImportError):
                inspect_pack_source(bad_zip)
            empty = tmp / "empty"
            empty.mkdir()
            with self.assertRaises(PackImportError):
                inspect_pack_source(empty)

    def test_random_zip_bytes_never_escape_pack_import_error(self):
        rng = random.Random(1027)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for index in range(8):
                path = tmp / f"fuzz-{index}.zip"
                path.write_bytes(bytes(rng.randrange(256) for _ in range(64)))
                try:
                    inspect_pack_zip(path)
                except PackImportError:
                    pass


class AudioWatchdogTests(unittest.TestCase):
    def test_watchdog_follows_default_output_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_wav(Path(tmp) / "KeyA.wav")
            engine = AudioEngine(Path(tmp))
            engine._stream = mock.Mock(active=True)
            engine._device_hint = ""
            engine._default_signature = ("old-device",)
            engine._default_output_signature = mock.Mock(
                return_value=("new-device",)
            )
            engine._open_stream = mock.Mock()
            engine._notify = mock.Mock()
            with mock.patch.object(
                engine._stop_event, "wait", side_effect=[False, True]
            ):
                engine._watch_audio()
            engine._open_stream.assert_called_once()
            self.assertEqual(engine._device_changes, 1)
            engine._notify.assert_called_once()
            self.assertIn("changed", engine._notify.call_args.args[1].casefold())


class UpgradeCliTests(unittest.TestCase):
    def test_new_commands_parse(self):
        from mechkeys.app import build_parser

        args = build_parser().parse_args(
            [
                "--validate",
                "--validate-pack",
                "source",
                "--list-inputs",
                "--random-pack",
                "--favorite",
                "my-pack",
                "--json",
            ]
        )
        self.assertTrue(args.validate)
        self.assertEqual(args.validate_pack, "source")
        self.assertTrue(args.list_inputs)
        self.assertTrue(args.random_pack)
        self.assertEqual(args.favorite, "my-pack")
        self.assertTrue(args.json)


class AudioOptionTests(unittest.TestCase):
    def test_engine_exposes_audio_options_without_opening_a_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_wav(Path(tmp) / "KeyA.wav")
            engine = AudioEngine(
                Path(tmp),
                exclusive=True,
                blocksize=256,
                sample_rate=48000,
            )
            info = engine.describe()
            self.assertTrue(info["exclusive"])
            self.assertEqual(info["blocksize"], 256)
            self.assertEqual(info["requested_sample_rate"], 48000)
            engine.set_audio_options(blocksize=512, sample_rate=0)
            info = engine.describe()
            self.assertEqual(info["blocksize"], 512)
            self.assertEqual(info["requested_sample_rate"], 0)

    def test_pitch_shift_and_resample_keep_shapes_and_finite_values(self):
        sample = np.random.default_rng(7).standard_normal((1000, 2)).astype(
            np.float32
        ) * 0.1
        shifted = _pitch_shift(sample, 1.1)
        self.assertEqual(len(shifted), 909)
        self.assertTrue(np.isfinite(shifted).all())
        resampled = _resample(sample, 48000, 44100)
        self.assertEqual(len(resampled), 919)
        self.assertTrue(np.isfinite(resampled).all())


class SourceDispatchTests(unittest.TestCase):
    def test_import_pack_source_accepts_zip_and_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            folder = tmp / "pack"
            _write_wav(folder / "KeyA.wav")
            (folder / "pack.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "id": "dispatch-folder",
                        "name": "Dispatch Folder",
                    }
                ),
                encoding="utf-8",
            )
            zip_path = tmp / "pack.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr(
                    "pack.json",
                    (folder / "pack.json").read_text(encoding="utf-8"),
                )
                archive.write(folder / "KeyA.wav", "KeyA.wav")
            folder_result = import_pack_source(
                folder, tmp / "packs", replace=False
            )
            self.assertTrue(folder_result.folder.is_dir())
            zip_result = import_pack_zip(
                zip_path, tmp / "other", replace=False
            )
            self.assertTrue(zip_result.folder.is_dir())


if __name__ == "__main__":
    unittest.main()
