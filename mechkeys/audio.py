"""Low-latency, polyphonic WAV playback built on PortAudio."""

from __future__ import annotations

import logging
import os
import random
import threading
import time
import wave
from collections import OrderedDict, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

from .packs import PackInfo, _infer_sounds, pack_fingerprint

log = logging.getLogger(__name__)

TARGET_PEAK = 0.9
TARGET_RMS = 0.08
TARGET_CHANNELS = 2
BLOCK_SIZE = 512
MAX_VOICES = 48
MAX_PENDING = 128
MAX_SAMPLE_SECONDS = 2.0
# Keyboard samples are mono/stereo in practice. Reject absurd channel counts
# and sample rates before decoding so a tiny malformed WAV cannot force a
# multi-gigabyte allocation.
MAX_SOURCE_CHANNELS = 8
MAX_SOURCE_RATE = 384_000
SAMPLE_FADE_IN_SECONDS = 0.002
SAMPLE_FADE_OUT_SECONDS = 0.005
VOICE_EVICT_FADE_SECONDS = 0.010
MAX_CACHE_PACKS = 3
MAX_CACHE_BYTES = 256 * 1024 * 1024
# Output device selectors store the PortAudio device name plus its host API.
# An index can point at a different device after a hotplug/reboot; the name and
# host API stay meaningful. The separator is deliberately unlikely in names.
DEVICE_SELECTOR_SEPARATOR = " :: "
# Decoding is independent per file, so larger packs are loaded on a small
# bounded pool. Small packs stay on the calling thread to avoid the overhead.
PARALLEL_LOAD_THRESHOLD = 12
# Bound transient decode memory, not just the retained cache. A worst-case
# source (2 s at 384 kHz, 8 channels, float32) is ~24 MB before decode/resample
# copies, so budget 48 MB per worker and keep the whole pool under 160 MB.
MAX_PARALLEL_DECODE_BYTES = 160 * 1024 * 1024
DECODE_WORKER_BYTES = 48 * 1024 * 1024
# Category samples are played by name when present and are never mixed into
# the random regular-key rotation. Keep this list in sync with hook.py.
SPECIAL_NAMES = {
    "space",
    "enter",
    "backspace",
    "tab",
    "delete",
    "numpad",
    "shift",
    "ctrl",
    "alt",
    "win",
    "esc",
    "arrow",
    "nav",
    "function",
    "lock",
    "print_screen",
    "pause",
    "menu",
    "media",
    "mouse_left",
    "mouse_right",
    "mouse_middle",
    "mouse_side",
    "mouse_wheel_up",
    "mouse_wheel_down",
}
PREFERRED_VARIATIONS = ("a", "b", "c", "d", "e", "f")


class AudioError(RuntimeError):
    """Raised when the audio device or sound bank cannot be initialized."""


def device_selector(name: str, host_api: str = "") -> str:
    """Build a stable PortAudio device selector (name plus host API)."""
    name = str(name or "").strip()
    host_api = str(host_api or "").strip()
    if not name:
        return ""
    if not host_api:
        return name
    return f"{name}{DEVICE_SELECTOR_SEPARATOR}{host_api}"


def split_device_selector(hint: str) -> tuple[str, str]:
    """Split a stored selector into ``(name, host_api)``.

    Legacy values are a bare name or a numeric PortAudio index; both come back
    as the name with an empty host API.
    """
    text = str(hint or "").strip()
    if DEVICE_SELECTOR_SEPARATOR in text:
        name, host_api = text.split(DEVICE_SELECTOR_SEPARATOR, 1)
        return name.strip(), host_api.strip()
    return text, ""


def display_device_hint(hint: str) -> str:
    """Human-readable form of a selector, for status/doctor output."""
    name, host_api = split_device_selector(hint)
    if name and host_api:
        return f"{name} [{host_api}]"
    return name or "(automatic)"


def match_output_devices(
    devices,
    name: str,
    host_api: str,
    host_name,
) -> list[int]:
    """Rank PortAudio output-device indices for a stored selector.

    Exact name+host matches come first, then name/host substring matches, then
    a name-only fallback when a host API was renamed. Within each group WASAPI
    devices are preferred. ``host_name`` receives a device dict and returns its
    host API name so this stays testable without PortAudio.
    """
    needle = str(name or "").strip().casefold()
    host_needle = str(host_api or "").strip().casefold()
    if not needle:
        return []
    exact: list[int] = []
    partial: list[int] = []

    def collect(name_only: bool) -> None:
        for index, device in enumerate(devices):
            try:
                if int(device.get("max_output_channels", 0)) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            device_name = str(device.get("name", "")).casefold()
            if not name_only and host_needle:
                device_host = str(host_name(dict(device))).casefold()
                if device_name == needle and device_host == host_needle:
                    exact.append(index)
                elif needle in device_name and host_needle in device_host:
                    partial.append(index)
            else:
                if device_name == needle:
                    exact.append(index)
                elif needle in device_name:
                    partial.append(index)

    collect(False)
    if not exact and not partial and host_needle:
        # The device kept its name but the host API name changed (or a legacy
        # value was saved on another machine). A name-only match is still far
        # better than silently falling back to the system default.
        collect(True)
    partial.sort(
        key=lambda index: (
            "WASAPI"
            not in str(host_name(dict(devices[index]))).upper(),
            index,
        )
    )
    return exact + partial


def _close_output_stream(stream) -> None:
    """Best-effort stop/close for a partially opened PortAudio stream."""
    if stream is None:
        return
    try:
        stream.stop()
    except Exception:
        pass
    try:
        stream.close()
    except Exception:
        pass


def _decode_pcm(raw: bytes, sample_width: int) -> np.ndarray:
    """Decode PCM bytes to float32 in [-1, 1]."""
    if sample_width == 1:
        return (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    if sample_width == 2:
        return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if sample_width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        value = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        value = np.where(value & 0x800000, value - 0x1000000, value)
        return value.astype(np.float32) / 8388608.0
    if sample_width == 4:
        return np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    raise AudioError(f"Unsupported WAV sample width: {sample_width} bytes")


SINC_RADIUS = 4


def _sinc_resample(
    sample: np.ndarray, positions: np.ndarray, cutoff: float = 1.0
) -> np.ndarray:
    """Band-limited resampling with a Hann-windowed sinc kernel.

    ``positions`` are fractional source sample indices for each output frame.
    ``cutoff`` below 1.0 applies the anti-alias low-pass needed when the output
    rate is lower than the source rate.
    """
    if len(sample) == 0 or len(positions) == 0:
        return sample
    base = np.floor(positions).astype(np.int64)
    offsets = np.arange(-SINC_RADIUS + 1, SINC_RADIUS + 1, dtype=np.float64)
    indices = base[:, None] + offsets[None, :].astype(np.int64)
    clipped = np.clip(indices, 0, len(sample) - 1)
    delta = positions[:, None] - indices
    window = np.where(
        np.abs(delta) < SINC_RADIUS,
        0.5 + 0.5 * np.cos(np.pi * delta / SINC_RADIUS),
        0.0,
    )
    weights = cutoff * np.sinc(cutoff * delta) * window
    totals = weights.sum(axis=1, keepdims=True)
    weights = np.divide(
        weights, totals, out=np.zeros_like(weights), where=np.abs(totals) > 1e-9
    )
    gathered = sample[clipped]  # (frames, taps, channels)
    result = np.einsum("ft,ftc->fc", weights, gathered, optimize=True)
    return np.ascontiguousarray(result, dtype=np.float32)


def _resample(sample: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate or len(sample) == 0:
        return sample
    out_len = max(1, int(round(len(sample) * dst_rate / src_rate)))
    step = src_rate / dst_rate
    positions = np.arange(out_len, dtype=np.float64) * step
    positions = np.minimum(positions, len(sample) - 1)
    return _sinc_resample(sample, positions, cutoff=min(1.0, 1.0 / step))


def _pitch_shift(sample: np.ndarray, factor: float) -> np.ndarray:
    """Resample to change pitch and duration (factor > 1 = higher/shorter)."""
    if abs(factor - 1.0) < 0.0005 or len(sample) == 0:
        return sample
    out_len = max(1, int(round(len(sample) / factor)))
    positions = np.arange(out_len, dtype=np.float64) * factor
    positions = np.minimum(positions, len(sample) - 1)
    return _sinc_resample(sample, positions, cutoff=min(1.0, 1.0 / factor))


def _trim_silence(audio: np.ndarray, rate: int) -> np.ndarray:
    """Trim leading/trailing near-silence while keeping the attack intact."""
    if len(audio) == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak < 1e-6:
        return audio
    threshold = max(1e-5, peak * 0.005)
    envelope = np.max(np.abs(audio), axis=1)
    indices = np.flatnonzero(envelope > threshold)
    if len(indices) == 0:
        return audio
    start = max(0, int(indices[0]) - int(0.001 * rate))
    end = min(len(audio), int(indices[-1]) + int(0.003 * rate) + 1)
    return audio[start:end]


def _read_audio_file(path: Path) -> tuple[np.ndarray, int]:
    """Read a WAV/FLAC/OGG/MP3 file into a float32 ``(frames, channels)`` array.

    ``wave`` is kept as the fast path for ordinary PCM WAVs. Files it cannot
    handle (float WAV, WAVE_FORMAT_EXTENSIBLE, compressed formats) fall back to
    libsndfile through ``soundfile``.

    Only the first ``MAX_SAMPLE_SECONDS`` are decoded. Keyboard samples are
    short; decoding a huge or malicious compressed file in full before
    truncating it would allocate memory proportional to the whole file.
    """
    suffix = path.suffix.casefold()
    if suffix in {".wav", ".wave"}:
        try:
            with wave.open(str(path), "rb") as handle:
                channels = handle.getnchannels()
                sample_width = handle.getsampwidth()
                source_rate = handle.getframerate()
                frame_count = handle.getnframes()
                if frame_count <= 0:
                    raise AudioError("empty file")
                if channels <= 0:
                    raise AudioError("invalid channel count")
                if channels > MAX_SOURCE_CHANNELS:
                    raise AudioError(
                        f"unsupported channel count: {channels} "
                        f"(limit {MAX_SOURCE_CHANNELS})"
                    )
                if source_rate <= 0:
                    raise AudioError("invalid sample rate")
                if source_rate > MAX_SOURCE_RATE:
                    raise AudioError(
                        f"unsupported sample rate: {source_rate} "
                        f"(limit {MAX_SOURCE_RATE})"
                    )
                if sample_width not in (1, 2, 3, 4):
                    raise AudioError(
                        f"unsupported WAV sample width: {sample_width} bytes"
                    )
                max_frames = max(1, int(MAX_SAMPLE_SECONDS * source_rate))
                raw = handle.readframes(min(frame_count, max_frames))
            audio = _decode_pcm(raw, sample_width).reshape(-1, channels)
            return audio.astype(np.float32, copy=False), int(source_rate)
        except (wave.Error, EOFError, OSError):
            # Fall through to soundfile for float WAV and other WAV variants.
            pass

    try:
        info = sf.info(str(path))
        if info.frames <= 0 or info.samplerate <= 0:
            raise AudioError("empty file")
        if info.channels > MAX_SOURCE_CHANNELS:
            raise AudioError(
                f"unsupported channel count: {info.channels} "
                f"(limit {MAX_SOURCE_CHANNELS})"
            )
        if info.samplerate > MAX_SOURCE_RATE:
            raise AudioError(
                f"unsupported sample rate: {info.samplerate} "
                f"(limit {MAX_SOURCE_RATE})"
            )
        max_frames = max(1, int(MAX_SAMPLE_SECONDS * int(info.samplerate)))
        audio, source_rate = sf.read(
            str(path),
            dtype="float32",
            always_2d=True,
            frames=min(int(info.frames), max_frames),
        )
    except AudioError:
        raise
    except Exception as exc:
        raise AudioError(f"could not decode audio: {exc}") from exc
    if audio.size == 0 or source_rate <= 0:
        raise AudioError("empty file")
    return np.asarray(audio, dtype=np.float32), int(source_rate)


def _load_audio_raw(path: Path, target_rate: int) -> np.ndarray:
    """Load any supported audio file without loudness normalization.

    Normalization is applied per pack so relative key loudness (for example,
    Space/Backspace versus Tab/Enter) is preserved.
    """
    audio, source_rate = _read_audio_file(path)
    # Float WAV/FLAC files can contain NaN or infinities. They would poison the
    # DC removal, normalization and finally the mixer, so replace them with
    # silence before any arithmetic touches the buffer.
    if not np.isfinite(audio).all():
        np.nan_to_num(audio, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
    channels = audio.shape[1]
    if channels <= 0:
        raise AudioError("invalid channel count")
    if channels == 1:
        audio = np.repeat(audio, TARGET_CHANNELS, axis=1)
    elif channels > TARGET_CHANNELS:
        audio = audio[:, :TARGET_CHANNELS]

    max_frames = int(MAX_SAMPLE_SECONDS * source_rate)
    if len(audio) > max_frames:
        audio = audio[:max_frames]

    # Remove DC offset before trimming/fading. `audio` is a freshly allocated
    # array at this point, so in-place is safe.
    audio -= audio.mean(axis=0, keepdims=True)
    audio = _trim_silence(audio, source_rate)

    # Short fades prevent clicks at sample boundaries. The 2 ms attack matches
    # community V2 packs and still keeps the switch transient crisp; the 5 ms release
    # avoids a hard edge when a sample is cut.
    fade_in = min(
        max(1, int(SAMPLE_FADE_IN_SECONDS * source_rate)),
        max(1, len(audio) // 4),
    )
    fade_out = min(
        max(1, int(SAMPLE_FADE_OUT_SECONDS * source_rate)),
        max(1, len(audio) // 4),
    )
    if fade_in > 1:
        audio[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
    if fade_out > 1:
        audio[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]

    peak = float(np.max(np.abs(audio)))
    if peak < 1e-4:
        raise AudioError("sample is silent")

    audio = _resample(audio, source_rate, target_rate)
    return np.ascontiguousarray(audio.astype(np.float32, copy=False))


# Kept as an alias for older callers/tests.
_load_wav_raw = _load_audio_raw


def _unique_samples(groups: dict[str, list[np.ndarray]]) -> list[np.ndarray]:
    return list(
        {
            id(sample): sample
            for group in groups.values()
            for sample in group
            if len(sample)
        }.values()
    )


def _gated_rms(samples: list[np.ndarray], frame: int = 1024, hop: int = 512) -> float:
    """Approximate perceived loudness with a simple gated RMS measurement.

    Frames quieter than -50 dBFS are ignored so leading/trailing silence and
    very quiet tails do not drag the pack level down. This is intentionally
    dependency-free; keyboard clicks are short transients, not programme
    material, so a full LUFS implementation is unnecessary.
    """
    total = 0.0
    weight = 0.0
    gate = 10.0 ** (-50.0 / 20.0)
    for sample in samples:
        if len(sample) == 0:
            continue
        mono = sample.mean(axis=1)
        if len(mono) <= frame:
            frames = mono.reshape(1, -1)
        else:
            count = 1 + (len(mono) - frame) // hop
            frames = np.stack(
                [mono[index * hop : index * hop + frame] for index in range(count)]
            )
        rms = np.sqrt(np.mean(frames * frames, axis=1))
        keep = rms >= gate
        if not np.any(keep):
            continue
        total += float(np.sum(rms[keep] ** 2)) * frame
        weight += float(np.count_nonzero(keep)) * frame
    if weight <= 0.0:
        return 0.0
    return float(np.sqrt(total / weight))


def _apply_loudness_gain(samples: list[np.ndarray], target_rms: float) -> None:
    rms = _gated_rms(samples)
    if rms <= 1e-6:
        return
    gain = target_rms / rms
    peak = max((float(np.max(np.abs(sample))) for sample in samples), default=0.0)
    if peak > 1e-6:
        gain = min(gain, 0.95 / peak)
    gain = min(4.0, max(0.05, gain))
    for sample in samples:
        sample *= gain


def _normalize_pack(
    down: dict[str, list[np.ndarray]],
    up: dict[str, list[np.ndarray]] | None,
    mode: str,
    gain: float,
    loudness_match: bool = False,
) -> None:
    """Normalize down/up samples in place.

    ``peak`` matches the original MechKeys behavior (each sample independently
    normalized). ``pack`` applies one gain to the whole pack, preserving the
    relative loudness of different keys and releases. ``loudness`` targets a
    gated RMS so different packs feel similarly loud. ``none`` only applies
    gain.
    """
    down_samples = _unique_samples(down)
    up_samples = _unique_samples(up or {})
    if not down_samples:
        raise AudioError("pack contains no samples")
    # A file may be referenced by both a down and an up entry. The loader
    # caches arrays by path, so it can be the same object in both lists; apply
    # normalization exactly once per unique sample.
    all_samples = list(
        {id(sample): sample for sample in down_samples + up_samples}.values()
    )

    if mode == "peak":
        for sample in all_samples:
            peak = float(np.max(np.abs(sample)))
            if peak < 1e-4:
                continue
            sample *= TARGET_PEAK / peak
    elif mode in {"pack", "loudness"}:
        # Keep the existing down-sample level; releases inherit that gain so
        # their relative loudness is preserved.
        peak = max(float(np.max(np.abs(sample))) for sample in down_samples)
        if peak < 1e-4:
            raise AudioError("pack is silent")
        if mode == "pack":
            scale = TARGET_PEAK / peak
            for sample in all_samples:
                sample *= scale
    elif mode == "none":
        pass
    else:
        raise AudioError(f"Unknown normalization mode: {mode}")

    if mode != "none" and (loudness_match or mode == "loudness"):
        _apply_loudness_gain(all_samples, TARGET_RMS)
    # Apply the pack/user gain after loudness matching so the Pack Manager
    # control remains an audible trim instead of being normalized away.
    if gain != 1.0:
        for sample in all_samples:
            sample *= gain
    for sample in all_samples:
        np.clip(sample, -0.98, 0.98, out=sample)


class SoundBankCache:
    """Small LRU cache of decoded packs.

    Decoding a pack is CPU- and IO-heavy; keeping a couple of recently used
    banks makes switching between packs instant while keeping memory bounded
    for 8 GB machines.
    """

    def __init__(
        self,
        max_entries: int = MAX_CACHE_PACKS,
        max_bytes: int = MAX_CACHE_BYTES,
    ):
        self.max_entries = max(1, int(max_entries))
        self.max_bytes = max(0, int(max_bytes))
        self._items: OrderedDict[tuple, SoundBank] = OrderedDict()
        self._bytes = 0
        # Preload workers and a stream reopen can touch the cache at the same
        # time; keep the LRU bookkeeping consistent.
        self._lock = threading.RLock()

    def get(self, key: tuple) -> "SoundBank | None":
        with self._lock:
            bank = self._items.get(key)
            if bank is None:
                return None
            self._items.move_to_end(key)
            return bank

    def put(self, key: tuple, bank: "SoundBank") -> None:
        with self._lock:
            existing = self._items.pop(key, None)
            if existing is not None:
                self._bytes -= existing.estimated_bytes
            self._items[key] = bank
            self._bytes += bank.estimated_bytes
            while (
                len(self._items) > self.max_entries
                or (self.max_bytes and self._bytes > self.max_bytes)
            ) and len(self._items) > 1:
                _, old = self._items.popitem(last=False)
                self._bytes -= old.estimated_bytes

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def stats(self) -> dict:
        with self._lock:
            return {
                "entries": len(self._items),
                "bytes": self._bytes,
                "max_entries": self.max_entries,
                "max_bytes": self.max_bytes,
            }


class SoundBank:
    """In-memory, sample-rate-matched collection of pack samples.

    ``down`` maps category names and W3C key names to lists of samples. A list
    can contain multiple variations; the engine chooses one at random.
    """

    def __init__(
        self,
        down: dict[str, list[np.ndarray]],
        rate: int,
        folder: Path,
        info: PackInfo | None = None,
        regular_names: list[str] | None = None,
        up: dict[str, list[np.ndarray]] | None = None,
    ):
        if not down:
            raise AudioError(f"No usable audio files found in {folder}")
        self.down = down
        self.up = up or {}
        self.rate = rate
        self.folder = Path(folder)
        self.info = info
        self.load_ms = 0.0
        self.cached = False
        self.fingerprint = ""
        self.samples = {
            name: samples[0] for name, samples in down.items() if samples
        }
        self.up_samples = {
            name: samples[0] for name, samples in self.up.items() if samples
        }
        self.regular_names = regular_names or sorted(
            name for name in down if name not in SPECIAL_NAMES
        ) or sorted(down)

    @property
    def estimated_bytes(self) -> int:
        samples = {
            id(sample): sample
            for group in (self.down, self.up)
            for values in group.values()
            for sample in values
        }
        return sum(sample.nbytes for sample in samples.values())

    @classmethod
    def load(
        cls,
        folder: Path,
        rate: int,
        info: PackInfo | None = None,
        *,
        cache: SoundBankCache | None = None,
        loudness_match: bool = False,
    ) -> SoundBank:
        folder = Path(folder)
        if not folder.is_dir():
            raise AudioError(f"Sound folder not found: {folder}")

        if info is None:
            inferred = _infer_sounds(folder)
            info = PackInfo(
                id=folder.name,
                name=folder.name,
                folder=folder,
                sounds=inferred,
                normalize="peak",
            )

        sounds = info.sounds or _infer_sounds(folder)
        if not sounds:
            raise AudioError(f"No usable audio files found in {folder}")

        fingerprint = pack_fingerprint(folder)
        cache_key = (
            str(folder.resolve()),
            fingerprint,
            int(rate),
            bool(loudness_match),
            info.normalize,
            float(info.gain),
        )
        if cache is not None:
            cached = cache.get(cache_key)
            if cached is not None:
                cached.info = info
                cached.cached = True
                cached.load_ms = 0.0
                return cached

        started = time.perf_counter()

        # Load each unique file once. Decoding and resampling are independent
        # per file, so larger packs use a small bounded pool; keep small packs
        # on the calling thread to avoid thread-start overhead.
        relative_paths: list[str] = []
        seen_paths: set[str] = set()
        for entry in sounds.values():
            for direction in ("down", "up"):
                for relative in entry.get(direction, []):
                    if relative not in seen_paths:
                        seen_paths.add(relative)
                        relative_paths.append(relative)

        def _load_one(relative: str) -> tuple[str, np.ndarray | Exception]:
            try:
                return relative, _load_audio_raw(folder / relative, rate)
            except Exception as exc:
                return relative, exc

        if len(relative_paths) > PARALLEL_LOAD_THRESHOLD:
            memory_workers = max(1, MAX_PARALLEL_DECODE_BYTES // DECODE_WORKER_BYTES)
            workers = min(
                4,
                os.cpu_count() or 1,
                len(relative_paths),
                memory_workers,
            )
            with ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="MechKeysPackLoad"
            ) as pool:
                results = list(pool.map(_load_one, relative_paths))
        else:
            results = [_load_one(relative) for relative in relative_paths]

        decoded: dict[str, np.ndarray] = {}
        for relative, result in results:
            if isinstance(result, Exception):
                log.warning(
                    "Skipping sound %s in %s: %s",
                    relative,
                    folder.name,
                    result,
                )
            else:
                decoded[relative] = result

        down: dict[str, list[np.ndarray]] = {}
        up: dict[str, list[np.ndarray]] = {}
        for key, entry in sounds.items():
            for direction, target in (("down", down), ("up", up)):
                loaded = [
                    decoded[relative]
                    for relative in entry.get(direction, [])
                    if relative in decoded
                ]
                if loaded:
                    target[key] = loaded
        loaded_count = len(decoded)

        if not down:
            raise AudioError(f"No usable audio files found in {folder}")

        _normalize_pack(
            down,
            up,
            info.normalize,
            info.gain,
            loudness_match=loudness_match,
        )

        # Build the name list from files that actually decoded. Using the
        # manifest names here would misalign SoundBank.get() when one sample is
        # missing or corrupt.
        regular_paths = sounds.get("regular", {}).get("down", [])
        regular_names = [
            Path(relative).stem for relative in regular_paths if relative in decoded
        ]
        if not regular_names:
            default_paths = sounds.get("default", {}).get("down", [])
            regular_names = [
                Path(relative).stem
                for relative in default_paths
                if relative in decoded
            ]
        if not regular_names:
            regular_names = sorted(
                name for name in down if name not in SPECIAL_NAMES
            ) or sorted(down)

        load_ms = (time.perf_counter() - started) * 1000.0
        log.info(
            "Loaded %d samples for pack %s from %s at %d Hz "
            "(%s normalization) in %.0f ms",
            loaded_count,
            info.name,
            folder,
            rate,
            info.normalize,
            load_ms,
        )
        bank = cls(down, rate, folder, info, regular_names, up)
        bank.load_ms = load_ms
        bank.fingerprint = fingerprint
        if cache is not None:
            cache.put(cache_key, bank)
        return bank

    def has(self, name: str) -> bool:
        return bool(self.down.get(name))

    def get(self, name: str) -> np.ndarray | None:
        samples = self.down.get(name)
        if samples:
            return samples[0]
        if name in self.regular_names:
            index = self.regular_names.index(name)
            regular = self.down.get("regular") or self.down.get("default") or []
            if index < len(regular):
                return regular[index]
        return None

    def choose(self, category: str = "regular", key: str | None = None) -> np.ndarray | None:
        """Choose a sample for a key/category, with pack fallbacks."""
        names: list[str | None] = [key, category]
        if category == "delete":
            names.append("backspace")
        elif category == "numpad":
            names.append("regular")
        names.extend(["default", "regular"])
        seen: set[str] = set()
        for name in names:
            if not name or name in seen:
                continue
            seen.add(name)
            samples = self.down.get(name)
            if samples:
                return random.choice(samples)
        return None

    def choose_up(
        self, category: str = "regular", key: str | None = None
    ) -> np.ndarray | None:
        """Choose a release sample. Never falls back to a press sample."""
        names: list[str | None] = [key, category]
        if category == "delete":
            names.append("backspace")
        names.append("default")
        seen: set[str] = set()
        for name in names:
            if not name or name in seen:
                continue
            seen.add(name)
            samples = self.up.get(name)
            if samples:
                return random.choice(samples)
        return None

    def choose_regular(self) -> np.ndarray | None:
        return self.choose("regular")

    def stats(self, direction: str = "down") -> list[tuple[str, float, float]]:
        groups = self.up if direction == "up" else self.down
        rows = []
        for name in sorted(groups):
            sample = groups[name][0]
            rows.append(
                (
                    name,
                    len(sample) / float(self.rate),
                    float(np.max(np.abs(sample))),
                )
            )
        return rows


def _stereo_gains(variation: float, rng: random.Random | None = None) -> tuple[float, float]:
    """Return subtle L/R gain multipliers for one voice."""
    try:
        amount = min(1.0, max(0.0, float(variation))) * 0.25
    except (TypeError, ValueError):
        amount = 0.0
    if amount <= 0.0:
        return 1.0, 1.0
    generator = rng or random
    balance = generator.uniform(-amount, amount)
    return 1.0 - balance, 1.0 + balance


class AudioEngine:
    """Keeps one low-latency output stream open and mixes overlapping voices."""

    def __init__(
        self,
        sounds_dir: Path,
        volume: float = 0.8,
        random_pitch: float = 0.03,
        output_device: str = "",
        pack_info: PackInfo | None = None,
        *,
        exclusive: bool = False,
        blocksize: int = BLOCK_SIZE,
        sample_rate: int = 0,
        stereo_variation: float = 0.0,
    ):
        self._sounds_dir = Path(sounds_dir)
        self._active_info = pack_info
        self._volume = min(1.0, max(0.0, float(volume)))
        self._enabled = True
        self._master = self._volume
        self._random_pitch = min(0.15, max(0.0, float(random_pitch)))
        self._stereo_variation = min(1.0, max(0.0, float(stereo_variation)))
        self._device_hint = str(output_device or "").strip()

        self._bank: SoundBank | None = None
        self._stream: sd.OutputStream | None = None
        self._stream_rate: int | None = None
        self._device_label = ""
        self._stream_latency = 0.0
        self._cache = SoundBankCache()
        self._loudness_match = False
        self._device_changes = 0
        self._default_signature: tuple | None = None

        self._exclusive = bool(exclusive)
        self._blocksize = 0 if int(blocksize) <= 0 else min(4096, int(blocksize))
        self._requested_rate = (
            0 if int(sample_rate) <= 0 else min(384000, int(sample_rate))
        )
        self._notifier: Callable[[str, str], None] | None = None
        self._last_stream_error = ""
        self._notified_lost = False

        self._open_lock = threading.RLock()
        self._queue_lock = threading.Lock()
        self._pending: deque[tuple[np.ndarray, float, float]] = deque(
            maxlen=MAX_PENDING
        )
        self._voices: list[list] = []
        self._scratch: np.ndarray | None = None
        self._evict_curve: np.ndarray | None = None
        self._evictions = 0
        self._callback_errors = 0
        self._callback_underflows = 0
        self._callback_overflows = 0

        # Pitch variation is resampled on this worker instead of the keyboard
        # hook thread. The queue is bounded so a burst cannot grow without
        # limit; old requests are dropped like old pending voices.
        self._dsp_lock = threading.Lock()
        self._dsp_requests: deque[tuple[np.ndarray, float, float, float]] = deque(
            maxlen=MAX_PENDING
        )
        self._dsp_event = threading.Event()
        self._dsp_thread: threading.Thread | None = None

        self._stop_event = threading.Event()
        self._watchdog: threading.Thread | None = None

    # ------------------------------------------------------------------ public
    @property
    def bank(self) -> SoundBank | None:
        return self._bank

    @property
    def rate(self) -> int | None:
        return self._stream_rate

    def start(self) -> None:
        if self._watchdog and self._watchdog.is_alive():
            return
        self._stop_event.clear()
        # Drop anything a late key event queued after the previous stop.
        with self._queue_lock:
            self._pending.clear()
        with self._dsp_lock:
            self._dsp_requests.clear()
        try:
            self._open_stream()
        except Exception as exc:
            # A missing/unplugged device must not prevent the tray app from
            # starting: the watchdog below retries until a device appears.
            self._last_stream_error = str(exc)
            log.warning("Initial audio device could not be opened: %s", exc)
            self._notify(
                "warning",
                "Audio output is unavailable. MechKeys will keep retrying "
                "and will start playing when a device appears.",
            )
        self._watchdog = threading.Thread(
            target=self._watch_audio, name="MechKeysAudioWatchdog", daemon=True
        )
        self._watchdog.start()
        self._dsp_thread = threading.Thread(
            target=self._run_dsp, name="MechKeysAudioDsp", daemon=True
        )
        self._dsp_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._dsp_event.set()
        watchdog = self._watchdog
        if watchdog and watchdog.is_alive():
            watchdog.join(timeout=2.0)
        # Keep the reference when the thread is still alive so a quick
        # stop/start cannot clear the stop event and run two watchdogs.
        if watchdog is None or not watchdog.is_alive():
            self._watchdog = None
        dsp = self._dsp_thread
        if dsp and dsp.is_alive():
            dsp.join(timeout=2.0)
        if dsp is None or not dsp.is_alive():
            self._dsp_thread = None
        with self._dsp_lock:
            self._dsp_requests.clear()
        with self._open_lock:
            self._close_stream()
        with self._queue_lock:
            self._pending.clear()
        self._voices.clear()

    def set_enabled_volume(self, volume: float, enabled: bool) -> None:
        self._volume = min(1.0, max(0.0, float(volume)))
        self._enabled = bool(enabled)
        self._master = self._volume if self._enabled else 0.0

    def set_random_pitch(self, value: float) -> None:
        self._random_pitch = min(0.15, max(0.0, float(value)))

    def set_stereo_variation(self, value: float) -> None:
        self._stereo_variation = min(1.0, max(0.0, float(value)))

    def set_notifier(self, notifier: Callable[[str, str], None] | None) -> None:
        """Register a user-facing notification callback (kind, message)."""
        self._notifier = notifier

    def set_audio_options(
        self,
        *,
        exclusive: bool | None = None,
        blocksize: int | None = None,
        sample_rate: int | None = None,
    ) -> None:
        """Update WASAPI/buffer options and reopen an active stream.

        On failure the previous options are restored and the working stream is
        left untouched, so a bad buffer size cannot silence the app.
        """
        previous = (self._exclusive, self._blocksize, self._requested_rate)
        if exclusive is not None:
            self._exclusive = bool(exclusive)
        if blocksize is not None:
            self._blocksize = 0 if int(blocksize) <= 0 else min(4096, int(blocksize))
        if sample_rate is not None:
            self._requested_rate = (
                0 if int(sample_rate) <= 0 else min(384000, int(sample_rate))
            )
        if self._stream is None:
            return
        try:
            self._open_stream()
            self._notify(
                "info",
                f"Audio output reopened: {self._device_label}",
            )
        except Exception:
            self._exclusive, self._blocksize, self._requested_rate = previous
            raise

    def preload_pack(self, info: PackInfo) -> bool:
        """Decode a pack into the cache without making it active."""
        rate = self._stream_rate
        if rate is None:
            return False
        try:
            SoundBank.load(
                info.folder,
                rate,
                info,
                cache=self._cache,
                loudness_match=self._loudness_match,
            )
            return True
        except Exception:
            log.debug("Could not preload pack %s", info.id, exc_info=True)
            return False

    def _notify(self, kind: str, message: str) -> None:
        notifier = self._notifier
        if notifier is None:
            return
        try:
            notifier(kind, message)
        except Exception:
            log.debug("Audio notifier failed", exc_info=True)

    def set_loudness_match(self, value: bool) -> None:
        value = bool(value)
        if value == self._loudness_match:
            return
        self._loudness_match = value
        if self._stream is not None:
            try:
                self.reload_bank()
            except Exception:
                # Keep playback on the previous bank; the next pack/device load
                # will retry with the new setting.
                log.exception("Could not reload pack for loudness setting")

    def clear_cache(self) -> None:
        self._cache.clear()

    @property
    def cache_stats(self) -> dict:
        return self._cache.stats()

    @property
    def pack_info(self) -> PackInfo | None:
        return self._active_info

    def set_sounds_dir(self, folder: Path) -> None:
        """Use a legacy folder of WAV files (no pack metadata)."""
        self._active_info = None
        self._sounds_dir = Path(folder)
        self.reload_bank()

    def set_pack(self, info: PackInfo) -> None:
        """Load a pack atomically. The old pack stays active on failure."""
        with self._open_lock:
            if self._stream_rate is None:
                self._active_info = info
                self._sounds_dir = Path(info.folder)
                return
            bank = SoundBank.load(
                info.folder,
                self._stream_rate,
                info,
                cache=self._cache,
                loudness_match=self._loudness_match,
            )
            self._active_info = info
            self._sounds_dir = Path(info.folder)
            self._bank = bank

    def reload_bank(self) -> None:
        with self._open_lock:
            if self._stream_rate is None:
                return
            self._cache.clear()
            if self._active_info is not None:
                bank = SoundBank.load(
                    self._active_info.folder,
                    self._stream_rate,
                    self._active_info,
                    cache=self._cache,
                    loudness_match=self._loudness_match,
                )
            else:
                bank = SoundBank.load(
                    self._sounds_dir,
                    self._stream_rate,
                    cache=self._cache,
                    loudness_match=self._loudness_match,
                )
            self._bank = bank

    def play(
        self,
        kind: str = "regular",
        key: str | None = None,
        gain: float = 1.0,
    ) -> None:
        """Queue a sound for a category and optional W3C key name."""
        bank = self._bank
        stream = self._stream
        if bank is None or stream is None or not stream.active:
            return
        if self._master <= 0.0:
            return

        sample = bank.choose(kind, key)
        special = kind not in ("regular", "default")
        if sample is None:
            return
        self._queue_sample(bank, sample, special, gain)

    def play_up(
        self,
        kind: str = "regular",
        key: str | None = None,
        gain: float = 1.0,
    ) -> None:
        """Queue a key-release sample, if the pack has one."""
        bank = self._bank
        stream = self._stream
        if bank is None or stream is None or not stream.active:
            return
        if self._master <= 0.0:
            return

        sample = bank.choose_up(kind, key)
        if sample is None:
            return
        self._queue_sample(bank, sample, special=True, extra_gain=gain)

    def _queue_sample(
        self,
        bank: SoundBank,
        sample: np.ndarray,
        special: bool,
        extra_gain: float = 1.0,
    ) -> None:
        variation = self._random_pitch
        if bank.info is not None and bank.info.pitch_variation is not None:
            variation = bank.info.pitch_variation

        pitch = 1.0
        if variation > 0.0:
            strength = 0.5 if special else 1.0
            pitch += random.uniform(-variation, variation) * strength
        gain = random.uniform(0.92, 1.0) * min(4.0, max(0.0, float(extra_gain)))
        gain_l, gain_r = _stereo_gains(self._stereo_variation)

        if abs(pitch - 1.0) < 0.0005:
            with self._queue_lock:
                self._pending.append((sample, gain * gain_l, gain * gain_r))
            return

        # Pitch shifting resamples the whole sample. Keep that off the
        # keyboard hook thread so key events are never delayed by DSP work.
        dsp = self._dsp_thread
        if dsp is not None and dsp.is_alive():
            with self._dsp_lock:
                self._dsp_requests.append(
                    (sample, gain * gain_l, gain * gain_r, pitch)
                )
            self._dsp_event.set()
            return

        # No DSP worker (for example a direct AudioEngine use in tests):
        # fall back to doing the work inline rather than dropping the sound.
        sample = _pitch_shift(sample, pitch)
        with self._queue_lock:
            self._pending.append((sample, gain * gain_l, gain * gain_r))

    def _run_dsp(self) -> None:
        """Apply pitch variation away from the keyboard hook thread."""
        while not self._stop_event.is_set():
            if not self._dsp_event.wait(0.5):
                continue
            self._dsp_event.clear()
            while not self._stop_event.is_set():
                with self._dsp_lock:
                    if not self._dsp_requests:
                        break
                    sample, gain_l, gain_r, pitch = self._dsp_requests.popleft()
                try:
                    shifted = _pitch_shift(sample, pitch)
                except Exception:
                    log.exception("Could not pitch-shift a queued sample")
                    continue
                with self._queue_lock:
                    self._pending.append((shifted, gain_l, gain_r))

    def play_named(self, name: str) -> None:
        self.play(name)

    def describe(self) -> dict:
        bank = self._bank
        info = self._active_info
        return {
            "device": self._device_label or "not open",
            "configured_device": display_device_hint(self._device_hint),
            "sample_rate": self._stream_rate,
            "latency_ms": round(self._stream_latency * 1000.0, 1),
            "stream_active": bool(self._stream and self._stream.active),
            "sounds": len(bank.samples) if bank else 0,
            "key_up_samples": len(bank.up_samples) if bank else 0,
            "sounds_dir": str(self._sounds_dir),
            "pack_id": info.id if info else "",
            "pack_name": info.name if info else "",
            "pack_brand": info.brand if info else "",
            "pack_license": info.license if info else "",
            "pack_author": info.author if info else "",
            "pack_verified": info.verified if info else False,
            "pack_provenance": info.provenance if info else "",
            "bank_load_ms": (
                round(bank.load_ms, 1) if isinstance(bank, SoundBank) else 0.0
            ),
            "bank_cached": bool(getattr(bank, "cached", False)),
            "cache": self._cache.stats(),
            "loudness_match": self._loudness_match,
            "stereo_variation": self._stereo_variation,
            "exclusive": self._exclusive,
            "exclusive_active": "exclusive" in self._device_label.casefold(),
            "blocksize": self._blocksize,
            "requested_sample_rate": self._requested_rate,
            "last_stream_error": self._last_stream_error,
            "device_changes": self._device_changes,
            "callback_errors": self._callback_errors,
            "callback_underflows": self._callback_underflows,
            "callback_overflows": self._callback_overflows,
            "evictions": self._evictions,
        }

    # --------------------------------------------------------------- internals
    def _close_stream(self) -> None:
        stream = self._stream
        self._stream = None
        self._stream_rate = None
        self._device_label = ""
        self._stream_latency = 0.0
        # The old stream is gone, so any in-flight voices and their rate-specific
        # eviction curves are stale.
        self._voices.clear()
        self._evict_curve = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    def _wasapi_settings(self, exclusive: bool | None = None):
        exclusive = self._exclusive if exclusive is None else bool(exclusive)
        try:
            return sd.WasapiSettings(
                exclusive=exclusive, auto_convert=not exclusive
            )
        except TypeError:
            try:
                return sd.WasapiSettings(exclusive=exclusive)
            except Exception:
                return None
        except Exception:
            return None

    def _candidate_devices(self):
        candidates: list[tuple[int | None, dict, str]] = []
        seen_indices: set[int] = set()
        try:
            hostapis = sd.query_hostapis()
        except Exception:
            hostapis = ()

        def host_name(info: dict) -> str:
            try:
                return str(hostapis[int(info.get("hostapi", 0))].get("name", ""))
            except Exception:
                return ""

        def add(device_index: int | None, info: dict, label: str) -> None:
            if device_index is not None:
                if device_index in seen_indices:
                    return
                seen_indices.add(device_index)
            candidates.append((device_index, info, label))

        hint = self._device_hint.strip()
        if hint:
            matches: list[int] = []
            try:
                all_devices = sd.query_devices()
                hint_name, hint_host = split_device_selector(hint)
                if hint.isdigit() and not hint_host:
                    # Legacy numeric hint. Keep working, but the Settings
                    # window migrates it to a name+host selector on save.
                    index = int(hint)
                    if 0 <= index < len(all_devices) and int(
                        all_devices[index].get("max_output_channels", 0)
                    ) > 0:
                        matches = [index]
                else:
                    matches = match_output_devices(
                        all_devices,
                        hint_name,
                        hint_host,
                        host_name,
                    )
            except Exception as exc:
                log.warning("Could not resolve output_device=%r: %s", hint, exc)

            for index in matches[:5]:
                info = dict(sd.query_devices(index))
                add(index, info, f"configured {host_name(info)}")
            if not matches:
                log.warning(
                    "No output device matched output_device=%r; using defaults",
                    hint,
                )

        wasapi_index = None
        for index, info in enumerate(hostapis):
            if "WASAPI" in str(info.get("name", "")).upper():
                wasapi_index = index
                break

        if wasapi_index is not None:
            host = hostapis[wasapi_index]
            device_index = int(host.get("default_output_device", -1))
            if device_index >= 0:
                try:
                    info = dict(sd.query_devices(device_index))
                    info["_hostapi_name"] = host.get("name", "WASAPI")
                    add(
                        device_index,
                        info,
                        f"{host.get('name', 'WASAPI')} shared",
                    )
                except Exception as exc:
                    log.warning("Could not query WASAPI default device: %s", exc)

        try:
            info = dict(sd.query_devices(kind="output"))
            host_name_value = host_name(info)
            add(None, info, f"system default {host_name_value}".strip())
        except Exception as exc:
            log.warning("Could not query default output device: %s", exc)

        return candidates

    def _default_output_signature(self) -> tuple | None:
        try:
            info = sd.query_devices(kind="output")
            return (
                str(info.get("name", "")),
                int(info.get("hostapi", -1)),
                int(info.get("default_samplerate", 0)),
            )
        except Exception:
            return None

    def set_output_device(self, hint: str) -> None:
        """Switch to a device by name+host selector, name, or index.

        Empty means the system default. New callers store the stable
        ``name :: host API`` selector; bare names and legacy numeric indices
        still resolve.
        """
        previous = self._device_hint
        self._device_hint = str(hint or "").strip()
        if self._stream is not None:
            try:
                self._open_stream()
            except Exception:
                # Keep the old hint so the watchdog retries the device that is
                # actually still playing instead of the failed one.
                self._device_hint = previous
                raise

    def _open_stream(self) -> None:
        with self._open_lock:
            if self._stop_event.is_set():
                raise AudioError("Audio engine is stopped")
            errors: list[str] = []
            # Keep an active stream alive until its replacement is ready. An
            # inactive one is safe to release before retrying.
            current = self._stream
            if current is not None:
                try:
                    still_active = bool(current.active)
                except Exception:
                    still_active = False
                if not still_active:
                    self._close_stream()
            candidates = self._candidate_devices()
            if not candidates:
                raise AudioError("No audio output device was found")

            for device_index, info, label in candidates:
                device_rate = int(
                    round(float(info.get("default_samplerate") or 48000))
                )
                if device_rate < 8000 or device_rate > 384000:
                    device_rate = 48000
                rates: list[int] = []
                if self._requested_rate:
                    rates.append(self._requested_rate)
                if device_rate not in rates:
                    rates.append(device_rate)

                name = str(info.get("name", "Unknown output"))
                is_wasapi = "WASAPI" in label.upper()
                modes = [False]
                if is_wasapi and self._exclusive:
                    modes = [True, False]

                for samplerate in rates:
                    for exclusive in modes:
                        extra = (
                            self._wasapi_settings(exclusive)
                            if is_wasapi
                            else None
                        )
                        mode = (
                            "exclusive"
                            if exclusive
                            else ("shared" if is_wasapi else "shared")
                        )
                        for latency in ("low", None):
                            kwargs = {
                                "samplerate": samplerate,
                                "channels": TARGET_CHANNELS,
                                "dtype": "float32",
                                "blocksize": self._blocksize,
                                "callback": self._callback,
                            }
                            if device_index is not None:
                                kwargs["device"] = device_index
                            if extra is not None:
                                kwargs["extra_settings"] = extra
                            if latency is not None:
                                kwargs["latency"] = latency

                            stream = None
                            try:
                                # Do not start the callback yet: the bank must
                                # be decoded for this stream's rate first.
                                stream = sd.OutputStream(**kwargs)
                            except Exception as exc:
                                errors.append(
                                    f"{name} ({label}, {mode}, "
                                    f"{samplerate} Hz, block "
                                    f"{self._blocksize or 'auto'}): {exc}"
                                )
                                _close_output_stream(stream)
                                continue

                            # The device accepted this configuration. Load the
                            # bank only after the device rate is known, and only
                            # assign it once loading worked. A pack failure is
                            # not a device failure: retrying it for every
                            # candidate/rate/mode/latency combination would
                            # repeat the decode and hide the real cause.
                            try:
                                if self._active_info is not None:
                                    bank = SoundBank.load(
                                        self._active_info.folder,
                                        samplerate,
                                        self._active_info,
                                        cache=self._cache,
                                        loudness_match=self._loudness_match,
                                    )
                                else:
                                    bank = SoundBank.load(
                                        self._sounds_dir,
                                        samplerate,
                                        cache=self._cache,
                                        loudness_match=self._loudness_match,
                                    )
                            except Exception as exc:
                                _close_output_stream(stream)
                                message = f"Could not load the sound pack: {exc}"
                                self._last_stream_error = message
                                raise AudioError(message) from exc

                            if self._stop_event.is_set():
                                _close_output_stream(stream)
                                raise AudioError("Audio engine is stopped")
                            # Stop the old callback before swapping shared mixer
                            # state. The new stream is created but not started,
                            # so no second callback can run during the decode.
                            old_stream = self._stream
                            old_rate = self._stream_rate
                            old_bank = self._bank
                            old_curve = self._evict_curve
                            if old_stream is not None:
                                try:
                                    old_stream.stop()
                                except Exception:
                                    pass
                            self._stream = stream
                            self._stream_rate = samplerate
                            self._evict_curve = np.linspace(
                                1.0,
                                0.0,
                                max(
                                    1,
                                    int(
                                        samplerate
                                        * VOICE_EVICT_FADE_SECONDS
                                    ),
                                ),
                                dtype=np.float32,
                            )
                            self._bank = bank
                            try:
                                stream.start()
                            except Exception as exc:
                                # Restore the previous stream so a failed switch
                                # does not leave the app silent with shared state
                                # pointing at a dead stream.
                                self._stream = old_stream
                                self._stream_rate = old_rate
                                self._bank = old_bank
                                self._evict_curve = old_curve
                                _close_output_stream(stream)
                                if old_stream is not None:
                                    try:
                                        old_stream.start()
                                    except Exception:
                                        self._stream = None
                                        _close_output_stream(old_stream)
                                errors.append(
                                    f"{name} ({label}, {mode}, "
                                    f"{samplerate} Hz, block "
                                    f"{self._blocksize or 'auto'}): {exc}"
                                )
                                continue
                            self._device_label = (
                                f"{name} [{label}, {mode}]"
                            )
                            self._last_stream_error = ""
                            self._notified_lost = False
                            self._default_signature = (
                                self._default_output_signature()
                            )
                            try:
                                self._stream_latency = float(stream.latency)
                            except Exception:
                                self._stream_latency = 0.0
                            if (
                                old_stream is not None
                                and old_stream is not stream
                            ):
                                try:
                                    old_stream.close()
                                except Exception:
                                    pass
                            if exclusive and self._requested_rate and (
                                samplerate != self._requested_rate
                            ):
                                log.warning(
                                    "Exclusive mode ignored %d Hz; using %d Hz",
                                    self._requested_rate,
                                    samplerate,
                                )
                            log.info(
                                "Audio engine ready: %s, %d Hz, "
                                "%.1f ms latency",
                                self._device_label,
                                samplerate,
                                self._stream_latency * 1000.0,
                            )
                            return

            self._last_stream_error = errors[-1] if errors else ""
            raise AudioError(
                "Could not open an audio output stream.\n"
                + "\n".join(errors[-4:])
            )

    def _record_status(self, status) -> None:
        try:
            if status.output_underflow:
                self._callback_underflows += 1
            if status.output_overflow:
                self._callback_overflows += 1
        except Exception:
            pass

    def _callback(self, outdata, frames, time_info, status) -> None:
        try:
            if status is not None:
                self._record_status(status)
            outdata.fill(0.0)
            master = self._master
            if master <= 0.0:
                self._voices.clear()
                return

            with self._queue_lock:
                while self._pending:
                    data, gain_l, gain_r = self._pending.popleft()
                    # [samples, position, gain L, gain R, evict position, evict length]
                    self._voices.append([data, 0, gain_l, gain_r, 0, 0])

            evict_frames = max(
                1,
                int((self._stream_rate or 48000) * VOICE_EVICT_FADE_SECONDS),
            )
            if len(self._voices) > MAX_VOICES:
                for voice in self._voices[: len(self._voices) - MAX_VOICES]:
                    if voice[5] == 0:
                        voice[4] = 0
                        voice[5] = evict_frames
                        self._evictions += 1
            curve = self._evict_curve
            if curve is None or len(curve) != evict_frames:
                curve = np.linspace(1.0, 0.0, evict_frames, dtype=np.float32)
                self._evict_curve = curve

            scratch = self._scratch
            if scratch is None or scratch.shape[0] < frames:
                scratch = np.empty((frames, TARGET_CHANNELS), dtype=np.float32)
                self._scratch = scratch

            # Mix into a preallocated scratch buffer and compact `_voices` in
            # place: the real-time callback must not allocate per block.
            write = 0
            for voice in self._voices:
                data, position, gain_l, gain_r, evict_pos, evict_len = voice
                remaining = len(data) - position
                if remaining <= 0:
                    continue
                count = min(frames, remaining)
                if evict_len:
                    fade_left = evict_len - evict_pos
                    if fade_left <= 0:
                        continue
                    count = min(count, fade_left)
                block = data[position : position + count]
                np.multiply(
                    block[:, 0], gain_l * master, out=scratch[:count, 0]
                )
                np.multiply(
                    block[:, 1], gain_r * master, out=scratch[:count, 1]
                )
                if evict_len:
                    # Apply the final 10 ms of the voice sample-by-sample so an
                    # overflowing pool ramps the oldest tail down instead of
                    # cutting it off with a click.
                    curve_pos = min(evict_pos, len(curve) - 1)
                    envelope = curve[curve_pos : curve_pos + count]
                    if len(envelope) < count:
                        count = len(envelope)
                    np.multiply(
                        scratch[:count, 0], envelope[:count], out=scratch[:count, 0]
                    )
                    np.multiply(
                        scratch[:count, 1], envelope[:count], out=scratch[:count, 1]
                    )
                outdata[:count] += scratch[:count]
                position += count
                if evict_len:
                    evict_pos += count
                    voice[4] = evict_pos
                finished = position >= len(data) or (
                    evict_len > 0 and evict_pos >= evict_len
                )
                if not finished:
                    voice[1] = position
                    self._voices[write] = voice
                    write += 1
            del self._voices[write:]
            np.clip(outdata, -1.0, 1.0, out=outdata)
        except Exception:
            self._callback_errors += 1
            try:
                outdata.fill(0.0)
            except Exception:
                pass

    def _watch_audio(self) -> None:
        failures = 0
        last_switch_attempt = 0.0
        while not self._stop_event.wait(2.0):
            if self._callback_errors:
                log.warning(
                    "Audio callback recovered from %d error(s)", self._callback_errors
                )
                self._callback_errors = 0
            stream = self._stream
            try:
                stream_active = bool(stream.active) if stream is not None else False
            except Exception:
                # A closed/removed PortAudio stream can raise from .active.
                stream_active = False
                self._last_stream_error = "audio stream is no longer available"
            if stream_active:
                if self._notified_lost:
                    self._notified_lost = False
                    self._notify(
                        "info", f"Audio output restored: {self._device_label}"
                    )
                # In automatic mode, follow the OS default when the user plugs
                # in headphones, docks a laptop, or changes the default device.
                if not self._device_hint:
                    signature = self._default_output_signature()
                    now = time.monotonic()
                    if (
                        signature is not None
                        and self._default_signature is not None
                        and signature != self._default_signature
                        and now - last_switch_attempt >= 5.0
                    ):
                        last_switch_attempt = now
                        log.info(
                            "Default audio output changed; reopening the stream"
                        )
                        try:
                            self._open_stream()
                            self._device_changes += 1
                            failures = 0
                            self._notify(
                                "info",
                                f"Audio output changed to {self._device_label}",
                            )
                        except Exception as exc:
                            log.warning("Could not follow the default device: %s", exc)
                continue
            log.warning("Audio output stream is inactive; trying to reopen it")
            last_switch_attempt = time.monotonic()
            try:
                self._open_stream()
                failures = 0
                self._device_changes += 1
                if self._notified_lost:
                    self._notified_lost = False
                self._notify(
                    "info", f"Audio output restored: {self._device_label}"
                )
            except Exception as exc:
                failures += 1
                self._last_stream_error = str(exc)
                log.warning("Audio reopen failed (%d): %s", failures, exc)
                if failures >= 2 and not self._notified_lost:
                    self._notified_lost = True
                    self._notify(
                        "warning",
                        "Audio output is unavailable. MechKeys will keep "
                        "retrying and will resume when a device returns.",
                    )
                delay = min(30.0, 3.0 * failures)
                if self._stop_event.wait(delay):
                    break
