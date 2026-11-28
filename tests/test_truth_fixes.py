"""Regression tests for the November 2026 truth/recovery audit fixes."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys import control
from mechkeys.app import MechKeysApp
from mechkeys.audio import (
    _normalize_pack,
    device_selector,
    display_device_hint,
    match_output_devices,
    split_device_selector,
)
from mechkeys.config import (
    Config,
    ConfigError,
    load_config,
    mtime_ns,
    read_config,
    save_config,
)
from mechkeys.diagnostics import redact_text, redact_value
from mechkeys.importer import (
    CONVERTER_VERSION,
    PackImportError,
    _finish_import,
    _metadata,
    _validate_folder_source,
    ImportPreview,
    inspect_pack_folder,
    inspect_pack_source,
    recover_interrupted_imports,
)
from mechkeys.packs import PackInfo, PackLibrary


class ConfigBoundaryTests(unittest.TestCase):
    def test_deeply_nested_json_becomes_a_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
            with self.assertRaises(ConfigError):
                read_config(path)
            config = load_config(path)
            self.assertTrue(config.load_error)
            self.assertFalse(config.enabled is None)

    @unittest.skipUnless(
        sys.version_info >= (3, 11),
        "The integer digit limit was added in Python 3.11",
    )
    def test_huge_integer_becomes_a_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"volume": ' + "9" * 5000 + "}", encoding="utf-8")
            with self.assertRaises(ConfigError):
                read_config(path)
            config = load_config(path)
            self.assertTrue(config.load_error)


class SaveFailureTests(unittest.TestCase):
    def _app(self, config: Config) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = config
        app.config_file = Path("config.json")
        app._lock = threading.RLock()
        app._apply_lock = threading.RLock()
        app._config_mtime = 123
        app._config_error_mtime = None
        app._config_write_warned = False
        app._config_save_notified = False
        app._last_save_error = ""
        app._active_fingerprint = ""
        app.output_hint = ""
        app.audio = mock.Mock()
        app.audio.describe.return_value = {"stream_active": True}
        app.router = mock.Mock(using_fallback=False, is_running=True)
        app._refresh_tray = mock.Mock()
        app._notify = mock.Mock()
        app._notify_save_failure = MechKeysApp._notify_save_failure.__get__(app)
        app._pause_is_active = mock.Mock(return_value=False)
        app._quiet_hours_active = mock.Mock(return_value=False)
        app._process_mute = False
        app._mic_mute = False
        app._last_effective = True
        app._settings_open = False
        return app

    def test_save_failure_is_reported_not_swallowed(self):
        app = self._app(Config())
        with mock.patch(
            "mechkeys.app.save_config", side_effect=ConfigError("read-only")
        ), mock.patch("mechkeys.app.mtime_ns", return_value=123):
            self.assertFalse(app._save_config_locked())
        self.assertIn("read-only", app._last_save_error)
        app._notify.assert_called_once()

    def test_toggle_returns_false_when_the_write_fails(self):
        app = self._app(Config(enabled=True))
        app._save_config_locked = mock.Mock(return_value=False)
        self.assertFalse(app.toggle())
        self.assertFalse(app.config.enabled)

    def test_settings_apply_returns_an_error_when_save_fails(self):
        app = self._app(Config())
        app.library = mock.Mock()
        app.library.find.return_value = PackInfo(
            id="p", name="P", folder=Path("packs/p")
        )
        app.active_pack = app.library.find.return_value
        app._apply_router_settings = mock.Mock()
        app._sync_process_watch = mock.Mock()
        app._sync_mouse_sounds = mock.Mock()
        app._sync_mic_watch = mock.Mock()
        app._rebuild_tray_menu = mock.Mock()
        app._save_config_locked = mock.Mock(return_value=False)
        app._last_save_error = "disk full"
        with mock.patch("mechkeys.app.is_startup_enabled", return_value=True):
            error = app.apply_settings(
                enabled=True,
                key_up=True,
                volume=0.5,
                random_pitch=0.0,
                min_interval_ms=10,
                hotkey="ctrl+alt+f9",
                sound_pack="p",
                output_device="",
                startup=True,
            )
        self.assertIsNotNone(error)
        self.assertIn("disk full", error)


class ProfileCapTests(unittest.TestCase):
    def _app(self) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = Config(
            profiles={f"P{i}": {"volume": 0.5} for i in range(32)}
        )
        app._lock = threading.RLock()
        app._apply_lock = threading.RLock()
        app._save_config_locked = mock.Mock(return_value=True)
        app._notify = mock.Mock()
        app._rebuild_tray_menu = mock.Mock()
        app._refresh_tray = mock.Mock()
        return app

    def test_saving_a_33rd_profile_is_refused(self):
        from mechkeys.profiles import MAX_PROFILES

        app = self._app()
        oldest = next(iter(app.config.profiles))
        error = app.save_current_profile_result("New")
        self.assertIsNotNone(error)
        self.assertIn(str(MAX_PROFILES), error)
        self.assertIn(oldest, app.config.profiles)
        self.assertNotIn("New", app.config.profiles)


class ControlJournalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patch = mock.patch(
            "mechkeys.control.local_appdata_dir",
            return_value=Path(self._tmp.name),
        )
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def test_a_timed_out_non_idempotent_command_runs_once(self):
        calls: list[str] = []

        def handler(action, payload):
            calls.append(action)
            return {"message": "done"}

        server = control.ControlServer(handler)
        command_id = "abc123"
        # timeout=0 forces the "CLI gave up" path but keeps the command file.
        self.assertIsNone(
            control.send_action(
                "next_pack",
                timeout=0.0,
                command_id=command_id,
                keep_on_timeout=True,
            )
        )
        server.poll_once()
        server.poll_once()
        self.assertEqual(calls, ["next_pack"])

        answer: dict = {}

        def ask() -> None:
            answer["result"] = control.query_command(command_id)

        thread = threading.Thread(target=ask, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while thread.is_alive() and time.monotonic() < deadline:
            server.poll_once()
            time.sleep(0.02)
        thread.join(timeout=1.0)

        data = (answer.get("result") or {}).get("data") or {}
        self.assertTrue(data.get("processed"))
        self.assertEqual(data.get("result", {}).get("message"), "done")

    def test_query_reports_in_flight_and_unknown(self):
        server = control.ControlServer(lambda action, payload: {"message": "ok"})
        server._mark_started("running")
        result = server._command_status("q", "running")
        self.assertTrue(result["data"]["in_flight"])
        result = server._command_status("q", "never-seen")
        self.assertFalse(result["data"]["processed"])


class ReloadConsistencyTests(unittest.TestCase):
    def _app(self, config: Config) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = config
        app.config_file = Path("config.json")
        app._lock = threading.RLock()
        app._apply_lock = threading.RLock()
        app._config_mtime = 123
        app._config_error_mtime = None
        app._config_write_warned = False
        app._config_save_notified = False
        app._last_save_error = ""
        app._save_config_locked = mock.Mock(return_value=True)
        app._notify = mock.Mock()
        app._refresh_tray = mock.Mock()
        app._rebuild_tray_menu = mock.Mock()
        app._apply_router_settings = mock.Mock()
        app._sync_process_watch = mock.Mock()
        app._sync_mouse_sounds = mock.Mock()
        app._sync_mic_watch = mock.Mock()
        app._pause_is_active = mock.Mock(return_value=False)
        app._quiet_hours_active = mock.Mock(return_value=False)
        app._process_mute = False
        app._mic_mute = False
        app._last_effective = True
        app._active_fingerprint = ""
        app.output_hint = config.output_device
        app.audio = mock.Mock()
        app.router = mock.Mock(using_fallback=False, is_running=True)
        return app

    def test_missing_pack_is_not_left_in_the_config(self):
        old_pack = PackInfo(id="old", name="Old", folder=Path("packs/old"))
        app = self._app(Config(sound_pack="old"))
        app.active_pack = old_pack
        app.library = mock.Mock()
        app.library.find.return_value = None
        app.library.resolve.return_value = old_pack
        new_config = Config(sound_pack="missing")

        app._apply_new_config_impl(new_config)

        self.assertEqual(app.config.sound_pack, "old")
        messages = [call.args[1] for call in app._notify.call_args_list]
        self.assertTrue(any("not found" in message for message in messages))

    def test_same_id_content_change_forces_a_reload(self):
        folder = Path("packs/current")
        current = PackInfo(id="pack", name="Pack", folder=folder)
        app = self._app(Config(sound_pack="pack"))
        app.active_pack = current
        app._active_fingerprint = "old"
        app.library = mock.Mock()
        app.library.find.return_value = current
        app.library.resolve.return_value = current

        with mock.patch(
            "mechkeys.app.pack_fingerprint", return_value="new"
        ):
            app._apply_new_config_impl(Config(sound_pack="pack"))

        app.audio.set_pack.assert_called_once_with(current)

    def test_status_reports_no_output_and_fallback_input(self):
        app = self._app(Config(enabled=True))
        app.audio.describe.return_value = {"stream_active": False}
        app.router = mock.Mock(using_fallback=True, is_running=True)
        self.assertEqual(app._state_label(), "NO OUTPUT")
        status = app._input_status()
        self.assertTrue(status["fallback"])
        self.assertTrue(status["running"])
        self.assertIn("fallback", status["backend"])


class ActionTruthTests(unittest.TestCase):
    def _app(self) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = Config()
        app._lock = threading.RLock()
        app._apply_lock = threading.RLock()
        app._notify = mock.Mock()
        app.library = mock.Mock()
        app.library.packs = []
        app.library.find.return_value = None
        app.active_pack = None
        return app

    def test_next_profile_without_profiles_is_not_success(self):
        app = self._app()
        result = app._handle_control("next_profile", {})
        self.assertFalse(result.get("ok"))

    def test_random_pack_without_packs_is_not_success(self):
        app = self._app()
        result = app._handle_control("random_pack", {})
        self.assertFalse(result.get("ok"))


class ImportRecoveryTests(unittest.TestCase):
    def test_marker_restores_a_missing_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "pack"
            backup = root / ".pack.replaced-123"
            backup.mkdir()
            (backup / "old.txt").write_text("old", encoding="utf-8")
            marker = root / ".pack.replacing.json"
            marker.write_text(
                json.dumps(
                    {"dest": "pack", "backup": backup.name, "phase": "move"}
                ),
                encoding="utf-8",
            )

            warnings = recover_interrupted_imports(root)

            self.assertTrue((dest / "old.txt").is_file())
            self.assertFalse(backup.exists())
            self.assertFalse(marker.exists())
            self.assertTrue(warnings)

    def test_legacy_backup_without_marker_is_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / ".pack.replaced-99"
            backup.mkdir()
            (backup / "old.txt").write_text("old", encoding="utf-8")

            recover_interrupted_imports(root)

            self.assertTrue((root / "pack" / "old.txt").is_file())
            self.assertFalse(backup.exists())

    def test_successful_replacement_leaves_no_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "packs" / "pack"
            dest.mkdir(parents=True)
            (dest / "old.txt").write_text("old", encoding="utf-8")
            output = root / "output"
            output.mkdir()
            (output / "new.txt").write_text("new", encoding="utf-8")
            preview = ImportPreview(path=root, name="P", pack_id="pack")

            _finish_import(output, dest, preview, [], "src.zip")

            self.assertTrue((dest / "new.txt").is_file())
            self.assertEqual(list(dest.parent.glob(".*.replacing.json")), [])
            self.assertEqual(list(dest.parent.glob(".*.replaced-*")), [])
            self.assertEqual(list(dest.parent.glob(".*.incoming-*")), [])

    def test_failed_swap_restores_the_previous_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = root / "packs" / "pack"
            dest.mkdir(parents=True)
            (dest / "old.txt").write_text("old", encoding="utf-8")
            output = root / "output"
            output.mkdir()
            (output / "new.txt").write_text("new", encoding="utf-8")
            preview = ImportPreview(path=root, name="P", pack_id="pack")

            real_replace = os.replace

            def flaky_replace(src, dst):
                if ".incoming-" in str(src):
                    raise OSError("swap failed")
                return real_replace(src, dst)

            with mock.patch(
                "mechkeys.importer.os.replace", side_effect=flaky_replace
            ):
                with self.assertRaises(OSError):
                    _finish_import(output, dest, preview, [], "src.zip")

            self.assertTrue((dest / "old.txt").is_file())
            self.assertFalse((dest / "new.txt").exists())
            self.assertEqual(list(dest.parent.glob(".*.replacing.json")), [])
            self.assertEqual(list(dest.parent.glob(".*.replaced-*")), [])
            self.assertEqual(list(dest.parent.glob(".*.incoming-*")), [])


class FolderSourceLimitTests(unittest.TestCase):
    def _folder(self, root: Path) -> Path:
        folder = root / "pack"
        folder.mkdir()
        return folder

    def test_too_many_files_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(Path(tmp))
            for index in range(3):
                (folder / f"f{index}.txt").write_text("x", encoding="utf-8")
            with mock.patch("mechkeys.importer.MAX_FILES", 2):
                with self.assertRaises(PackImportError):
                    _validate_folder_source(folder)

    def test_oversized_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(Path(tmp))
            (folder / "big.wav").write_bytes(b"0" * 32)
            with mock.patch("mechkeys.importer.MAX_FILE_BYTES", 16):
                with self.assertRaises(PackImportError):
                    _validate_folder_source(folder)

    def test_oversized_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(Path(tmp))
            (folder / "pack.json").write_text("{" + " " * 100 + "}", encoding="utf-8")
            with mock.patch("mechkeys.importer.MAX_MANIFEST_BYTES", 16):
                with self.assertRaises(PackImportError):
                    _validate_folder_source(folder)

    @unittest.skipIf(
        sys.platform.startswith("win"),
        "Windows treats a colon in a path as an alternate data stream",
    )
    def test_colon_component_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(Path(tmp))
            (folder / "evil:stream.wav").write_bytes(b"0")
            with self.assertRaises(PackImportError):
                _validate_folder_source(folder)

    def test_symlinked_audio_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = self._folder(root)
            target = root / "private.wav"
            target.write_bytes(b"0")
            try:
                os.symlink(target, folder / "sample.wav")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available on this host")
            with self.assertRaises(PackImportError):
                _validate_folder_source(folder)

    def test_metadata_is_truncated_at_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(Path(tmp))
            metadata = _metadata(
                folder,
                {"name": "N" * 5000, "author": "A" * 5000},
                {},
                license_override="",
                source_override="",
                name_override="",
            )
            self.assertLessEqual(len(metadata["name"]), 120)
            self.assertLessEqual(len(metadata["author"]), 120)

    def test_inspect_rejects_a_folder_above_the_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = self._folder(Path(tmp))
            (folder / "pack.json").write_text("{}", encoding="utf-8")
            (folder / "a.wav").write_bytes(b"0")
            with mock.patch("mechkeys.importer.MAX_MANIFEST_BYTES", 1):
                with self.assertRaises(PackImportError):
                    inspect_pack_folder(folder)

    def test_zip_drive_prefix_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "pack.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("C:/evil.wav", b"0")
            with self.assertRaises(PackImportError):
                inspect_pack_source(archive)


class ConvertedCacheVersionTests(unittest.TestCase):
    def test_cache_directory_includes_the_converter_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "V2 Pack"
            source.mkdir()
            (source / "config.json").write_text(
                json.dumps({"config_version": 2, "audio_file": "a.wav"}),
                encoding="utf-8",
            )
            sf.write(source / "a.wav", np.zeros(480, dtype=np.float32), 48000)

            def fake_convert(folder, output, **kwargs):
                output.mkdir(parents=True, exist_ok=True)
                (output / "a.wav").write_bytes(b"0")
                (output / "pack.json").write_text(
                    json.dumps(
                        {
                            "schema": 1,
                            "id": "v2-pack",
                            "name": "V2 Pack",
                            "sounds": {"regular": {"down": ["a.wav"], "up": []}},
                        }
                    ),
                    encoding="utf-8",
                )

            library = PackLibrary(
                base=root,
                user_dir=root / "packs",
                cache_path=root / "cache.json",
            )
            with mock.patch(
                "mechkeys.packs.data_dir", return_value=root / "data"
            ), mock.patch(
                "mechkeys.importer.convert_mechvibes_v2_folder",
                side_effect=fake_convert,
            ):
                info = library._read_converted_v2(source, False)

            self.assertIsNotNone(info)
            cache_dirs = list((root / "data" / "converted").iterdir())
            self.assertTrue(
                any(f"-v{CONVERTER_VERSION}-" in item.name for item in cache_dirs),
                [item.name for item in cache_dirs],
            )


class PackGainOrderTests(unittest.TestCase):
    def test_pack_gain_survives_loudness_matching(self):
        def rms(gain: float) -> float:
            sample = np.full((4800, 1), 0.1, dtype=np.float32)
            down = {"regular": [sample]}
            _normalize_pack(
                down, {}, "loudness", gain, loudness_match=True
            )
            return float(np.sqrt(np.mean(sample**2)))

        quiet = rms(0.25)
        full = rms(1.0)
        self.assertGreater(full, quiet * 2.0)


class DeviceSelectorTests(unittest.TestCase):
    def test_selector_roundtrip_and_display(self):
        selector = device_selector("Speakers", "Windows WASAPI")
        self.assertEqual(selector, "Speakers :: Windows WASAPI")
        self.assertEqual(
            split_device_selector(selector), ("Speakers", "Windows WASAPI")
        )
        self.assertEqual(
            display_device_hint(selector), "Speakers [Windows WASAPI]"
        )
        self.assertEqual(split_device_selector("7"), ("7", ""))
        self.assertEqual(display_device_hint(""), "(automatic)")

    def test_exact_name_and_host_wins_over_the_other_host_api(self):
        devices = [
            {"name": "Speakers", "hostapi": 0, "max_output_channels": 2},
            {"name": "Speakers", "hostapi": 1, "max_output_channels": 2},
            {"name": "Headphones", "hostapi": 0, "max_output_channels": 2},
        ]
        hosts = {0: "Windows WASAPI", 1: "MME"}

        def host_name(info):
            return hosts[info["hostapi"]]

        matches = match_output_devices(
            devices, "Speakers", "MME", host_name
        )
        self.assertEqual(matches[0], 1)
        # A renamed host API falls back to the device name, preferring WASAPI.
        matches = match_output_devices(
            devices, "Speakers", "Renamed Host", host_name
        )
        self.assertEqual(matches[0], 0)
        self.assertIn(1, matches)
        # Legacy bare-name hints still work.
        self.assertEqual(
            match_output_devices(devices, "Headphones", "", host_name), [2]
        )
        self.assertEqual(match_output_devices(devices, "", "", host_name), [])


class ExternalConfigMergeTests(unittest.TestCase):
    @staticmethod
    def _app(path: Path, config: Config) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = config
        app.config_file = path
        app._lock = threading.RLock()
        app._apply_lock = threading.RLock()
        app._config_mtime = mtime_ns(path)
        app._config_baseline = config.to_dict()
        app._config_error_mtime = None
        app._config_write_warned = False
        app._config_save_notified = False
        app._last_save_error = ""
        app._notify = mock.Mock()
        app._refresh_tray = mock.Mock()
        app.reload_config = mock.Mock()
        return app

    def test_external_edit_survives_an_in_app_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(Config(volume=0.8, enabled=True), path)
            app = self._app(path, read_config(path))

            external = read_config(path)
            external.volume = 0.25
            save_config(external, path)
            # Make sure the app sees a different mtime even on a coarse clock.
            os.utime(
                path,
                ns=(time.time_ns(), app._config_mtime + 1_000_000),
            )

            app.config.enabled = False
            self.assertTrue(app._save_config_locked())

            stored = read_config(path)
            self.assertFalse(stored.enabled)
            self.assertAlmostEqual(stored.volume, 0.25)
            self.assertTrue(
                list(path.parent.glob("config.json.external-*.json"))
            )
            app.reload_config.assert_called_once()

    def test_unreadable_external_edit_is_preserved_and_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(Config(volume=0.8), path)
            app = self._app(path, read_config(path))
            path.write_text("{not json", encoding="utf-8")
            os.utime(
                path,
                ns=(time.time_ns(), app._config_mtime + 1_000_000),
            )

            app.config.volume = 0.4
            self.assertTrue(app._save_config_locked())

            stored = read_config(path)
            self.assertAlmostEqual(stored.volume, 0.4)
            backups = list(path.parent.glob("config.json.external-*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), "{not json")


class DiagnosticPrivacyTests(unittest.TestCase):
    def test_home_and_username_are_redacted(self):
        home = str(Path.home())
        user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
        text = f"Config: {home}/MechKeys/config.json\nuser={user}\n"
        redacted = redact_text(text)
        self.assertNotIn(home, redacted)
        self.assertIn("~", redacted)
        if len(user) >= 3:
            self.assertNotIn(user, redacted)
            self.assertIn("<user>", redacted)

    def test_nested_config_values_are_redacted(self):
        home = str(Path.home())
        value = {
            "sounds_dir": home + "/packs",
            "items": [home + "/one"],
            "unchanged": "Speakers",
        }
        redacted = redact_value(value)
        self.assertNotIn(home, redacted["sounds_dir"])
        self.assertNotIn(home, redacted["items"][0])
        self.assertEqual(redacted["unchanged"], "Speakers")


class ExclusivePreviewTests(unittest.TestCase):
    def test_preview_source_is_refused_while_exclusive(self):
        app = object.__new__(MechKeysApp)
        app.audio = mock.Mock()
        app.audio.describe.return_value = {"exclusive_active": True}
        app._notify = mock.Mock()
        self.assertFalse(app.preview_pack_source(Path("unused.zip")))
        app._notify.assert_called_once()

    def test_preview_pack_uses_the_active_engine_in_exclusive_mode(self):
        app = object.__new__(MechKeysApp)
        app.audio = mock.Mock()
        app.audio.describe.return_value = {"exclusive_active": True}
        app._preview_lock = threading.Lock()
        app._preview_playing = threading.Event()
        app._apply_lock = threading.RLock()
        app._notify = mock.Mock()
        app._sounds_active = mock.Mock(return_value=True)
        current = PackInfo(id="current", name="Current", folder=Path("packs/c"))
        other = PackInfo(id="other", name="Other", folder=Path("packs/o"))
        app.active_pack = current
        app.config = Config()
        played = threading.Event()

        def play(player, key_up):
            played.set()

        app._play_preview = play

        self.assertTrue(app.preview_pack(other))
        self.assertTrue(played.wait(2.0))
        deadline = time.monotonic() + 2.0
        while app._preview_lock.locked() and time.monotonic() < deadline:
            time.sleep(0.01)

        self.assertFalse(app._preview_lock.locked())
        app.audio.describe.assert_not_called()
        self.assertEqual(
            app.audio.set_pack.call_args_list,
            [mock.call(other), mock.call(current)],
        )
        app._notify.assert_not_called()

    def test_exclusive_benchmark_skips_live_audio_when_app_is_running(self):
        from mechkeys.app import _benchmark_cli

        pack = PackInfo(id="p", name="Pack", folder=Path("packs/p"))
        library = mock.Mock()
        library.resolve.return_value = pack
        output = io.StringIO()
        with mock.patch(
            "mechkeys.app._pack_library", return_value=library
        ), mock.patch(
            "mechkeys.benchmark.benchmark_pack", return_value={"ok": True}
        ), mock.patch(
            "mechkeys.app.instance_running", return_value=True
        ), mock.patch(
            "mechkeys.app.AudioEngine"
        ) as engine_cls, contextlib.redirect_stdout(output):
            code = _benchmark_cli(Config(audio_exclusive=True), 0.1)
        self.assertEqual(code, 0)
        engine_cls.assert_not_called()
        self.assertIn("exclusive mode", output.getvalue())
        self.assertIn("WASAPI exclusive mode is enabled", output.getvalue())


if __name__ == "__main__":
    unittest.main()
