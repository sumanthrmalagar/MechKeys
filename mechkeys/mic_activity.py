"""Detect whether another app is recording from a microphone.

The result only drives a runtime mute; it never writes the user's saved
``enabled`` setting. If a platform detector cannot answer, it reports "not in
use" so MechKeys keeps playing rather than silently disabling itself.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import ctypes
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 1.0


def wanted_mic_mute(setting_on: bool, in_use: bool) -> bool:
    """The switch only mutes while the detector is also on."""
    return bool(setting_on and in_use)


def alsa_status_is_running(status: str) -> bool:
    return any(line.strip() == "state: RUNNING" for line in status.splitlines())


def alsa_capture_running(root: Path = Path("/proc/asound")) -> bool:
    try:
        cards = [path for path in root.iterdir() if path.name.startswith("card")]
    except OSError:
        return False
    for card in cards:
        try:
            pcms = [
                path
                for path in card.iterdir()
                if path.name.startswith("pcm") and path.name.endswith("c")
            ]
        except OSError:
            continue
        for pcm in pcms:
            try:
                substreams = list(pcm.iterdir())
            except OSError:
                continue
            for sub in substreams:
                try:
                    if alsa_status_is_running(
                        (sub / "status").read_text(
                            encoding="utf-8", errors="replace"
                        )
                    ):
                        return True
                except OSError:
                    continue
    return False


def pulse_source_outputs(text: str) -> list[dict[str, str]]:
    """Parse the useful fields from ``pactl list source-outputs``."""
    outputs: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if current:
                outputs.append(current)
                current = {}
            continue
        if stripped.startswith("Source Output #"):
            if current:
                outputs.append(current)
            current = {}
            continue
        if ":" in stripped:
            key, value = stripped.split(":", 1)
        elif "=" in stripped:
            key, value = stripped.split("=", 1)
        else:
            continue
        key = key.strip().casefold()
        value = value.strip()
        if key in {"source", "corked", "state"}:
            current[key] = value
        elif key in {"application.name", "application"}:
            current["application"] = value.strip('"')
    if current:
        outputs.append(current)
    return outputs


def linux_microphone_in_use() -> bool:
    try:
        # Field names in pactl output are localized; pin the C locale so
        # "Source:", "Corked:" and application.name stay parseable.
        env = dict(os.environ, LC_ALL="C", LANG="C")
        result = subprocess.run(
            ["pactl", "list", "source-outputs"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
            env=env,
        )
        if result.returncode == 0:
            outputs = pulse_source_outputs(result.stdout)
            for output in outputs:
                if output.get("corked", "").casefold() not in {"no", "false", "0"}:
                    continue
                if output.get("application", "").casefold() in {
                    "pavucontrol",
                    "org.pulseaudio.pavucontrol",
                }:
                    continue
                source = output.get("source", "").casefold()
                if "monitor" in source:
                    continue
                if output:
                    return True
    except (OSError, subprocess.SubprocessError):
        pass
    return alsa_capture_running()


# ----------------------------------------------------------------- Windows COM
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    import uuid

    value = uuid.UUID(text)
    guid = _GUID()
    guid.Data1 = value.time_low
    guid.Data2 = value.time_mid
    guid.Data3 = value.time_hi_version
    for index, byte in enumerate(value.bytes[8:]):
        guid.Data4[index] = byte
    return guid


def _com_call(obj, slot: int, restype, argtypes):
    vtable = ctypes.cast(
        obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    prototype = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
        restype, ctypes.c_void_p, *argtypes
    )
    return prototype(vtable[slot])


def _release(obj) -> None:
    if not obj:
        return
    try:
        _com_call(obj, 2, ctypes.c_ulong, [])(obj)
    except Exception:
        pass


class WindowsMicDetector:
    """Small Core Audio COM wrapper; one instance per watcher thread."""

    def __init__(self):
        self._enumerator = None
        self._available = False
        self._com_initialized = False
        try:
            ole32 = ctypes.WinDLL("ole32", use_last_error=True)
            ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            ole32.CoInitializeEx.restype = ctypes.c_long
            ole32.CoCreateInstance.argtypes = [
                ctypes.POINTER(_GUID),
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            ole32.CoCreateInstance.restype = ctypes.c_long
            # S_OK and S_FALSE increment the COM init count and must be
            # balanced by CoUninitialize; RPC_E_CHANGED_MODE does not.
            init_hr = ole32.CoInitializeEx(None, 0)
            self._com_initialized = init_hr >= 0
            enumerator = ctypes.c_void_p()
            clsid = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
            iid = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
            hr = ole32.CoCreateInstance(
                ctypes.byref(clsid),
                None,
                23,  # CLSCTX_ALL
                ctypes.byref(iid),
                ctypes.byref(enumerator),
            )
            if hr >= 0 and enumerator.value:
                self._enumerator = enumerator
                self._available = True
            else:
                log.debug("Core Audio device enumerator unavailable: HRESULT %s", hr)
        except Exception:
            log.debug("Microphone detector unavailable", exc_info=True)

    def microphone_in_use(self) -> bool:
        if not self._available or self._enumerator is None:
            return False
        collection = ctypes.c_void_p()
        try:
            hr = _com_call(
                self._enumerator,
                3,
                ctypes.c_long,
                [ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)],
            )(self._enumerator, 1, 1, ctypes.byref(collection))  # eCapture, ACTIVE
            if hr < 0 or not collection.value:
                log.debug("Capture endpoints unavailable: HRESULT %s", hr)
                return False
            count = ctypes.c_uint()
            hr = _com_call(
                collection, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_uint)]
            )(collection, ctypes.byref(count))
            if hr < 0:
                log.debug("Capture endpoint count failed: HRESULT %s", hr)
                return False
            log.debug("Microphone detector: %d active capture endpoint(s)", count.value)
            for index in range(count.value):
                device = ctypes.c_void_p()
                hr = _com_call(
                    collection,
                    4,
                    ctypes.c_long,
                    [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                )(collection, index, ctypes.byref(device))
                if hr < 0 or not device.value:
                    continue
                try:
                    if self._device_recording(device):
                        return True
                finally:
                    _release(device)
            return False
        finally:
            _release(collection)

    def _device_recording(self, device) -> bool:
        iid = _guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
        manager = ctypes.c_void_p()
        hr = _com_call(
            device,
            3,
            ctypes.c_long,
            [
                ctypes.POINTER(_GUID),
                ctypes.c_ulong,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
        )(device, ctypes.byref(iid), 23, None, ctypes.byref(manager))
        if hr < 0 or not manager.value:
            log.debug("Capture device Activate failed: HRESULT %s", hr)
            return False
        sessions = ctypes.c_void_p()
        try:
            hr = _com_call(
                manager, 5, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)]
            )(manager, ctypes.byref(sessions))
            if hr < 0 or not sessions.value:
                log.debug("Session enumerator failed: HRESULT %s", hr)
                return False
            count = ctypes.c_uint()
            hr = _com_call(
                sessions, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_uint)]
            )(sessions, ctypes.byref(count))
            if hr < 0:
                log.debug("Session count failed: HRESULT %s", hr)
                return False
            log.debug("Capture device has %d audio session(s)", count.value)
            for index in range(count.value):
                control = ctypes.c_void_p()
                hr = _com_call(
                    sessions,
                    4,
                    ctypes.c_long,
                    [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                )(sessions, index, ctypes.byref(control))
                if hr < 0 or not control.value:
                    continue
                try:
                    state = ctypes.c_int()
                    hr = _com_call(
                        control, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)]
                    )(control, ctypes.byref(state))
                    if hr >= 0:
                        log.debug("Audio session state: %s", state.value)
                    if hr >= 0 and state.value == 1:  # AudioSessionStateActive
                        return True
                finally:
                    _release(control)
            return False
        finally:
            _release(sessions)
            _release(manager)

    def close(self) -> None:
        _release(self._enumerator)
        self._enumerator = None
        self._available = False
        if getattr(self, "_com_initialized", False):
            self._com_initialized = False
            try:
                ole32 = ctypes.WinDLL("ole32", use_last_error=True)
                ole32.CoUninitialize()
            except Exception:
                pass


def create_detector():
    if sys.platform.startswith("win"):
        return WindowsMicDetector()
    return _OtherMicDetector()


class _OtherMicDetector:
    def microphone_in_use(self) -> bool:
        if sys.platform.startswith("linux"):
            return linux_microphone_in_use()
        return False

    def close(self) -> None:
        return None


class MicWatcher:
    """Poll the detector and report only mute-state transitions."""

    def __init__(
        self,
        setting_on: Callable[[], bool],
        callback: Callable[[bool], None],
        *,
        interval: float = POLL_INTERVAL_SECONDS,
        detector=None,
    ):
        self._setting_on = setting_on
        self._callback = callback
        self._interval = max(0.2, float(interval))
        self._detector = detector
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._muted = False

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, initial_muted: bool = False) -> None:
        if self.running:
            return
        self._stop.clear()
        self._muted = bool(initial_muted)
        self._thread = threading.Thread(
            target=self._run, name="MechKeysMicWatcher", daemon=True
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
        detector = self._detector or create_detector()
        try:
            while not self._stop.wait(self._interval):
                try:
                    in_use = detector.microphone_in_use()
                except Exception:
                    log.debug("Microphone detector failed", exc_info=True)
                    in_use = False
                wanted = wanted_mic_mute(self._setting_on(), in_use)
                if wanted != self._muted:
                    self._muted = wanted
                    try:
                        self._callback(wanted)
                    except Exception:
                        log.exception("Microphone mute callback failed")
        finally:
            try:
                detector.close()
            except Exception:
                pass
