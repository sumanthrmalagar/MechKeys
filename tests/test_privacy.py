"""Privacy regression tests: logs, traces and diagnostics must not contain keys."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.app import MechKeysApp
from mechkeys.config import Config
from mechkeys.diagnostics import export_diagnostics, read_log_tail
from mechkeys.hook import classify_key, w3c_key_name
from mechkeys.privacy import (
    purge_legacy_trace_files,
    sanitize_log_text,
    scrub_log_files,
)


class LogSanitizerTests(unittest.TestCase):
    def test_legacy_key_sound_lines_lose_the_key(self):
        text = (
            "2026-01-01 10:00:00,000 DEBUG    mechkeys.app: "
            "Key sound: regular (KeyA)\n"
            "2026-01-01 10:00:00,010 DEBUG    mechkeys.app: "
            "Key-up sound: space (Space)\n"
            "2026-01-01 10:00:00,020 INFO     mechkeys.tracing: "
            "TRACE key=KeyA total=1.2ms  router->queue=1.0ms\n"
            "10.000\trouter\tKeyA\t0.000\n"
            "10.100\tqueued\tKeyA\t0.900\n"
        )
        cleaned = sanitize_log_text(text)
        for leaked in ("KeyA", "Space", " key="):
            self.assertNotIn(leaked, cleaned)
        self.assertIn("Key sound: regular", cleaned)
        self.assertIn("Key-up sound: space", cleaned)
        self.assertIn("TRACE total=1.2ms", cleaned)
        self.assertIn("10.100\tqueued\t-\t0.900", cleaned)

    def test_scrub_rewrites_active_and_rotated_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "mechkeys.log"
            rotated = Path(tmp) / "mechkeys.log.1"
            log.write_text("Key sound: regular (KeyQ)\n", encoding="utf-8")
            rotated.write_text("TRACE key=KeyW total=2.0ms\n", encoding="utf-8")
            self.assertEqual(scrub_log_files(log), 2)
            self.assertNotIn("KeyQ", log.read_text(encoding="utf-8"))
            self.assertNotIn("KeyW", rotated.read_text(encoding="utf-8"))

    def test_health_log_tail_is_sanitized_even_if_startup_scrub_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "mechkeys.log"
            log.write_text(
                "Key sound: regular (KeyA)\nTRACE key=KeyB total=1.0ms\n",
                encoding="utf-8",
            )
            tail = read_log_tail(log)
            self.assertNotIn("KeyA", tail)
            self.assertNotIn("KeyB", tail)
            self.assertIn("Key sound: regular", tail)

    def test_stale_legacy_trace_files_are_removed_and_current_traces_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / "mechkeys-trace-123.log"
            live = Path(tmp) / "mechkeys-trace-456.log"
            current = Path(tmp) / "mechkeys-trace-789-1.log"
            old.write_text(
                "# millis\tpoint\tkey\tduration_ms\n"
                "1.000\tqueued\tKeyA\t1.000\n",
                encoding="utf-8",
            )
            live.write_text("1\tqueued\tKeyB\t1\n", encoding="utf-8")
            current.write_text(
                "# millis\tpoint\tevent\tduration_ms\n"
                "1.000\tqueued\te42\t1.000\n"
                "2.000\tqueued\t-\t0.500\n",
                encoding="utf-8",
            )
            very_old = 1_600_000_000
            os.utime(old, (very_old, very_old))
            os.utime(current, (very_old, very_old))
            self.assertEqual(purge_legacy_trace_files(Path(tmp)), 1)
            self.assertFalse(old.exists())
            self.assertTrue(live.exists())
            self.assertTrue(current.exists())

    def test_headerless_legacy_trace_rows_are_still_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            headerless = Path(tmp) / "mechkeys-trace-100.log"
            headerless.write_text("1.000\tqueued\tSpace\t1.000\n", encoding="utf-8")
            very_old = 1_600_000_000
            os.utime(headerless, (very_old, very_old))
            self.assertEqual(purge_legacy_trace_files(Path(tmp)), 1)
            self.assertFalse(headerless.exists())

    def test_empty_or_unrecognised_trace_file_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "mechkeys-trace-101.log"
            empty.write_text("", encoding="utf-8")
            very_old = 1_600_000_000
            os.utime(empty, (very_old, very_old))
            self.assertEqual(purge_legacy_trace_files(Path(tmp)), 0)
            self.assertTrue(empty.exists())


class DummyInputLogTests(unittest.TestCase):
    def _app(self) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.config = Config(volume=0.8, key_up=True)
        app.audio = mock.Mock()
        app._sounds_active = lambda: True  # type: ignore[method-assign]
        app._preview_playing = threading.Event()
        return app

    def test_debug_logs_do_not_record_a_typed_word(self):
        app = self._app()
        # A dummy sequence of physical key names, one per character.
        sequence = ["KeyS", "KeyE", "KeyC", "KeyR", "KeyE", "KeyT"]
        with self.assertLogs("mechkeys.app", level="DEBUG") as captured:
            for key in sequence:
                app._on_sound("regular", key)
                app._on_key_up("regular", key)
        text = "\n".join(captured.output)
        for key in sequence:
            self.assertNotIn(key, text)
        self.assertNotIn("(Key", text)
        self.assertNotIn("secret", text.casefold())
        self.assertIn("Key sound: regular", text)
        self.assertIn("Key-up sound: regular", text)
        self.assertEqual(app.audio.play.call_count, len(sequence))
        self.assertEqual(app.audio.play_up.call_count, len(sequence))

    def test_classified_pynput_characters_do_not_reach_debug_logs(self):
        from pynput import keyboard

        app = self._app()
        with self.assertLogs("mechkeys.app", level="DEBUG") as captured:
            for char in "secret":
                key = keyboard.KeyCode.from_char(char)
                app._on_sound(classify_key(key) or "regular", w3c_key_name(key))
        text = "\n".join(captured.output)
        self.assertNotIn("KeyS", text)
        self.assertNotIn("KeyE", text)
        self.assertNotIn("(Key", text)
        self.assertNotIn("secret", text.casefold())


class DiagnosticExportPrivacyTests(unittest.TestCase):
    def test_exported_log_is_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "mechkeys.log"
            log.write_text(
                "Key sound: regular (KeyA)\n"
                "Key sound: regular (KeyB)\n"
                "TRACE key=KeyC total=3.0ms\n",
                encoding="utf-8",
            )
            target = root / "diag.zip"
            export_diagnostics(
                target,
                Config(),
                version="test",
                config_path=root / "config.json",
                log_path=log,
                doctor_text="doctor",
                packs_text="packs",
                active_pack="cherry-mx-blue",
            )
            with zipfile.ZipFile(target) as archive:
                log_text = archive.read("log.txt").decode("utf-8")
                readme = archive.read("README.txt").decode("utf-8")
            self.assertNotIn("KeyA", log_text)
            self.assertNotIn("KeyB", log_text)
            self.assertNotIn("KeyC", log_text)
            self.assertIn("Key sound: regular", log_text)
            self.assertIn("captured key", readme)
            self.assertFalse((root / "diag.zip.tmp").exists())


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    unittest.main()
