"""Tests for native and Mechvibes V2 ZIP import."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.audio import SoundBank
from mechkeys.importer import (
    PackImportError,
    _safe_source_path,
    import_pack_zip,
    inspect_pack_zip,
)
from mechkeys.packs import PackLibrary


def _write_wav(path: Path, seconds: float = 1.0, rate: int = 44100) -> None:
    frames = max(1, int(rate * seconds))
    t = np.arange(frames, dtype=np.float32) / rate
    left = np.sin(2.0 * np.pi * 440.0 * t) * np.exp(-4.0 * t)
    right = np.sin(2.0 * np.pi * 660.0 * t) * np.exp(-4.0 * t)
    data = np.stack([left, right], axis=1)
    pcm = np.clip(data * 0.4, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


def _make_zip(path: Path, files: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _json_bytes(data: dict) -> bytes:
    return (json.dumps(data, indent=2) + "\n").encode("utf-8")


def _v2_config(definitions: dict, **extra) -> dict:
    config = {
        "config_version": "2",
        "id": "test-pack",
        "name": "Test Pack",
        "author": "Tester",
        "description": "A test pack.",
        "definition_method": "single",
        "audio_file": "sound.wav",
        "options": {"recommended_volume": 0.8, "random_pitch": False},
        "definitions": definitions,
    }
    config.update(extra)
    return config


class ImportTests(unittest.TestCase):
    def test_inspect_and_import_single_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            _write_wav(source / "sound.wav")
            config = _v2_config(
                {
                    "KeyA": {"timing": [[0, 100]]},
                    "KeyB": {"timing": [[100, 200]]},
                    "Space": {"timing": [[200, 300]]},
                    "Enter": {"timing": [[300, 400]]},
                    "Backspace": {"timing": [[400, 500]]},
                    "ShiftLeft": {"timing": [[500, 600]]},
                    "ControlLeft": {"timing": [[600, 700]]},
                    "F1": {"timing": [[700, 800]]},
                    "ArrowUp": {"timing": [[800, 900]]},
                    "Delete": {"timing": [[900, 1000]]},
                }
            )
            zip_path = tmp / "test-pack.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(config),
                    "sound.wav": (source / "sound.wav").read_bytes(),
                },
            )

            preview = inspect_pack_zip(
                zip_path,
                license_override="MIT",
                source_override="https://example.com/test-pack",
            )
            self.assertEqual(preview.kind, "mechvibes-v2")
            self.assertEqual(preview.name, "Test Pack")
            self.assertEqual(preview.author, "Tester")
            self.assertEqual(preview.license, "MIT")
            self.assertEqual(preview.pack_id, "test-pack")
            self.assertEqual(preview.file_count, 2)
            self.assertGreater(preview.total_bytes, 0)

            dest = tmp / "packs"
            result = import_pack_zip(
                zip_path,
                dest,
                license_override="MIT",
                source_override="https://example.com/test-pack",
            )
            self.assertTrue(result.folder.is_dir())
            self.assertTrue((result.folder / "pack.json").is_file())
            self.assertTrue((result.folder / "mechvibes-config.json").is_file())
            self.assertTrue((result.folder / "audio" / "KeyA.wav").is_file())
            self.assertTrue((result.folder / "audio" / "Space.wav").is_file())

            library = PackLibrary(tmp, dest)
            library.scan()
            pack = library.find("test-pack")
            self.assertIsNotNone(pack)
            self.assertEqual(pack.brand, "Imported")
            self.assertEqual(pack.license, "MIT")
            self.assertEqual(pack.gain, 0.8)
            self.assertEqual(pack.pitch_variation, 0.0)
            self.assertGreater(pack.sample_count, 0)

            bank = SoundBank.load(pack.folder, 44100, pack)
            self.assertIn("KeyA", bank.down)
            self.assertIn("Space", bank.down)
            self.assertIn("regular", bank.down)
            self.assertIn("delete", bank.down)
            self.assertIsNotNone(bank.choose("regular", "KeyA"))
            self.assertIsNotNone(bank.choose("space", "Space"))
            self.assertIsNotNone(bank.choose("delete"))

            with self.assertRaises(PackImportError):
                import_pack_zip(zip_path, dest)

    def test_import_multi_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            _write_wav(source / "a.wav", seconds=0.5)
            _write_wav(source / "b.wav", seconds=0.5)
            config = {
                "config_version": "2",
                "id": "multi-pack",
                "name": "Multi Pack",
                "author": "Tester",
                "definition_method": "multi",
                "definitions": {
                    "KeyA": {"audio_file": "a.wav", "timing": [[0, 100]]},
                    "KeyB": {"audio_file": "b.wav", "timing": [[0, 100]]},
                    "Space": {"audio_file": "b.wav", "timing": [[100, 200]]},
                },
            }
            zip_path = tmp / "multi.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(config),
                    "a.wav": (source / "a.wav").read_bytes(),
                    "b.wav": (source / "b.wav").read_bytes(),
                },
            )
            dest = tmp / "packs"
            result = import_pack_zip(zip_path, dest, license_override="CC0")
            library = PackLibrary(tmp, dest)
            library.scan()
            pack = library.find("multi-pack")
            self.assertIsNotNone(pack)
            bank = SoundBank.load(pack.folder, 44100, pack)
            self.assertIn("KeyA", bank.down)
            self.assertIn("KeyB", bank.down)
            self.assertIn("space", bank.down)
            self.assertEqual(result.license, "CC0")

    def test_import_keyup_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            _write_wav(source / "sound.wav")
            config = _v2_config(
                {
                    "KeyA": {"timing": [[0, 100], [100, 200]]},
                    "Space": {"timing": [[200, 300], [300, 400]]},
                }
            )
            zip_path = tmp / "keyup.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(config),
                    "sound.wav": (source / "sound.wav").read_bytes(),
                },
            )
            dest = tmp / "packs"
            result = import_pack_zip(zip_path, dest, license_override="MIT")
            self.assertTrue((result.folder / "audio" / "KeyA.wav").is_file())
            self.assertTrue((result.folder / "audio" / "KeyA-up.wav").is_file())
            self.assertTrue((result.folder / "audio" / "Space-up.wav").is_file())
            pack_data = json.loads((result.folder / "pack.json").read_text("utf-8"))
            self.assertEqual(pack_data["sounds"]["KeyA"]["up"], ["audio/KeyA-up.wav"])
            library = PackLibrary(tmp, dest)
            library.scan()
            pack = library.find("test-pack")
            self.assertTrue(pack.supports_key_up)
            self.assertEqual(pack.sample_count, 4)

    def test_zip_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            zip_path = tmp / "evil.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(_v2_config({})),
                    "../evil.wav": b"not a wav",
                },
            )
            with self.assertRaises(PackImportError):
                inspect_pack_zip(zip_path)

    def test_drive_letter_audio_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("D:/outside.wav", "Z:\\outside.wav", "/etc/passwd", "../x.wav"):
                with self.assertRaises(PackImportError, msg=name):
                    _safe_source_path(root, name)
            self.assertEqual(
                _safe_source_path(root, "sound.wav"), (root / "sound.wav").resolve()
            )

    def test_non_finite_timing_is_rejected(self):
        for bad in (float("nan"), float("inf")):
            with self.subTest(value=bad), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                source = tmp / "source"
                _write_wav(source / "sound.wav")
                config = _v2_config({"KeyA": {"timing": [[bad, 100]]}})
                zip_path = tmp / "bad-timing.zip"
                _make_zip(
                    zip_path,
                    {
                        "config.json": _json_bytes(config),
                        "sound.wav": (source / "sound.wav").read_bytes(),
                    },
                )
                with self.assertRaises(PackImportError):
                    import_pack_zip(zip_path, tmp / "packs")

    def test_executable_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            zip_path = tmp / "evil.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(_v2_config({})),
                    "evil.exe": b"MZ",
                },
            )
            with self.assertRaises(PackImportError):
                inspect_pack_zip(zip_path)

    def test_v1_pack_is_converted_best_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            _write_wav(source / "a.wav", seconds=0.2)
            _write_wav(source / "space.wav", seconds=0.2)
            config = {
                "config_version": 1,
                "name": "Old Pack",
                "author": "Tester",
                "license": "MIT",
                "defines": {
                    "KeyA": "a.wav",
                    "space": "space.wav",
                    "1": "a.wav",
                },
            }
            zip_path = tmp / "old.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(config),
                    "a.wav": (source / "a.wav").read_bytes(),
                    "space.wav": (source / "space.wav").read_bytes(),
                },
            )
            preview = inspect_pack_zip(zip_path)
            self.assertEqual(preview.kind, "mechvibes-v1")
            self.assertTrue(any("best-effort" in warning for warning in preview.warnings))
            dest = tmp / "packs"
            result = import_pack_zip(zip_path, dest)
            self.assertTrue(result.folder.is_dir())
            library = PackLibrary(tmp, dest)
            library.scan()
            imported = library.find(result.pack_id)
            self.assertIsNotNone(imported)
            bank = SoundBank.load(imported.folder, 44100, imported)
            self.assertIn("KeyA", bank.down)
            self.assertIn("Space", bank.down)
            self.assertIn("Digit1", bank.down)

    def test_native_zip_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            _write_wav(source / "KeyA.wav", seconds=0.2)
            _write_wav(source / "Space.wav", seconds=0.2)
            pack = {
                "schema": 1,
                "id": "native-pack",
                "name": "Native Pack",
                "author": "Tester",
                "license": "MIT",
                "normalize": "pack",
            }
            zip_path = tmp / "native.zip"
            _make_zip(
                zip_path,
                {
                    "pack.json": _json_bytes(pack),
                    "KeyA.wav": (source / "KeyA.wav").read_bytes(),
                    "Space.wav": (source / "Space.wav").read_bytes(),
                },
            )
            dest = tmp / "packs"
            result = import_pack_zip(zip_path, dest)
            library = PackLibrary(tmp, dest)
            library.scan()
            imported = library.find("native-pack")
            self.assertIsNotNone(imported)
            bank = SoundBank.load(imported.folder, 44100, imported)
            self.assertIn("KeyA", bank.down)
            self.assertIn("Space", bank.down)
            self.assertEqual(result.pack_id, "native-pack")

    def test_unknown_license_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            _write_wav(tmp / "source" / "sound.wav")
            config = _v2_config({"KeyA": {"timing": [[0, 100]]}})
            zip_path = tmp / "unknown.zip"
            _make_zip(
                zip_path,
                {
                    "config.json": _json_bytes(config),
                    "sound.wav": (tmp / "source" / "sound.wav").read_bytes(),
                },
            )
            preview = inspect_pack_zip(zip_path)
            self.assertEqual(preview.license, "Unknown")
            self.assertTrue(any("unknown" in warning.lower() for warning in preview.warnings))


if __name__ == "__main__":
    unittest.main(verbosity=2)
