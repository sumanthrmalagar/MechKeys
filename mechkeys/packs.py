"""Sound pack discovery and metadata.

A pack is a folder containing audio files plus an optional ``pack.json`` or a
thock-style ``config.json``.  The loader in :mod:`mechkeys.audio` turns the
metadata into playable samples.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path, PurePosixPath
from typing import Any

from .config import Config, resolve_sounds_dir
from .utils import base_dir, data_dir

log = logging.getLogger(__name__)

DEFAULT_PACK_ID = "cherry-mx-blue"
LEGACY_PACK_ID = "classic"
PACK_SCHEMA = 1
SCAN_CACHE_VERSION = 2
MAX_MANIFEST_BYTES = 1 * 1024 * 1024
MAX_SCAN_CACHE_BYTES = 16 * 1024 * 1024
MAX_NAME_CHARS = 120
MAX_TEXT_CHARS = 2000

AUDIO_EXTENSIONS = {".wav", ".wave", ".ogg", ".oga", ".opus", ".mp3", ".flac"}

# Sound categories understood by hook.py / audio.py.
CATEGORY_NAMES = {
    "regular",
    "default",
    "space",
    "enter",
    "backspace",
    "tab",
    "delete",
    "shift",
    "ctrl",
    "alt",
    "win",
    "esc",
    "arrow",
    "nav",
    "lock",
    "function",
    "print_screen",
    "pause",
    "menu",
    "media",
    "numpad",
    "mouse_left",
    "mouse_right",
    "mouse_middle",
    "mouse_side",
    "mouse_wheel_up",
    "mouse_wheel_down",
}

# W3C KeyboardEvent.code names used by community V2/V1 and modern packs.
_LETTER_KEYS = [f"Key{chr(ord('A') + i)}" for i in range(26)]
_DIGIT_KEYS = [f"Digit{i}" for i in range(10)]
_NUMPAD_KEYS = [f"Numpad{i}" for i in range(10)]
_FUNCTION_KEYS = [f"F{i}" for i in range(1, 25)]
_ARROW_KEYS = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"]
_NAV_KEYS = ["Home", "End", "PageUp", "PageDown", "Insert"]
_LOCK_KEYS = ["CapsLock", "NumLock", "ScrollLock"]
_MEDIA_KEYS = [
    "AudioVolumeMute",
    "AudioVolumeDown",
    "AudioVolumeUp",
    "MediaPlayPause",
    "MediaStop",
    "MediaTrackNext",
    "MediaTrackPrevious",
    "BrowserBack",
    "BrowserForward",
    "BrowserRefresh",
    "BrowserStop",
    "BrowserSearch",
    "BrowserFavorites",
    "BrowserHome",
    "LaunchMail",
    "LaunchMediaPlayer",
    "LaunchApp1",
    "LaunchApp2",
]

W3C_KEY_NAMES = set(
    _LETTER_KEYS
    + _DIGIT_KEYS
    + _NUMPAD_KEYS
    + _FUNCTION_KEYS
    + _ARROW_KEYS
    + _NAV_KEYS
    + _LOCK_KEYS
    + _MEDIA_KEYS
    + [
        "Space",
        "Enter",
        "NumpadEnter",
        "Backspace",
        "Tab",
        "Delete",
        "Escape",
        "PrintScreen",
        "Pause",
        "ContextMenu",
        "ShiftLeft",
        "ShiftRight",
        "ControlLeft",
        "ControlRight",
        "AltLeft",
        "AltRight",
        "MetaLeft",
        "MetaRight",
        "Semicolon",
        "Equal",
        "Comma",
        "Minus",
        "Period",
        "Slash",
        "Backquote",
        "BracketLeft",
        "Backslash",
        "BracketRight",
        "Quote",
        "IntlBackslash",
        "IntlRo",
        "IntlYen",
        "NumpadAdd",
        "NumpadSubtract",
        "NumpadMultiply",
        "NumpadDivide",
        "NumpadDecimal",
    ]
)

# Specific W3C keys that make up each fallback category.
CATEGORY_KEY_GROUPS = {
    "space": ["Space"],
    "enter": ["Enter", "NumpadEnter"],
    "backspace": ["Backspace"],
    "tab": ["Tab"],
    "delete": ["Delete"],
    "shift": ["ShiftLeft", "ShiftRight"],
    "ctrl": ["ControlLeft", "ControlRight"],
    "alt": ["AltLeft", "AltRight"],
    "win": ["MetaLeft", "MetaRight"],
    "esc": ["Escape"],
    "arrow": _ARROW_KEYS,
    "nav": _NAV_KEYS,
    "lock": _LOCK_KEYS,
    "function": _FUNCTION_KEYS,
    "print_screen": ["PrintScreen"],
    "pause": ["Pause"],
    "menu": ["ContextMenu"],
    "media": _MEDIA_KEYS,
    "numpad": _NUMPAD_KEYS
    + [
        "NumpadAdd",
        "NumpadSubtract",
        "NumpadMultiply",
        "NumpadDivide",
        "NumpadDecimal",
        "NumpadEnter",
    ],
}

# Letter/digit/punctuation keys that make up the regular pool.
REGULAR_KEY_NAMES = set(
    _LETTER_KEYS
    + _DIGIT_KEYS
    + [
        "Semicolon",
        "Equal",
        "Comma",
        "Minus",
        "Period",
        "Slash",
        "Backquote",
        "BracketLeft",
        "Backslash",
        "BracketRight",
        "Quote",
        "IntlBackslash",
        "IntlRo",
        "IntlYen",
    ]
)

# Common filename aliases found in community packs.
_CANONICAL_ALIASES = {
    "space": "Space",
    "space1": "Space",
    "space2": "Space",
    "enter": "Enter",
    "ent": "Enter",
    "return": "Enter",
    "numpadenter": "NumpadEnter",
    "backspace": "Backspace",
    "back": "Backspace",
    "tab": "Tab",
    "delete": "Delete",
    "del": "Delete",
    "escape": "Escape",
    "esc": "Escape",
    "capslock": "CapsLock",
    "caps": "CapsLock",
    "numlock": "NumLock",
    "num": "NumLock",
    "scrolllock": "ScrollLock",
    "mouseleft": "mouse_left",
    "mouseright": "mouse_right",
    "mousemiddle": "mouse_middle",
    "mouseside": "mouse_side",
    "mousewheelup": "mouse_wheel_up",
    "mousewheeldown": "mouse_wheel_down",
    "printscreen": "PrintScreen",
    "pause": "Pause",
    "contextmenu": "ContextMenu",
    "menu": "ContextMenu",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "arrowup": "ArrowUp",
    "arrowdown": "ArrowDown",
    "arrowleft": "ArrowLeft",
    "arrowright": "ArrowRight",
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "shift": "ShiftLeft",
    "shiftleft": "ShiftLeft",
    "shift_l": "ShiftLeft",
    "rshift": "ShiftRight",
    "shiftright": "ShiftRight",
    "shift_r": "ShiftRight",
    "ctrl": "ControlLeft",
    "control": "ControlLeft",
    "controlleft": "ControlLeft",
    "ctrl_l": "ControlLeft",
    "rctrl": "ControlRight",
    "controlright": "ControlRight",
    "ctrl_r": "ControlRight",
    "alt": "AltLeft",
    "altleft": "AltLeft",
    "alt_l": "AltLeft",
    "ralt": "AltRight",
    "altright": "AltRight",
    "alt_r": "AltRight",
    "win": "MetaLeft",
    "meta": "MetaLeft",
    "metaleft": "MetaLeft",
    "meta_l": "MetaLeft",
    "rwin": "MetaRight",
    "metaright": "MetaRight",
    "meta_r": "MetaRight",
    "semicolon": "Semicolon",
    "equal": "Equal",
    "comma": "Comma",
    "minus": "Minus",
    "period": "Period",
    "slash": "Slash",
    "backquote": "Backquote",
    "bracketleft": "BracketLeft",
    "backslash": "Backslash",
    "bracketright": "BracketRight",
    "quote": "Quote",
    "intlbackslash": "IntlBackslash",
    "intlro": "IntlRo",
    "intlyen": "IntlYen",
    "numpadadd": "NumpadAdd",
    "numpadsubtract": "NumpadSubtract",
    "numpadmultiply": "NumpadMultiply",
    "numpaddivide": "NumpadDivide",
    "numpaddecimal": "NumpadDecimal",
}

# Filenames are compacted before lookup (spaces, underscores and dashes are
# removed), so alias entries that contain separators would otherwise never
# match. Index them by the same compact form.
_COMPACT_ALIASES = {
    re.sub(r"[\s_-]+", "", name.casefold()): value
    for name, value in _CANONICAL_ALIASES.items()
}


def _sanitize_id(value: str) -> str:
    raw = str(value or "").strip().lower()
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw)
    cleaned = cleaned.strip("-_")
    if not cleaned:
        if raw:
            # Non-Latin names (or names made only of punctuation) would all
            # collapse to "pack" and collide in the library. Keep them distinct
            # with a stable short digest.
            digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()
            cleaned = f"pack-{digest[:8]}"
        else:
            cleaned = "pack"
    return cleaned[:64]


def _canonical_key_name(stem: str) -> str | None:
    """Map a WAV filename stem to a W3C key name or category name."""
    raw = stem.strip()
    lowered = raw.casefold()
    compact = re.sub(r"[\s_-]+", "", lowered)

    if compact in _COMPACT_ALIASES:
        return _COMPACT_ALIASES[compact]
    if compact in CATEGORY_NAMES:
        return compact
    if compact.startswith("regular") and compact[7:].isdigit():
        # PACK_SCHEMA documents regular1.wav, regular2.wav, ... as regular
        # pool variations. Without this they were only used by the
        # all-files fallback when a pack had no per-key samples at all.
        return "regular"
    if compact.startswith("key") and len(compact) == 4:
        letter = compact[-1].upper()
        if "A" <= letter <= "Z":
            return f"Key{letter}"
    if compact.startswith("digit") and len(compact) == 6:
        digit = compact[-1]
        if digit.isdigit():
            return f"Digit{digit}"
    if compact.startswith("numpad") and len(compact) == 7:
        digit = compact[-1]
        if digit.isdigit():
            return f"Numpad{digit}"
    if compact.startswith("f") and compact[1:].isdigit():
        number = int(compact[1:])
        if 1 <= number <= 24:
            return f"F{number}"
    if compact.startswith("audiovolume"):
        return {
            "audiovolumemute": "AudioVolumeMute",
            "audiovolumedown": "AudioVolumeDown",
            "audiovolumeup": "AudioVolumeUp",
        }.get(compact)
    if compact.startswith("media"):
        return {
            "mediaplaypause": "MediaPlayPause",
            "mediastop": "MediaStop",
            "mediatracknext": "MediaTrackNext",
            "mediatrackprevious": "MediaTrackPrevious",
        }.get(compact)
    if compact.startswith("browser"):
        return {
            "browserback": "BrowserBack",
            "browserforward": "BrowserForward",
            "browserrefresh": "BrowserRefresh",
            "browserstop": "BrowserStop",
            "browsersearch": "BrowserSearch",
            "browserfavorites": "BrowserFavorites",
            "browserhome": "BrowserHome",
        }.get(compact)
    return None


def _as_string(value: Any, default: str = "", limit: int = 4000) -> str:
    if isinstance(value, str):
        # Pack metadata is displayed in Tk and printed by the CLI. Strip C0/C1
        # controls so a manifest cannot inject terminal escapes or fake lines.
        cleaned = re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", value).strip()
        return cleaned[:limit]
    return default


def _is_link(path: Path) -> bool:
    """Return True for symlinks and Windows reparse points."""
    try:
        if path.is_symlink():
            return True
        result = path.lstat()
    except OSError:
        return False
    return bool(getattr(result, "st_file_attributes", 0) & 0x400)


def _as_number(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _string_list(value: Any) -> list[str]:
    """Return the string items of a manifest value; ignore malformed input."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _normalize_sound_value(value: Any) -> dict[str, list[str]]:
    """Normalize a sound entry to {'down': [...], 'up': [...]}."""
    if isinstance(value, str):
        return {"down": [value], "up": []}
    if isinstance(value, (list, tuple)):
        return {"down": _string_list(value), "up": []}
    if isinstance(value, dict):
        return {
            "down": _string_list(value.get("down", value.get("press", []))),
            "up": _string_list(value.get("up", value.get("release", []))),
        }
    return {"down": [], "up": []}


def _normalize_sounds(raw: Any) -> dict[str, dict[str, list[str]]]:
    if not isinstance(raw, dict):
        return {}
    result: dict[str, dict[str, list[str]]] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        entry = _normalize_sound_value(value)
        if entry["down"] or entry["up"]:
            result[key] = entry
    return result


def _resolve_audio_paths(
    folder: Path, sounds: dict[str, dict[str, list[str]]]
) -> tuple[dict[str, dict[str, list[str]]], list[str]]:
    """Keep only existing, relative audio files. Returns (sounds, warnings)."""
    warnings: list[str] = []
    resolved: dict[str, dict[str, list[str]]] = {}
    for key, entry in sounds.items():
        clean: dict[str, list[str]] = {"down": [], "up": []}
        for direction in ("down", "up"):
            seen: set[str] = set()
            for raw_path in entry.get(direction, []):
                # Accept both separators so a pack authored on Windows keeps
                # working when the same folder is used on Linux.
                path = Path(str(raw_path).replace("\\", "/"))
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or path.drive
                    or any(":" in part for part in path.parts)
                ):
                    warnings.append(f"{key}: ignored unsafe path {raw_path!r}")
                    continue
                candidate = folder / path
                if _is_link(candidate):
                    warnings.append(f"{key}: ignored symlink {raw_path!r}")
                    continue
                if not candidate.is_file():
                    warnings.append(f"{key}: missing file {raw_path!r}")
                    continue
                resolved_candidate = candidate.resolve()
                try:
                    resolved_candidate.relative_to(folder.resolve())
                except ValueError:
                    warnings.append(f"{key}: ignored escaping path {raw_path!r}")
                    continue
                relative = candidate.relative_to(folder).as_posix()
                if relative in seen:
                    continue
                seen.add(relative)
                clean[direction].append(relative)
        if clean["down"] or clean["up"]:
            resolved[key] = clean
    return resolved, warnings


def _infer_sounds(folder: Path) -> dict[str, dict[str, list[str]]]:
    """Infer sounds from W3C/category filenames in a pack folder."""
    specific: dict[str, list[str]] = {}
    categories: dict[str, list[str]] = {}
    regular_variations: list[str] = []
    all_files: list[str] = []

    folder = Path(folder)
    files: list[Path] = []
    for current, dirnames, filenames in os.walk(folder, followlinks=False):
        dirnames[:] = sorted(
            name for name in dirnames if not name.startswith(".")
        )
        current_path = Path(current)
        for name in sorted(filenames):
            path = current_path / name
            if path.suffix.casefold() in AUDIO_EXTENSIONS and not _is_link(path):
                files.append(path)
    files.sort(key=lambda path: path.relative_to(folder).as_posix().casefold())
    for path in files:
        relative = path.relative_to(folder).as_posix()
        all_files.append(relative)
        stem = path.stem
        canonical = _canonical_key_name(stem)
        if canonical in CATEGORY_NAMES:
            categories.setdefault(canonical, []).append(relative)
        elif canonical in W3C_KEY_NAMES:
            specific.setdefault(canonical, []).append(relative)
        elif len(stem) == 1 and stem.isalpha():
            # Legacy a-f style variations.
            regular_variations.append(relative)
        elif stem.isdigit():
            # Numeric packs are usually generic variations.
            regular_variations.append(relative)

    sounds: dict[str, dict[str, list[str]]] = {}
    for key, paths in specific.items():
        sounds[key] = {"down": paths, "up": []}
    for key, paths in categories.items():
        sounds[key] = {"down": paths, "up": []}

    # Build category fallbacks from specific keys when the category has no
    # explicit files.
    for category, keys in CATEGORY_KEY_GROUPS.items():
        if category in sounds:
            continue
        category_paths: list[str] = []
        for key in keys:
            category_paths.extend(specific.get(key, []))
        if category_paths:
            sounds[category] = {"down": category_paths, "up": []}

    regular: list[str] = []
    for path in list(regular_variations) + list(categories.pop("regular", [])):
        if path not in regular:
            regular.append(path)
    for key in REGULAR_KEY_NAMES:
        for path in specific.get(key, []):
            if path not in regular:
                regular.append(path)
    if regular:
        sounds["regular"] = {"down": regular, "up": []}
    elif specific:
        # No obvious regular keys: use every specific key as a variation.
        regular = [path for paths in specific.values() for path in paths]
        if regular:
            sounds["regular"] = {"down": regular, "up": []}
    elif all_files:
        sounds["regular"] = {"down": all_files, "up": []}

    return sounds


def pack_fingerprint(folder: Path) -> str:
    """Cheap content fingerprint used by the decoded-bank cache.

    Includes file names, sizes and mtimes so editing a manifest or replacing a
    WAV invalidates the cache without decoding the audio first.

    ``os.scandir`` entries carry the size/mtime from the directory read on
    Windows, so walking the tree this way avoids a separate ``stat`` syscall
    per file (a pack switch hits this path even when the decoded bank is
    cached).
    """
    folder = Path(folder)
    digest = hashlib.sha256()
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                    continue
                if not entry.is_file():
                    continue
                stat = entry.stat()
                relative = Path(entry.path).relative_to(folder).as_posix()
            except (OSError, ValueError):
                continue
            digest.update(relative.encode("utf-8", errors="replace"))
            digest.update(b"\0")
            digest.update(str(stat.st_size).encode("ascii"))
            digest.update(b"\0")
            digest.update(str(stat.st_mtime_ns).encode("ascii"))
            digest.update(b"\0")
    return digest.hexdigest()


def folder_size(folder: Path) -> int:
    try:
        return sum(
            path.stat().st_size
            for path in Path(folder).rglob("*")
            if path.is_file()
        )
    except OSError:
        return 0


def scan_signature(folder: Path) -> list[list[Any]]:
    """Cheap fingerprint of a pack's directory layout and manifests.

    The cache deliberately avoids stat-ing every audio file: walking the
    directory names plus the manifest metadata is enough to notice added,
    removed or replaced files in the common case. An in-place edit of an audio
    file is handled by an explicit "Reload sound packs" (force rescan).
    """
    folder = Path(folder)
    entries: list[list[Any]] = []
    try:
        for current, dirnames, filenames in os.walk(folder):
            dirnames[:] = sorted(
                name for name in dirnames if not name.startswith(".")
            )
            current_path = Path(current)
            try:
                relative = current_path.relative_to(folder).as_posix()
            except ValueError:
                relative = current_path.name
            try:
                mtime = current_path.stat().st_mtime_ns
            except OSError:
                mtime = 0
            entries.append([relative or ".", mtime, sorted(filenames)])
    except OSError:
        return []
    manifests: list[list[Any]] = []
    for name in ("pack.json", "config.json"):
        try:
            stat = (folder / name).stat()
            manifests.append([name, stat.st_mtime_ns, stat.st_size])
        except OSError:
            manifests.append([name, 0, 0])
    entries.append(["@manifests", manifests])
    return entries


def _pack_to_cache(info: PackInfo) -> dict[str, Any]:
    data = asdict(info)
    data["folder"] = str(info.folder)
    return data


def _cached_sounds_safe(sounds: Any) -> bool:
    """Reject cached audio paths that could escape the pack folder."""
    if not isinstance(sounds, dict):
        return False
    for entry in sounds.values():
        if not isinstance(entry, dict):
            return False
        for direction in ("down", "up"):
            values = entry.get(direction, [])
            if not isinstance(values, list):
                return False
            for raw in values:
                if not isinstance(raw, str):
                    return False
                relative = PurePosixPath(raw.replace("\\", "/"))
                if (
                    not relative.parts
                    or relative.is_absolute()
                    or relative.drive
                    or ".." in relative.parts
                    or any(":" in part for part in relative.parts)
                ):
                    return False
    return True


def _pack_from_cache(
    data: Any, source_folder: Path, bundled: bool
) -> PackInfo | None:
    if not isinstance(data, dict):
        return None
    # Never trust a cache-provided folder. The cache is keyed by the folder
    # being scanned; using anything else would let a tampered cache point the
    # library at an unrelated directory.
    folder = Path(source_folder)
    if not folder.is_dir():
        return None
    known = {item.name for item in fields(PackInfo)}
    values = {key: value for key, value in data.items() if key in known}
    values["folder"] = folder
    values["bundled"] = bool(bundled)
    if not isinstance(values.get("warnings"), list):
        values["warnings"] = []
    if not _cached_sounds_safe(values.get("sounds")):
        return None
    if not isinstance(values.get("id"), str) or not values["id"]:
        return None
    if not isinstance(values.get("name"), str) or not values["name"]:
        return None
    try:
        info = PackInfo(**values)
    except (TypeError, ValueError):
        return None
    # Cache entries are serialized JSON; repair the few typed containers that
    # may come back as lists instead of tuples.
    info.warnings = [str(item) for item in info.warnings]
    return info


def read_pack_manifest(folder: Path) -> dict[str, Any]:
    path = Path(folder) / "pack.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def update_pack_metadata(folder: Path, updates: dict[str, Any]) -> Path:
    """Create or update ``pack.json`` for a user pack.

    Unknown keys are preserved; ``sounds`` is never rewritten by the editor.
    The caller is responsible for checking that the folder is a user pack.
    """
    folder = Path(folder)
    if not folder.is_dir():
        raise OSError(f"Pack folder not found: {folder}")
    path = folder / "pack.json"
    data = read_pack_manifest(folder)
    data.setdefault("schema", PACK_SCHEMA)
    if not _as_string(data.get("id")):
        # Creating pack.json for a config.json-only pack must not change the
        # pack's identity: favorites, recents and config.sound_pack refer to
        # the id that the library already reported.
        existing_id = ""
        try:
            raw_config = json.loads(
                (folder / "config.json").read_text(encoding="utf-8-sig")
            )
        except (OSError, UnicodeError, json.JSONDecodeError):
            raw_config = {}
        if isinstance(raw_config, dict):
            existing_id = _as_string(raw_config.get("id"))
            raw_metadata = raw_config.get("metadata")
            if not existing_id and isinstance(raw_metadata, dict):
                existing_id = _as_string(raw_metadata.get("id"))
        data["id"] = _sanitize_id(existing_id or folder.name)

    text_fields = (
        "name",
        "brand",
        "switch",
        "type",
        "description",
        "author",
        "license",
        "license_url",
        "source",
        "attribution",
        "copyright",
        "version",
    )
    for key in text_fields:
        if key in updates:
            value = updates[key]
            data[key] = _as_string(value, limit=2000)

    if "normalize" in updates:
        mode = str(updates["normalize"]).strip().casefold()
        data["normalize"] = mode if mode in {"pack", "peak", "loudness", "none"} else "pack"
    if "gain" in updates:
        try:
            data["gain"] = min(4.0, max(0.0, float(updates["gain"])))
        except (TypeError, ValueError):
            data["gain"] = 1.0
    if "pitch_variation" in updates:
        try:
            data["pitch_variation"] = min(
                0.15, max(0.0, float(updates["pitch_variation"]))
            )
        except (TypeError, ValueError):
            data.pop("pitch_variation", None)

    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return path


def remove_pack_to_trash(folder: Path, trash_root: Path | None = None) -> Path:
    """Move a user pack folder into MechKeys' trash instead of deleting it."""
    folder = Path(folder)
    if not folder.is_dir():
        raise OSError(f"Pack folder not found: {folder}")
    root = Path(trash_root) if trash_root else data_dir(create=True) / "trash" / "packs"
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    destination = root / f"{stamp}-{folder.name}"
    counter = 1
    while destination.exists():
        destination = root / f"{stamp}-{counter}-{folder.name}"
        counter += 1
    try:
        shutil.move(str(folder), str(destination))
    except OSError:
        shutil.copytree(folder, destination)
        shutil.rmtree(folder)
    log.info("Moved pack %s to trash at %s", folder, destination)
    return destination


@dataclass
class PackInfo:
    id: str
    name: str
    folder: Path
    bundled: bool = False
    brand: str = ""
    switch: str = ""
    type: str = ""
    description: str = ""
    author: str = ""
    license: str = ""
    license_url: str = ""
    source: str = ""
    attribution: str = ""
    copyright: str = ""
    verified: bool = False
    provenance: str = ""
    verification_note: str = ""
    version: str = "1.0.0"
    normalize: str = "pack"
    gain: float = 1.0
    pitch_variation: float | None = None
    sounds: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    sample_count: int = 0
    supports_key_up: bool = False
    size_bytes: int = 0
    converted_from: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.name or self.id

    @property
    def brand_label(self) -> str:
        return self.brand or "Other"

    def __post_init__(self) -> None:
        if not self.sounds:
            return
        paths: set[str] = set()
        has_up = False
        for entry in self.sounds.values():
            paths.update(entry.get("down", []))
            paths.update(entry.get("up", []))
            if entry.get("up"):
                has_up = True
        self.sample_count = len(paths)
        self.supports_key_up = self.supports_key_up or has_up


def pack_display_label(pack: "PackInfo") -> str:
    """Human label used by the tray and Settings (no uniqueness guarantee)."""
    status = "" if pack.verified else "  [unverified]"
    return f"{pack.brand or 'Other'} - {pack.name}{status}"


def pack_choice_labels(packs: list["PackInfo"]) -> list[tuple[str, str]]:
    """Return ``(pack_id, label)`` pairs for a combobox.

    Two packs can legitimately share a brand and name. Appending the id only
    when labels collide keeps the common case readable while ensuring a
    selection always identifies exactly one pack.
    """
    items = list(packs)
    labels = [pack_display_label(pack) for pack in items]
    counts: dict[str, int] = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    result = [
        (
            pack.id,
            label if counts[label] == 1 else f"{label}  [{pack.id}]",
        )
        for pack, label in zip(items, labels)
    ]
    # A crafted pack name can equal another pack's already-disambiguated label.
    # Do a second pass so every final label is unique.
    final_counts: dict[str, int] = {}
    for _, label in result:
        final_counts[label] = final_counts.get(label, 0) + 1
    return [
        (pack_id, label if final_counts[label] == 1 else f"{label}  [{pack_id}]")
        for pack_id, label in result
    ]


class PackLibrary:
    """Discovers bundled and user sound packs."""

    def __init__(
        self,
        base: Path | None = None,
        user_dir: Path | None = None,
        cache_path: Path | None = None,
    ):
        self.base = Path(base) if base else base_dir()
        self.bundled_dir = self.base / "sounds" / "packs"
        self.user_dir = Path(user_dir) if user_dir else data_dir(create=True) / "packs"
        self.cache_path = (
            Path(cache_path)
            if cache_path is not None
            else self.user_dir.parent / "pack-scan-cache.json"
        )
        self.packs: list[PackInfo] = []
        self.errors: list[str] = []
        self._scan_lock = threading.RLock()

    # ------------------------------------------------------------------ cache
    def _cache_roots(self) -> list[str]:
        return [str(self.bundled_dir.resolve()), str(self.user_dir.resolve())]

    def _load_scan_cache(self) -> dict[str, Any]:
        try:
            if self.cache_path.is_symlink():
                return {}
            if self.cache_path.stat().st_size > MAX_SCAN_CACHE_BYTES:
                return {}
            raw = json.loads(self.cache_path.read_text(encoding="utf-8-sig"))
        except (
            OSError,
            json.JSONDecodeError,
            UnicodeError,
            RecursionError,
            ValueError,
        ):
            return {}
        if not isinstance(raw, dict):
            return {}
        if raw.get("version") != SCAN_CACHE_VERSION:
            return {}
        if raw.get("roots") != self._cache_roots():
            return {}
        packs = raw.get("packs")
        return packs if isinstance(packs, dict) else {}

    def _save_scan_cache(self, packs: dict[str, Any]) -> None:
        payload = {
            "version": SCAN_CACHE_VERSION,
            "roots": self._cache_roots(),
            "packs": packs,
        }
        temp: Path | None = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=self.cache_path.name + ".",
                suffix=".tmp",
                dir=self.cache_path.parent,
            )
            temp = Path(temp_name)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.cache_path)
        except OSError:
            log.debug("Could not write pack scan cache", exc_info=True)
        finally:
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def clear_scan_cache(self) -> None:
        with self._scan_lock:
            try:
                self.cache_path.unlink(missing_ok=True)
            except OSError:
                pass

    # ------------------------------------------------------------------ scan
    def scan(self, force: bool = False) -> list[PackInfo]:
        with self._scan_lock:
            return self._scan(force)

    def _scan(self, force: bool = False) -> list[PackInfo]:
        # Do not publish an empty list while a slow conversion is running:
        # readers (tray menu, control commands, settings) keep using the last
        # complete snapshot until the new one is ready.
        self.errors = []
        found: dict[str, PackInfo] = {}
        previous_cache = {} if force else self._load_scan_cache()
        next_cache: dict[str, Any] = {}

        if self.user_dir.is_dir():
            try:
                # Restore a pack hidden by a crash during a replacement before
                # deciding which folders exist.
                from .importer import recover_interrupted_imports

                self.errors.extend(recover_interrupted_imports(self.user_dir))
            except Exception:
                log.exception("Could not recover interrupted pack imports")

        for root, bundled in ((self.bundled_dir, True), (self.user_dir, False)):
            if not root.is_dir():
                continue
            validator = None
            validation_error = ()
            if not bundled:
                # Dropped/imported folders obey the same hard limits as ZIPs.
                from .importer import PackImportError, _validate_folder_source

                validator = _validate_folder_source
                validation_error = (PackImportError,)
            try:
                folders = sorted(
                    root.iterdir(), key=lambda item: item.name.casefold()
                )
            except OSError as exc:
                # A pack root can disappear or lose permissions while running.
                self.errors.append(f"{root}: {exc}")
                log.warning("Could not list pack folder %s: %s", root, exc)
                continue
            for folder in folders:
                if not folder.is_dir() or folder.name.startswith((".", "_")):
                    continue
                if validator is not None:
                    try:
                        validator(folder)
                    except validation_error as exc:
                        self.errors.append(f"{folder.name}: {exc}")
                        log.warning(
                            "Skipping unsafe pack folder %s: %s", folder, exc
                        )
                        continue
                key = str(folder)
                signature = scan_signature(folder)
                cached = previous_cache.get(key)
                info = None
                if (
                    isinstance(cached, dict)
                    and cached.get("signature") == signature
                ):
                    try:
                        info = _pack_from_cache(
                            cached.get("pack"), folder, bundled
                        )
                    except Exception:
                        # A hand-edited or truncated cache must not take down
                        # the library; re-read the pack from disk below.
                        log.debug(
                            "Ignoring unusable scan cache entry for %s",
                            folder,
                            exc_info=True,
                        )
                        info = None
                try:
                    if info is None:
                        info = self._read_pack(folder, bundled)
                except Exception as exc:
                    # One malformed pack must not take down startup or the CLI.
                    self.errors.append(f"{folder.name}: {exc}")
                    log.exception("Could not read pack %s", folder)
                    continue
                if info is None:
                    continue
                next_cache[key] = {
                    "signature": signature,
                    "pack": _pack_to_cache(info),
                }
                existing = found.get(info.id)
                if existing is not None:
                    if existing.bundled and not info.bundled:
                        found[info.id] = info
                    else:
                        self.errors.append(
                            f"Duplicate pack id {info.id!r}: "
                            f"{existing.folder} and {folder}"
                        )
                    continue
                found[info.id] = info

        if next_cache != previous_cache:
            self._save_scan_cache(next_cache)

        # Backward compatibility: a flat sounds/ folder with WAVs.
        if not found and (self.base / "sounds").is_dir():
            legacy = self.base / "sounds"
            if any(legacy.glob("*.wav")):
                try:
                    info = self._read_pack(
                        legacy,
                        bundled=True,
                        pack_id=LEGACY_PACK_ID,
                        name="Classic MechKeys",
                    )
                except Exception as exc:
                    self.errors.append(f"{LEGACY_PACK_ID}: {exc}")
                    log.exception("Could not read legacy sounds folder %s", legacy)
                    info = None
                if info is not None:
                    found[info.id] = info

        self.packs = sorted(
            found.values(),
            key=lambda pack: (
                str(pack.brand_label).casefold(),
                str(pack.name).casefold(),
                str(pack.id),
            ),
        )
        return self.packs

    def find(self, pack_id: str) -> PackInfo | None:
        if not pack_id:
            return None
        for pack in self.packs:
            if pack.id == pack_id:
                return pack
        return None

    def default(self) -> PackInfo | None:
        return (
            self.find(DEFAULT_PACK_ID)
            or self.find(LEGACY_PACK_ID)
            or (self.packs[0] if self.packs else None)
        )

    def resolve(self, config: Config) -> PackInfo | None:
        """Resolve the configured pack, honoring sounds_dir precedence."""
        if config.sounds_dir:
            folder = resolve_sounds_dir(config, self.base)
            info = self._read_pack(
                folder,
                bundled=False,
                pack_id="custom",
                name="Custom folder",
            )
            if info is not None:
                return info
            log.warning("Configured sounds_dir is not a usable pack: %s", folder)

        if config.sound_pack:
            info = self.find(config.sound_pack)
            if info is not None:
                return info
            log.warning("Configured sound_pack not found: %s", config.sound_pack)

        return self.default()

    def groups(self) -> dict[str, list[PackInfo]]:
        groups: dict[str, list[PackInfo]] = {}
        for pack in self.packs:
            groups.setdefault(pack.brand_label, []).append(pack)
        return dict(sorted(groups.items(), key=lambda item: item[0].casefold()))

    def _read_converted_v2(self, folder: Path, bundled: bool) -> PackInfo | None:
        """Convert a community V2 folder into a cached native pack."""
        from .importer import CONVERTER_VERSION, convert_mechvibes_v2_folder

        folder = Path(folder)
        fingerprint = pack_fingerprint(folder)
        cache_root = data_dir(create=True) / "converted"
        base_prefix = _sanitize_id(folder.name)
        prefix = f"{base_prefix}-v{CONVERTER_VERSION}"
        cache_dir = cache_root / f"{prefix}-{fingerprint[:12]}"
        cache_root.mkdir(parents=True, exist_ok=True)

        if not (cache_dir / "pack.json").is_file():
            temp = cache_root / f".{prefix}-{fingerprint[:12]}-{os.getpid()}"
            shutil.rmtree(temp, ignore_errors=True)
            temp.mkdir(parents=True, exist_ok=True)
            try:
                convert_mechvibes_v2_folder(folder, temp)
            except Exception as exc:
                shutil.rmtree(temp, ignore_errors=True)
                message = f"{folder.name}: could not convert community V2 pack: {exc}"
                self.errors.append(message)
                log.warning(message)
                return None
            try:
                if cache_dir.exists():
                    shutil.rmtree(cache_dir, ignore_errors=True)
                os.replace(temp, cache_dir)
            except OSError:
                try:
                    shutil.move(str(temp), str(cache_dir))
                except OSError as exc:
                    shutil.rmtree(temp, ignore_errors=True)
                    message = f"{folder.name}: could not cache converted pack: {exc}"
                    self.errors.append(message)
                    log.warning(message)
                    return None
            # Keep only the newest converted copy for this source folder. The
            # glob includes caches written before the converter version was
            # part of the name.
            for old in cache_root.glob(f"{base_prefix}-v*"):
                if old != cache_dir:
                    shutil.rmtree(old, ignore_errors=True)

        info = self._read_pack(cache_dir, bundled=bundled)
        if info is not None:
            info.converted_from = str(folder)
            info.size_bytes = folder_size(cache_dir)
            info.warnings.append(
                f"Auto-converted from community V2 folder: {folder}"
            )
        return info

    def _read_converted_v1(self, folder: Path, bundled: bool) -> PackInfo | None:
        """Best-effort conversion of a legacy community V1 folder."""
        from .importer import CONVERTER_VERSION, convert_mechvibes_v1_folder

        folder = Path(folder)
        fingerprint = pack_fingerprint(folder)
        cache_root = data_dir(create=True) / "converted"
        base_prefix = f"v1-{_sanitize_id(folder.name)}"
        prefix = f"{base_prefix}-v{CONVERTER_VERSION}"
        cache_dir = cache_root / f"{prefix}-{fingerprint[:12]}"
        cache_root.mkdir(parents=True, exist_ok=True)

        if not (cache_dir / "pack.json").is_file():
            temp = cache_root / f".{prefix}-{fingerprint[:12]}-{os.getpid()}"
            shutil.rmtree(temp, ignore_errors=True)
            temp.mkdir(parents=True, exist_ok=True)
            try:
                convert_mechvibes_v1_folder(folder, temp)
            except Exception as exc:
                shutil.rmtree(temp, ignore_errors=True)
                message = f"{folder.name}: could not convert community V1 pack: {exc}"
                self.errors.append(message)
                log.warning(message)
                return None
            try:
                if cache_dir.exists():
                    shutil.rmtree(cache_dir, ignore_errors=True)
                os.replace(temp, cache_dir)
            except OSError:
                try:
                    shutil.move(str(temp), str(cache_dir))
                except OSError as exc:
                    shutil.rmtree(temp, ignore_errors=True)
                    message = f"{folder.name}: could not cache converted pack: {exc}"
                    self.errors.append(message)
                    log.warning(message)
                    return None
            for old in cache_root.glob(f"{base_prefix}-v*"):
                if old != cache_dir:
                    shutil.rmtree(old, ignore_errors=True)

        info = self._read_pack(cache_dir, bundled=bundled)
        if info is not None:
            info.converted_from = str(folder)
            info.size_bytes = folder_size(cache_dir)
            info.warnings.append(
                f"Auto-converted from community V1 folder (best effort): {folder}"
            )
        return info

    # --------------------------------------------------------------- parsing
    def _read_pack(
        self,
        folder: Path,
        bundled: bool,
        pack_id: str | None = None,
        name: str | None = None,
    ) -> PackInfo | None:
        folder = Path(folder)
        if not folder.is_dir():
            self.errors.append(f"Pack folder not found: {folder}")
            return None

        pack_data: dict[str, Any] = {}
        config_data: dict[str, Any] = {}
        pack_file = folder / "pack.json"
        config_file = folder / "config.json"

        if pack_file.is_file():
            data = self._read_json(pack_file)
            if data is None:
                self.errors.append(
                    f"{folder.name}: invalid JSON in {pack_file.name}"
                )
                return None
            if isinstance(data, dict):
                pack_data = data
        if config_file.is_file():
            data = self._read_json(config_file)
            if data is None:
                self.errors.append(
                    f"{folder.name}: invalid JSON in {config_file.name}"
                )
                return None
            if isinstance(data, dict):
                config_data = data

        if pack_data.get("schema") not in (None, 1):
            self.errors.append(
                f"{folder.name}: pack schema {pack_data.get('schema')!r} "
                "requires a newer MechKeys"
            )
            return None

        # Community V2 folders are converted once into a cache under the
        # MechKeys data directory. The source folder is left untouched.
        if config_data and not config_data.get("sounds"):
            if (
                "definitions" in config_data
                or "defs" in config_data
                or str(config_data.get("config_version")) == "2"
            ):
                return self._read_converted_v2(folder, bundled)
            if "defines" in config_data or "sound" in config_data:
                return self._read_converted_v1(folder, bundled)

        metadata = config_data.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}

        config_license = config_data.get("license")
        if isinstance(config_license, dict):
            config_license_type = _as_string(config_license.get("type"))
            config_license_url = _as_string(config_license.get("url"))
        else:
            config_license_type = _as_string(config_license)
            config_license_url = ""

        sounds = _normalize_sounds(pack_data.get("sounds"))
        if not sounds:
            sounds = _normalize_sounds(config_data.get("sounds"))
        if sounds:
            sounds, warnings = _resolve_audio_paths(folder, sounds)
        else:
            sounds = _infer_sounds(folder)
            warnings = []

        if not sounds:
            self.errors.append(f"{folder.name}: no usable audio files found")
            return None

        raw_id = pack_data.get("id") or config_data.get("id") or pack_id or folder.name
        info = PackInfo(
            id=_sanitize_id(str(raw_id)),
            name=_as_string(pack_data.get("name"))
            or _as_string(metadata.get("name"))
            or _as_string(config_data.get("name"))
            or name
            or folder.name,
            folder=folder,
            bundled=bundled,
            brand=_as_string(pack_data.get("brand"))
            or _as_string(metadata.get("brand")),
            switch=_as_string(pack_data.get("switch")),
            type=_as_string(pack_data.get("type")),
            description=_as_string(pack_data.get("description"))
            or _as_string(metadata.get("description"))
            or _as_string(config_data.get("description")),
            author=_as_string(pack_data.get("author"))
            or _as_string(metadata.get("author"))
            or _as_string(config_data.get("author")),
            license=_as_string(pack_data.get("license")) or config_license_type,
            license_url=_as_string(pack_data.get("license_url"))
            or config_license_url,
            source=_as_string(pack_data.get("source")),
            attribution=_as_string(pack_data.get("attribution"))
            or _as_string(metadata.get("attribution")),
            copyright=_as_string(pack_data.get("copyright"))
            or _as_string(metadata.get("copyright")),
            # Verification is a MechKeys-side decision, not a self-declared
            # property of an imported pack.
            verified=bool(pack_data.get("verified", False)) and bundled,
            provenance=_as_string(pack_data.get("provenance")),
            verification_note=_as_string(pack_data.get("verification_note")),
            version=_as_string(pack_data.get("version"))
            or _as_string(config_data.get("version"))
            or "1.0.0",
            normalize=_as_string(pack_data.get("normalize")) or "pack",
            gain=_as_number(pack_data.get("gain"), 1.0),
            pitch_variation=(
                _as_number(pack_data.get("pitch_variation"), 0.03)
                if pack_data.get("pitch_variation") is not None
                else None
            ),
            sounds=sounds,
            supports_key_up=bool(metadata.get("supportsKeyUp")),
            warnings=warnings,
        )
        info.size_bytes = folder_size(folder)
        info.name = (info.name or folder.name)[:MAX_NAME_CHARS]
        info.brand = info.brand[:MAX_NAME_CHARS]
        info.switch = info.switch[:MAX_NAME_CHARS]
        info.type = info.type[:MAX_NAME_CHARS]
        info.author = info.author[:MAX_NAME_CHARS]
        info.license = info.license[:MAX_NAME_CHARS]
        info.version = info.version[:40]
        info.description = info.description[:MAX_TEXT_CHARS]
        info.source = info.source[:MAX_TEXT_CHARS]
        info.attribution = info.attribution[:MAX_TEXT_CHARS]
        info.copyright = info.copyright[:MAX_TEXT_CHARS]
        info.license_url = info.license_url[:MAX_TEXT_CHARS]
        info.provenance = info.provenance[:MAX_TEXT_CHARS]
        info.verification_note = info.verification_note[:MAX_TEXT_CHARS]
        if not info.provenance:
            info.provenance = (
                "Unofficial / unverified (bundled community pack)"
                if bundled
                else "User-supplied / unverified"
            )
        if not info.verification_note:
            info.verification_note = (
                "MechKeys did not record this pack. Its recording origin and "
                "audio rights have not been independently verified."
            )
        if not info.attribution:
            license_name = (info.license or "").casefold()
            if "mit" in license_name:
                info.attribution = (
                    "MIT: include the copyright notice and permission notice "
                    "with copies or substantial portions."
                )
            elif "cc0" in license_name or "public domain" in license_name:
                info.attribution = "CC0 / public domain: attribution not required."
            else:
                info.attribution = (
                    "Check the license document for attribution requirements."
                )
        if not info.copyright and info.author:
            info.copyright = f"Copyright (c) {info.author}"
        if info.normalize not in {"pack", "loudness", "peak", "none"}:
            info.normalize = "pack"
        info.gain = min(4.0, max(0.0, info.gain))
        if info.pitch_variation is not None:
            info.pitch_variation = min(0.15, max(0.0, info.pitch_variation))
        return info

    @staticmethod
    def _read_json(path: Path) -> Any:
        try:
            if path.stat().st_size > MAX_MANIFEST_BYTES:
                log.warning("Ignoring oversized manifest %s", path)
                return None
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            log.warning("Could not read %s: %s", path, exc)
            return None
        except (json.JSONDecodeError, RecursionError, ValueError) as exc:
            log.warning("Invalid JSON in %s: %s", path, exc)
            return None
