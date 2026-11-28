"""Pack preview must use the already-open audio stream.

Opening a second WASAPI stream from the preview worker failed on Windows and
fell back to MME (~93 ms), so previews now swap the active bank and restore it.
"""

import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from mechkeys.app import MechKeysApp


def _pack(pack_id: str, folder: str) -> SimpleNamespace:
    return SimpleNamespace(id=pack_id, folder=Path(folder), name=pack_id.title())


class _FakeAudio:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def set_pack(self, info) -> None:
        self.calls.append(info.id)

    def play(self, *args, **kwargs) -> None:
        pass

    def play_up(self, *args, **kwargs) -> None:
        pass


class PreviewBackendTests(unittest.TestCase):
    def _make_app(self, active, play=None) -> MechKeysApp:
        app = object.__new__(MechKeysApp)
        app.active_pack = active
        app.audio = _FakeAudio()
        app._preview_lock = threading.Lock()
        app._preview_playing = threading.Event()
        app._apply_lock = threading.RLock()
        app.config = SimpleNamespace(key_up=False)
        app._sounds_active = lambda: True
        app.messages: list[tuple[str, str]] = []
        app.played: list[bool] = []

        def notify(kind: str, message: str) -> None:
            app.messages.append((kind, message))

        def default_play(player, key_up: bool) -> None:
            app.played.append(app._preview_playing.is_set())

        app._notify = notify
        app._play_preview = play or default_play
        return app

    def _wait(self, app: MechKeysApp, *, expect_play: bool = True) -> None:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            ran = bool(app.played) if expect_play else bool(app.messages)
            if ran and not app._preview_lock.locked():
                return
            time.sleep(0.01)
        self.fail("preview thread did not finish")

    def test_preview_swaps_the_bank_and_restores_the_active_pack(self):
        active = _pack("active", "/active")
        preview = _pack("preview", "/preview")
        app = self._make_app(active)

        self.assertTrue(app.preview_pack(preview))
        self._wait(app)

        self.assertEqual(app.audio.calls, ["preview", "active"])
        self.assertEqual(app.played, [True])
        self.assertFalse(app._preview_playing.is_set())

    def test_preview_of_the_active_pack_does_not_reload_it(self):
        active = _pack("active", "/active")
        app = self._make_app(active)

        self.assertTrue(app.preview_pack(active))
        self._wait(app)

        self.assertEqual(app.audio.calls, [])
        self.assertEqual(app.played, [True])

    def test_preview_restores_the_pack_after_a_playback_error(self):
        active = _pack("active", "/active")
        preview = _pack("preview", "/preview")
        app = self._make_app(active)

        def boom(player, key_up: bool) -> None:
            app.played.append(True)
            raise RuntimeError("boom")

        app._play_preview = boom
        self.assertTrue(app.preview_pack(preview))
        self._wait(app)

        self.assertEqual(app.audio.calls, ["preview", "active"])
        self.assertTrue(any("Could not preview" in msg for _, msg in app.messages))
        self.assertFalse(app._preview_playing.is_set())

    def test_preview_without_an_active_pack_is_refused_safely(self):
        preview = _pack("preview", "/preview")
        app = self._make_app(None)

        self.assertTrue(app.preview_pack(preview))
        self._wait(app, expect_play=False)

        self.assertEqual(app.audio.calls, [])
        self.assertTrue(
            any("no active pack" in msg for _, msg in app.messages)
        )
        self.assertFalse(app._preview_playing.is_set())

    def test_second_preview_is_rejected_while_one_is_running(self):
        active = _pack("active", "/active")
        preview = _pack("preview", "/preview")
        app = self._make_app(active)
        self.assertTrue(app._preview_lock.acquire(blocking=False))
        try:
            self.assertFalse(app.preview_pack(preview))
        finally:
            app._preview_lock.release()
        self.assertTrue(
            any("already running" in msg for _, msg in app.messages)
        )


if __name__ == "__main__":
    unittest.main()
