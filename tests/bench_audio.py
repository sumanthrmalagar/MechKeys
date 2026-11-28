"""Manual audio benchmark (not collected by unittest discover).

Run on a real machine to compare pack load and DSP cost:

    .venv\\Scripts\\python.exe tests\\bench_audio.py [PACK_ID]
"""

from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.audio import SoundBank, SoundBankCache, _pitch_shift  # noqa: E402
from mechkeys.packs import PackLibrary  # noqa: E402


def main() -> int:
    library = PackLibrary(ROOT)
    library.scan()
    pack = library.find(sys.argv[1]) if len(sys.argv) > 1 else library.default()
    if pack is None:
        print("No usable pack found.")
        return 1

    cache = SoundBankCache()
    loads = []
    for _ in range(2):
        start = time.perf_counter()
        bank = SoundBank.load(pack.folder, 48000, pack, cache=cache)
        loads.append((time.perf_counter() - start) * 1000.0)
    sample = bank.choose_regular()
    if sample is None:
        print("Pack has no regular samples.")
        return 1

    shifts = []
    for _ in range(50):
        start = time.perf_counter()
        _pitch_shift(sample, 1.03)
        shifts.append((time.perf_counter() - start) * 1000.0)

    print(f"Pack: {pack.name} ({pack.id})")
    print(f"Samples: {pack.sample_count}")
    print(f"First load: {loads[0]:.1f} ms; second load: {loads[1]:.1f} ms")
    print(
        "Pitch shift: "
        f"median {statistics.median(shifts):.2f} ms, "
        f"p95 {sorted(shifts)[int(len(shifts) * 0.95)]:.2f} ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
