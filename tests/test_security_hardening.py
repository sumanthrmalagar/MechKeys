"""Regression tests for release-security hardening."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
import wave
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys import audio, control, importer
from mechkeys.control import ControlServer


class ZipHardeningTests(unittest.TestCase):
    def _zip(self, root: Path, entries: dict[str, bytes]) -> Path:
        path = root / "pack.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        return path

    def test_manifest_has_a_tighter_size_limit_than_ordinary_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._zip(
                root,
                {"config.json": b'{"padding":"' + b"x" * 64 + b'"}'},
            )
            with mock.patch.object(importer, "MAX_MANIFEST_BYTES", 16):
                with self.assertRaises(importer.PackImportError) as raised:
                    importer.inspect_pack_zip(path)
            self.assertIn("Manifest is larger", str(raised.exception))

    def test_case_insensitive_duplicate_entries_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._zip(
                root,
                {"KeyA.wav": b"a", "keya.WAV": b"b", "pack.json": b"{}"},
            )
            with self.assertRaises(importer.PackImportError) as raised:
                importer.inspect_pack_zip(path)
            self.assertIn("Duplicate ZIP entry", str(raised.exception))

    def test_windows_trailing_dot_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._zip(root, {"KeyA.wav.": b"a", "pack.json": b"{}"})
            with self.assertRaises(importer.PackImportError) as raised:
                importer.inspect_pack_zip(path)
            self.assertIn("Unsafe ZIP entry", str(raised.exception))

    def test_windows_reserved_name_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = self._zip(root, {"NUL.wav": b"a", "pack.json": b"{}"})
            with self.assertRaises(importer.PackImportError) as raised:
                importer.inspect_pack_zip(path)
            self.assertIn("Unsafe ZIP entry", str(raised.exception))


class ConversionBudgetTests(unittest.TestCase):
    def _v2_pack(self, root: Path, count: int) -> Path:
        source = root / "source"
        source.mkdir()
        wav = source / "one.wav"
        with wave.open(str(wav), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(44100)
            handle.writeframes(b"\0\0" * 4410)
        definitions = {
            f"Key{chr(65 + i)}": {
                "audio_file": "one.wav",
                "timing": [[0, 5 + i]],
            }
            for i in range(count)
        }
        (source / "config.json").write_text(
            json.dumps(
                {
                    "name": "Budget",
                    "author": "Test",
                    "license": "MIT",
                    "audio_file": "one.wav",
                    "definition_method": "single",
                    "definitions": definitions,
                }
            ),
            encoding="utf-8",
        )
        return source

    def test_converted_file_count_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._v2_pack(root, 3)
            with mock.patch.object(importer, "MAX_OUTPUT_FILES", 2):
                with self.assertRaises(importer.PackImportError) as raised:
                    importer.convert_mechvibes_v2_folder(source, root / "out")
            self.assertIn("too many files", str(raised.exception))

    def test_converted_byte_count_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self._v2_pack(root, 1)
            with mock.patch.object(importer, "MAX_OUTPUT_BYTES", 64):
                with self.assertRaises(importer.PackImportError) as raised:
                    importer.convert_mechvibes_v2_folder(source, root / "out")
            self.assertIn("larger than", str(raised.exception))


class AudioResourceHardeningTests(unittest.TestCase):
    def test_absurd_channel_count_is_rejected_before_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "many.wav"
            with wave.open(str(path), "wb") as handle:
                handle.setnchannels(65535)
                handle.setsampwidth(1)
                handle.setframerate(44100)
                handle.writeframes(b"\0" * 65535)
            with self.assertRaises(audio.AudioError) as raised:
                audio._read_audio_file(path)
            self.assertIn("channel count", str(raised.exception))

    def test_absurd_sample_rate_is_rejected_before_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fast.wav"
            with wave.open(str(path), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(1_000_000)
                handle.writeframes(b"\0\0" * 100)
            with self.assertRaises(audio.AudioError) as raised:
                audio._read_audio_file(path)
            self.assertIn("sample rate", str(raised.exception))


class ControlChannelHardeningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = mock.patch.object(control, "control_dir", lambda create=True: self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unsafe_command_ids_are_rejected(self):
        with self.assertRaises(ValueError):
            control.send_action("ping", command_id="../escape", timeout=0)
        with self.assertRaises(ValueError):
            control.send_action("ping", command_id="a/b", timeout=0)
        with self.assertRaises(ValueError):
            control.send_action("x" * 100, timeout=0)

    def test_malformed_inbox_id_cannot_write_outside_outbox(self):
        inbox = control._inbox()
        outbox = control._outbox()
        (inbox / "0001.json").write_text(
            json.dumps({"id": "../../escape", "action": "ping", "payload": {}}),
            encoding="utf-8",
        )
        server = ControlServer(lambda action, payload: {"ok": True})
        self.assertEqual(server.poll_once(), 1)
        self.assertFalse((self.root.parent / "escape.json").exists())
        self.assertFalse((self.root / "escape.json").exists())
        results = list(outbox.glob("*.json"))
        self.assertEqual(len(results), 1)
        self.assertFalse(json.loads(results[0].read_text(encoding="utf-8"))["ok"])

    def test_oversized_inbox_file_is_ignored(self):
        inbox = control._inbox()
        with (inbox / "0001.json").open("w", encoding="utf-8") as handle:
            handle.write("{" + "x" * (control.MAX_CONTROL_BYTES + 1))
        server = ControlServer(lambda action, payload: {"ok": True})
        self.assertEqual(server.poll_once(), 0)
        self.assertTrue((inbox / "0001.json").exists())

    def test_atomic_writer_leaves_no_temp_files(self):
        target = self.root / "out.json"
        control._atomic_write_json(target, {"ok": True})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["ok"], True)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def _command(self, command_id: str, action: str = "toggle") -> Path:
        inbox = control._inbox()
        path = inbox / "0001.json"
        path.write_text(
            json.dumps(
                {
                    "id": command_id,
                    "action": action,
                    "payload": {},
                    "created": time.time(),
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_failed_result_write_retries_without_replaying_action(self):
        calls: list[str] = []

        def handler(action, payload):
            calls.append(action)
            return {"ok": True, "message": "done"}

        command_path = self._command("abc123")
        outbox = control._outbox()
        server = ControlServer(handler)
        real_write = control._atomic_write_json
        state = {"failed": False}

        def flaky_write(path, data):
            if path.parent == outbox and not state["failed"]:
                state["failed"] = True
                raise OSError("disk full")
            return real_write(path, data)

        with mock.patch.object(control, "_atomic_write_json", side_effect=flaky_write):
            self.assertEqual(server.poll_once(), 0)
            self.assertEqual(calls, ["toggle"])
            self.assertTrue(command_path.exists())
            self.assertEqual(server.poll_once(), 1)
        self.assertEqual(calls, ["toggle"])
        self.assertFalse(command_path.exists())
        self.assertTrue((outbox / "abc123.json").exists())

    def test_existing_result_skips_a_replayed_action(self):
        calls: list[str] = []

        def handler(action, payload):
            calls.append(action)
            return {"ok": True}

        command_path = self._command("done-id")
        time.sleep(0.01)
        result_path = control._outbox() / "done-id.json"
        control._atomic_write_json(result_path, {"id": "done-id", "ok": True})
        server = ControlServer(handler)
        self.assertEqual(server.poll_once(), 1)
        self.assertEqual(calls, [])
        self.assertFalse(command_path.exists())


if __name__ == "__main__":
    unittest.main()
