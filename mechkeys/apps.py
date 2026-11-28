"""Process-name matching for the optional per-app auto-mute feature.

MechKeys only reads the executable name of the foreground window's process.
It never reads window titles, document names or typed text.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

log = logging.getLogger(__name__)

# Suffixes that are not part of the executable identity users type.
_PROCESS_SUFFIXES = (".exe", ".com", ".bat", ".cmd", ".appimage")


def normalize_process_name(value: str) -> str:
    """Lowercase a path/executable name and drop the extension."""
    if not isinstance(value, str):
        return ""
    text = value.strip().strip("\"'")
    if not text:
        return ""
    # Accept both Windows and POSIX separators, with or without a full path.
    text = text.replace("\\", "/").rsplit("/", 1)[-1].strip().casefold()
    for suffix in _PROCESS_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text.strip()


def process_matches(active: str | None, entries: Iterable[str]) -> bool:
    """Whether the active executable matches any configured process name.

    Matching is an exact, case-insensitive comparison of the base executable
    name. ``chrome.exe``, ``C:\\...\\chrome.exe`` and ``chrome`` all match.
    """
    name = normalize_process_name(active or "")
    if not name:
        return False
    return any(normalize_process_name(entry) == name for entry in entries)


def _windows_active_process_name() -> str:
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        process_query_limited_information = 0x1000
        handle = kernel32.OpenProcess(
            process_query_limited_information, False, pid.value
        )
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if not kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)
            ):
                return ""
            return normalize_process_name(buffer.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        log.debug("Could not read the foreground process name", exc_info=True)
        return ""


def _linux_active_process_name() -> str:
    """Best-effort foreground process name on Linux.

    ``xdotool`` is used when available (X11 sessions and XWayland). Wayland
    compositors generally do not expose another client's PID to unprivileged
    processes, so the feature degrades to "not muted" there.
    """
    try:
        result = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowpid"],
            capture_output=True,
            text=True,
            timeout=0.8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    try:
        pid = int(result.stdout.strip())
    except ValueError:
        return ""
    try:
        return normalize_process_name(
            (Path("/proc") / str(pid) / "comm").read_text(
                encoding="utf-8", errors="replace"
            )
        )
    except OSError:
        return ""


def active_process_name() -> str:
    """Return the foreground executable name, or an empty string."""
    if sys.platform.startswith("win"):
        return _windows_active_process_name()
    if sys.platform.startswith("linux"):
        return _linux_active_process_name()
    return ""


class ProcessWatcher:
    """Poll the foreground process and report when it enters/leaves the list.

    The callback receives ``(muted, process_name)`` only when the effective
    state changes. All reads stay in this daemon thread.
    """

    def __init__(
        self,
        entries: Iterable[str],
        callback: Callable[[bool, str], None],
        *,
        interval: float = 1.0,
        probe: Callable[[], str] | None = None,
    ):
        self._entries = [str(item).strip() for item in entries if str(item).strip()]
        self._callback = callback
        self._interval = max(0.2, float(interval))
        self._probe = probe or active_process_name
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._muted = False
        self._process = ""

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def process(self) -> str:
        return self._process

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def update_entries(self, entries: Iterable[str]) -> None:
        with self._lock:
            self._entries = [str(item).strip() for item in entries if str(item).strip()]

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="MechKeysProcessWatcher", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.poll_once()
            except Exception:
                log.exception("Per-app mute watcher failed")

    def poll_once(self) -> None:
        name = normalize_process_name(self._probe())
        with self._lock:
            entries = list(self._entries)
        muted = process_matches(name, entries)
        if muted == self._muted and name == self._process:
            return
        self._muted = muted
        self._process = name
        try:
            self._callback(muted, name)
        except Exception:
            log.exception("Per-app mute callback failed")
