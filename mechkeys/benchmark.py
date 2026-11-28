"""Offline and live audio benchmark helpers."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from .audio import AudioEngine, SoundBank, _pitch_shift


def benchmark_pack(
    folder: Path,
    *,
    rate: int = 48000,
    iterations: int = 5,
    pitch_variation: float = 0.03,
) -> dict[str, Any]:
    """Measure decoded-bank load and pitch-shift cost for one pack."""
    folder = Path(folder)
    iterations = max(1, min(50, int(iterations)))
    load_times: list[float] = []
    bank: SoundBank | None = None
    for _ in range(iterations):
        started = time.perf_counter()
        bank = SoundBank.load(folder, rate)
        load_times.append((time.perf_counter() - started) * 1000.0)
    sample = bank.choose("regular") if bank is not None else None
    shift_times: list[float] = []
    if sample is not None:
        for _ in range(iterations * 4):
            started = time.perf_counter()
            _pitch_shift(sample, 1.0 + pitch_variation)
            shift_times.append((time.perf_counter() - started) * 1000.0)
    return {
        "pack": folder.name,
        "rate": rate,
        "iterations": iterations,
        "load_ms": _stats(load_times),
        "pitch_shift_ms": _stats(shift_times),
        "samples": len(bank.samples) if bank else 0,
        "estimated_bytes": bank.estimated_bytes if bank else 0,
        "categories": sorted(bank.samples) if bank else [],
    }


def benchmark_engine(
    engine: AudioEngine,
    *,
    seconds: float = 3.0,
    play: Callable[[], None] | None = None,
    interval: float = 0.05,
) -> dict[str, Any]:
    """Run the engine briefly and report stream latency and underruns."""
    seconds = max(0.5, min(30.0, float(seconds)))
    before = engine.describe()
    started = time.monotonic()
    hits = 0
    while time.monotonic() - started < seconds:
        if play is not None:
            play()
        hits += 1
        time.sleep(max(0.005, min(0.5, interval)))
    after = engine.describe()
    elapsed = max(0.001, time.monotonic() - started)
    return {
        "seconds": round(elapsed, 2),
        "hits": hits,
        "device": after.get("device"),
        "sample_rate": after.get("sample_rate"),
        "latency_ms": after.get("latency_ms"),
        "blocksize": after.get("blocksize"),
        "stream_active": after.get("stream_active"),
        "callback_underflows": int(after.get("callback_underflows", 0))
        - int(before.get("callback_underflows", 0)),
        "callback_overflows": int(after.get("callback_overflows", 0))
        - int(before.get("callback_overflows", 0)),
        "callback_errors": int(after.get("callback_errors", 0))
        - int(before.get("callback_errors", 0)),
        "device_changes": int(after.get("device_changes", 0))
        - int(before.get("device_changes", 0)),
    }


def benchmark_report(pack: dict[str, Any], live: dict[str, Any] | None = None) -> str:
    lines = [
        f"Pack: {pack.get('pack')}",
        f"Decoded bank: {pack.get('samples')} samples at {pack.get('rate')} Hz",
        f"Load: {pack.get('load_ms', {}).get('avg', 0):.1f} ms average "
        f"(max {pack.get('load_ms', {}).get('max', 0):.1f} ms)",
        f"Pitch shift: {pack.get('pitch_shift_ms', {}).get('avg', 0):.2f} ms average",
    ]
    if live:
        lines.extend(
            [
                f"Device: {live.get('device')}",
                f"Latency: {live.get('latency_ms')} ms",
                f"Hits: {live.get('hits')} in {live.get('seconds')} s",
                f"Underruns: {live.get('callback_underflows')}",
                f"Overflows: {live.get('callback_overflows')}",
                f"Callback errors: {live.get('callback_errors')}",
            ]
        )
    return "\n".join(lines)


def _stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"avg": 0.0, "min": 0.0, "max": 0.0}
    return {
        "avg": sum(values) / len(values),
        "min": min(values),
        "max": max(values),
    }


def write_benchmark(path: Path, report: dict[str, Any]) -> None:
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
