"""Manual end-to-end test: global hook -> sound engine, typed into a test window.

Creates its own Tk window, forces it to the foreground, and only injects keys
after verifying that window has focus. The previously focused window is
restored afterwards. No other application receives the test keys.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pynput.keyboard import Controller, Key

from mechkeys.audio import AudioEngine
from mechkeys.config import load_config
from mechkeys.hook import HookSettings, KeyRouter, parse_hotkey
from mechkeys.packs import PackLibrary
from mechkeys.utils import setup_logging

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
WINDOW_TITLE = "MechKeys Live Hook Test"
GA_ROOT = 2


def foreground_window() -> int:
    return int(user32.GetForegroundWindow())


def window_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def force_foreground(hwnd: int) -> None:
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    current = int(user32.GetForegroundWindow())
    current_thread = user32.GetWindowThreadProcessId(current, None)
    this_thread = kernel32.GetCurrentThreadId()
    attached = False
    if current_thread and current_thread != this_thread:
        attached = bool(user32.AttachThreadInput(this_thread, current_thread, True))
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.SetFocus(hwnd)
    if attached:
        user32.AttachThreadInput(this_thread, current_thread, False)


def main() -> int:
    setup_logging(True)
    config = load_config()
    library = PackLibrary(ROOT)
    library.scan()
    pack = library.resolve(config)
    if pack is None:
        print("No usable sound pack found")
        return 3
    engine = AudioEngine(
        pack.folder,
        volume=0.15,
        random_pitch=config.random_pitch,
        output_device=config.output_device,
        pack_info=pack,
    )

    counts = {"sounds": 0, "toggles": 0, "text": ""}

    def on_sound(kind: str, key: str | None = None) -> None:
        counts["sounds"] += 1
        engine.play(kind, key)

    def on_toggle() -> None:
        counts["toggles"] += 1

    router = KeyRouter(
        on_sound=on_sound,
        on_toggle=on_toggle,
        settings=HookSettings(
            hotkey=parse_hotkey("ctrl+alt+m"), min_interval_ms=0
        ),
    )

    previous_hwnd = foreground_window()
    root = tk.Tk()
    root.title(WINDOW_TITLE)
    root.geometry("560x200+120+120")
    root.attributes("-topmost", True)
    text = tk.Text(root, font=("Consolas", 16))
    text.pack(fill="both", expand=True)
    root.update_idletasks()
    root.lift()
    root.update()
    text.focus_force()
    root.update()

    hwnd = int(user32.GetAncestor(root.winfo_id(), GA_ROOT))

    engine.start()
    router.start()
    router_was_running = router.is_running
    logging.info("Router running before test: %s", router_was_running)

    done = threading.Event()
    injection: dict[str, str] = {}

    def inject() -> None:
        try:
            # Wait for focus to settle, checking right before typing.
            for _ in range(20):
                title = window_title(foreground_window())
                if WINDOW_TITLE.lower() in title.lower():
                    break
                time.sleep(0.1)
            title = window_title(foreground_window())
            if WINDOW_TITLE.lower() not in title.lower():
                injection["error"] = f"foreground is {title!r}; no keys sent"
                return

            keyboard = Controller()
            keyboard.type("abc def")
            time.sleep(0.4)
            keyboard.type("xy")
            time.sleep(0.4)

            # Ctrl+C used to be silent because the character is "\x03".
            with keyboard.pressed(Key.ctrl_l):
                keyboard.press("c")
                keyboard.release("c")
            time.sleep(0.3)

            # Modifiers and non-typing keys should click too. Move the cursor
            # back with Right so the hotkey's AltGr character stays at the end.
            for key in (Key.shift_l, Key.left, Key.right, Key.f8):
                keyboard.press(key)
                keyboard.release(key)
                time.sleep(0.2)

            with keyboard.pressed(Key.ctrl_l), keyboard.pressed(Key.alt_l):
                keyboard.press("m")
                keyboard.release("m")
                keyboard.press("m")
                keyboard.release("m")
            time.sleep(0.3)
        except Exception as exc:
            injection["error"] = repr(exc)
            logging.exception("Injection failed")
        finally:
            done.set()

    root.after(300, lambda: force_foreground(hwnd))
    root.after(800, lambda: threading.Thread(target=inject, daemon=True).start())

    def poll() -> None:
        if done.is_set():
            counts["text"] = text.get("1.0", "end-1c")
            root.destroy()
        else:
            root.after(100, poll)

    root.after(100, poll)
    try:
        root.mainloop()
    finally:
        router.stop()
        engine.stop()
        if previous_hwnd and previous_hwnd != hwnd:
            try:
                force_foreground(previous_hwnd)
            except Exception:
                pass

    if injection.get("error"):
        print(injection["error"])
        return 3

    print(f"Router was running: {router_was_running}")
    print(f"Typed text: {counts['text']!r}")
    # 7 typed + 2 typed + Ctrl/Ctrl+C (2) + Shift/Left/Right/F8 (4) + hotkey (2)
    print(f"Key sounds: {counts['sounds']} (expected 17)")
    print(f"Hotkey toggles: {counts['toggles']} (expected 2)")
    ok = (
        counts["sounds"] == 17
        and counts["toggles"] == 2
        and "abc defxy" in counts["text"]
    )
    print("LIVE TEST:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
