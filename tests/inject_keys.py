"""Helper for the tray-app test: type into a forced-focus Tk window.

No global hook runs in this process; the running MechKeys app should hear the
keys. Verifies focus before injecting and restores the previous window.
"""

from __future__ import annotations

import ctypes
import sys
import time
import tkinter as tk
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pynput.keyboard import Controller, Key

from mechkeys.config import load_config
from mechkeys.hook import parse_hotkey

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
WINDOW_TITLE = "MechKeys Tray Test"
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
    user32.ShowWindow(hwnd, 9)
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
    previous = foreground_window()
    root = tk.Tk()
    root.title(WINDOW_TITLE)
    root.geometry("520x180+140+140")
    root.attributes("-topmost", True)
    text = tk.Text(root, font=("Consolas", 16))
    text.pack(fill="both", expand=True)
    root.update_idletasks()
    root.lift()
    root.update()
    text.focus_force()
    root.update()
    hwnd = int(user32.GetAncestor(root.winfo_id(), GA_ROOT))

    force_foreground(hwnd)
    time.sleep(0.4)
    title = window_title(foreground_window())
    if WINDOW_TITLE.lower() not in title.lower():
        print(f"ABORT: foreground is {title!r}")
        root.destroy()
        return 3
    # Set focus inside the window after it owns the system foreground.
    root.update()
    text.focus_force()
    root.update()

    try:
        keyboard = Controller()
        for char in "abc":
            keyboard.press(char)
            keyboard.release(char)
            time.sleep(0.08)
        time.sleep(0.4)

        configured = load_config()
        parsed = parse_hotkey(configured.hotkey)
        if parsed is None:
            modifiers, hotkey_name = frozenset({"ctrl", "alt"}), "f9"
        else:
            modifiers, hotkey_name = parsed
        modifier_keys = {
            "ctrl": Key.ctrl_l,
            "alt": Key.alt_l,
            "shift": Key.shift_l,
            "win": Key.cmd_l,
        }
        hotkey_key = hotkey_name if len(hotkey_name) == 1 else getattr(Key, hotkey_name)
        print(f"Sending hotkey: {configured.hotkey!r}")
        with ExitStack() as stack:
            for modifier in sorted(modifiers):
                stack.enter_context(keyboard.pressed(modifier_keys[modifier]))
            keyboard.press(hotkey_key)
            keyboard.release(hotkey_key)
            time.sleep(0.4)
            keyboard.press(hotkey_key)
            keyboard.release(hotkey_key)
        time.sleep(0.5)
        print(f"Typed: {text.get('1.0', 'end-1c')!r}")
    finally:
        root.destroy()
        if previous:
            try:
                force_foreground(previous)
            except Exception:
                pass
    print("Injection finished.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
