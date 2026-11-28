"""Scaffold a new native sound pack folder."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .packs import AUDIO_EXTENSIONS, _sanitize_id

README_TEMPLATE = """# {name}

Created by MechKeys on {date}.

Drop WAV/FLAC/OGG/Opus/MP3 files into this folder, then add them to
`pack.json` or use the standard file names:

- `KeyA.wav`, `KeyB.wav`, ... for individual keys
- `Space.wav`, `Enter.wav`, `Backspace.wav`, `Tab.wav`
- `ShiftLeft.wav`, `ControlLeft.wav`, `AltLeft.wav`, `MetaLeft.wav`
- `ArrowUp.wav`, `ArrowDown.wav`, `ArrowLeft.wav`, `ArrowRight.wav`
- `F1.wav` .. `F24.wav`
- `mouse_left.wav`, `mouse_right.wav`, `mouse_middle.wav`,
  `mouse_side.wav`, `mouse_wheel_up.wav`, `mouse_wheel_down.wav`
- `regular.wav` or `a.wav` .. `f.wav` for generic typing variations

The complete manifest reference is in PACK_SCHEMA.md. Test the result with:

    mechkeys --validate-pack "{folder}"
"""


def _default_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    # Keep non-Latin names distinct instead of collapsing them to "my-pack".
    return _sanitize_id(slug or name or "my-pack")


def create_pack_scaffold(
    folder: Path | str,
    *,
    name: str,
    pack_id: str = "",
    author: str = "",
    license: str = "",
    brand: str = "Custom",
    description: str = "",
    force: bool = False,
) -> Path:
    """Create a minimal pack folder and ``pack.json``.

    Raises ``FileExistsError`` when the destination already contains files and
    ``force`` is not set. No audio is generated; the user drops samples in.
    """
    folder = Path(folder).expanduser()
    cleaned_name = (name or "").strip()
    if not cleaned_name:
        raise ValueError("A pack name is required")
    if folder.exists():
        try:
            non_empty = any(folder.iterdir())
        except OSError as exc:
            raise OSError(f"Could not inspect {folder}: {exc}") from exc
        if non_empty and not force:
            raise FileExistsError(f"{folder} is not empty")
    else:
        folder.mkdir(parents=True)

    clean_id = _sanitize_id(pack_id.strip()) if pack_id.strip() else _default_id(cleaned_name)
    if not clean_id:
        clean_id = _default_id(cleaned_name)
    manifest: dict[str, Any] = {
        "schema": 1,
        "id": clean_id,
        "name": cleaned_name[:120],
        "brand": (brand or "Custom").strip()[:80],
        "switch": "",
        "type": "",
        "description": (description or "").strip()[:500],
        "author": (author or "").strip()[:120],
        "license": (license or "").strip()[:80],
        "source": "",
        "version": "1.0.0",
        "normalize": "pack",
        "gain": 1.0,
        "pitch_variation": 0.03,
        "sounds": {},
    }
    target = folder / "pack.json"
    existing: dict[str, Any] = {}
    if target.is_file() and force:
        try:
            loaded = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}
    existing.update(
        {
            key: value
            for key, value in manifest.items()
            if key != "sounds"
            and not (
                key in {"normalize", "gain", "pitch_variation"}
                and key in existing
            )
        }
    )
    if not existing.get("sounds"):
        existing["sounds"] = {}
    target.write_text(
        json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    readme = folder / "README.md"
    if not readme.exists():
        readme.write_text(
            README_TEMPLATE.format(
                name=cleaned_name,
                date=datetime.now(timezone.utc).date().isoformat(),
                folder=folder,
            ),
            encoding="utf-8",
        )

    audio_files = [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.casefold() in AUDIO_EXTENSIONS
    ]
    if not audio_files:
        (folder / "PUT-AUDIO-FILES-HERE.txt").write_text(
            "Add WAV, FLAC, OGG/Opus or MP3 samples, then run:\n"
            f'  mechkeys --validate-pack "{folder}"\n',
            encoding="utf-8",
        )
    return folder
