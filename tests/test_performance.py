"""Regression tests for the November 2026 performance audit (PA-F1..PA-F4)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys import control, tracing
from mechkeys.audio import AudioEngine, AudioError
from mechkeys.packs import pack_fingerprint


class ControlPollEfficiencyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        patcher = mock.patch(
            "mechkeys.control.local_appdata_dir", return_value=self.root
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_repeated_polls_resolve_paths_once(self):
        server = control.ControlServer(lambda action, payload: {})
        calls = []
        real = control.control_dir

        def counting(*args, **kwargs):
            calls.append(1)
            return real(*args, **kwargs)

        with mock.patch("mechkeys.control.control_dir", side_effect=counting):
            for _ in range(5):
                server.poll_once()
        # One inbox + one outbox resolution, not one per poll.
        self.assertEqual(len(calls), 2)

    def test_cleanup_is_throttled(self):
        server = control.ControlServer(lambda action, payload: {})
        with mock.patch("mechkeys.control._cleanup") as cleanup:
            for _ in range(4):
                server.poll_once()
        # inbox + outbox on the first poll only.
        self.assertEqual(cleanup.call_count, 2)

    def test_poll_processes_a_waiting_command(self):
        server = control.ControlServer(lambda action, payload: {"data": 1})
        inbox = control._inbox()
        (inbox / "0001.json").write_text(
            '{"id": "abc", "action": "ping", "payload": {}, "created": 9999999999}',
            encoding="utf-8",
        )
        self.assertEqual(server.poll_once(), 1)
        self.assertEqual(server.poll_once(), 0)
        result = control._outbox() / "abc.json"
        self.assertTrue(result.is_file())

    def test_missing_inbox_is_recreated(self):
        server = control.ControlServer(lambda action, payload: {})
        server.poll_once()
        inbox = control._inbox()
        for path in inbox.glob("*.json"):
            path.unlink()
        inbox.rmdir()
        self.assertEqual(server.poll_once(), 0)
        self.assertEqual(server.poll_once(), 0)
        self.assertTrue(inbox.is_dir())

    def test_folder_creation_failure_does_not_break_polling(self):
        server = control.ControlServer(lambda action, payload: {})
        with mock.patch(
            "mechkeys.control._inbox", side_effect=OSError("denied")
        ):
            inbox, outbox = server._paths()  # must not raise
        self.assertFalse(inbox.exists())
        self.assertEqual(server.poll_once(), 0)
        # The next poll retries creation and succeeds.
        self.assertEqual(server.poll_once(), 0)
        self.assertTrue(inbox.is_dir())


class PackFingerprintTests(unittest.TestCase):
    def test_nested_files_are_hashed_and_changes_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "audio").mkdir()
            sample = root / "audio" / "KeyA.wav"
            sample.write_bytes(b"first")
            (root / "pack.json").write_text("{}", encoding="utf-8")

            first = pack_fingerprint(root)
            self.assertEqual(first, pack_fingerprint(root))

            sample.write_bytes(b"a different size")
            self.assertNotEqual(first, pack_fingerprint(root))

    def test_missing_folder_returns_empty_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "gone"
            # Must not raise; the cache key still has to be computable.
            self.assertEqual(pack_fingerprint(missing), pack_fingerprint(missing))


class OpenStreamPackFailureTests(unittest.TestCase):
    def test_pack_failure_is_reported_once_and_not_retried_per_device(self):
        engine = AudioEngine(ROOT / "sounds")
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
        stream = mock.Mock()
        stream.latency = 0.01
        with mock.patch.object(
            engine, "_candidate_devices", return_value=[candidate]
        ), mock.patch(
            "mechkeys.audio.sd.OutputStream", return_value=stream
        ) as output_stream, mock.patch(
            "mechkeys.audio.SoundBank.load",
            side_effect=AudioError("pack is silent"),
        ):
            with self.assertRaises(AudioError) as raised:
                engine._open_stream()

        self.assertIn("sound pack", str(raised.exception))
        # One device attempt, not one per latency variant (and not one per
        # candidate/rate/mode combination).
        self.assertEqual(output_stream.call_count, 1)
        stream.stop.assert_called_once()
        stream.close.assert_called_once()
        self.assertIsNone(engine._stream)


class TracingQueueTests(unittest.TestCase):
    def tearDown(self):
        tracing.shutdown()

    def test_queue_is_bounded(self):
        tracing.shutdown()
        tracing.set_enabled(True)
        self.assertEqual(tracing._queue.maxsize, tracing.TRACE_QUEUE_MAX)
        tracing.set_enabled(False)

    def test_full_queue_drops_instead_of_growing(self):
        import queue

        tracing.shutdown()
        tracing._enabled = True
        tracing._queue = queue.Queue(maxsize=1)
        tracing._dropped = 0
        tracing._queue.put_nowait(("router", "e1", 0.0, 0.0))
        tracing.record("router", "e2")
        tracing.record("router", "e3")
        self.assertEqual(tracing.dropped(), 2)
        tracing._enabled = False
        tracing._queue = None


if __name__ == "__main__":
    unittest.main()
