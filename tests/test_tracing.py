"""Tests for the opt-in latency trace writer."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys import tracing


class TracingTests(unittest.TestCase):
    def tearDown(self):
        tracing.shutdown()

    def test_disabled_record_is_a_no_op(self):
        tracing.shutdown()
        tracing.record("router", tracing.new_event_id())
        self.assertFalse(tracing.enabled())

    def test_reenable_uses_a_fresh_queue_and_file(self):
        tracing.shutdown()
        tracing.set_enabled(True)
        first = tracing._queue
        first_path = tracing.trace_path()
        tracing.set_enabled(False)
        tracing.set_enabled(True)
        self.assertIsNot(tracing._queue, first)
        self.assertNotEqual(tracing.trace_path(), first_path)

    def test_enabled_writer_records_hops(self):
        tracing.shutdown()
        tracing.set_enabled(True)
        path = tracing.trace_path()
        self.assertIsNotNone(path)
        token = tracing.new_event_id()
        tracing.record("router", token)
        tracing.time("queued", token, lambda: None)
        deadline = time.time() + 2.0
        text = ""
        while time.time() < deadline:
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                time.sleep(0.01)
                continue
            if "queued" in text:
                break
            time.sleep(0.01)
        tracing.set_enabled(False)
        self.assertIn("router", text)
        self.assertIn("queued", text)
        self.assertIn(token, text)
        # The trace must not persist physical key names or typed characters.
        self.assertNotIn("KeyA", text)
        self.assertNotIn("key", text.casefold())

    def test_non_opaque_token_is_not_written(self):
        tracing.shutdown()
        tracing.set_enabled(True)
        path = tracing.trace_path()
        self.assertIsNotNone(path)
        tracing.record("router", "KeyA")
        tracing.time("queued", "KeyA", lambda: None)
        deadline = time.time() + 2.0
        text = ""
        while time.time() < deadline:
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                time.sleep(0.01)
                continue
            if "queued" in text:
                break
            time.sleep(0.01)
        tracing.set_enabled(False)
        self.assertNotIn("KeyA", text)
        self.assertIn("\t-\t", text)


if __name__ == "__main__":
    unittest.main()
