"""Named setting profiles.

A profile is a small, validated bundle of sound-pack and feel settings. It is
deliberately limited to settings that travel well between machines; device
selection, hotkeys, startup and app-mute lists stay global.

Profiles live in ``config.json`` under ``profiles``. Keeping them in the same
file means a profile survives restarts and can be edited by hand, while the
config lock still protects concurrent CLI/app writes.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from typing import Any

from .categories import GROUP_ORDER

log = logging.getLogger(__name__)

MAX_PROFILES = 32
PROFILE_NAME_LIMIT = 40

# Only these fields are stored in a profile. Keep this list in sync with
# ``capture_profile`` and the settings that are meaningful per pack.
PROFILE_FIELDS = (
    "sound_pack",
    "volume",
    "random_pitch",
    "key_up",
    "key_up_volume",
    "loudness_match",
    "min_interval_ms",
    "stereo_variation",
    "hold_repeat",
    "hold_repeat_ms",
    "category_enabled",
    "category_gain",
)


def clean_profile_name(name: Any) -> str:
    """Return a trimmed, printable profile name (or an empty string)."""
    if not isinstance(name, str):
        return ""
    cleaned = " ".join(name.split())
    if not cleaned or len(cleaned) > PROFILE_NAME_LIMIT:
        return ""
    if any(ord(char) < 32 for char in cleaned):
        return ""
    return cleaned


def _number(value: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        # A hand-edited JSON profile can contain an integer too large for a
        # float; treat it like any other malformed value instead of letting
        # OverflowError abort config loading.
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    return min(hi, max(lo, number))


def _category_enabled(value: Any) -> dict[str, bool]:
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): bool(item)
        for key, item in value.items()
        if isinstance(key, str) and key in GROUP_ORDER and isinstance(item, bool)
    }


def _category_gain(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[str, float] = {}
    for key, item in value.items():
        if (
            isinstance(key, str)
            and key in GROUP_ORDER
            and not isinstance(item, bool)
            and isinstance(item, (int, float))
        ):
            result[key] = _number(item, 1.0, 0.0, 2.0)
    return result


def sanitize_profile(raw: Any) -> dict[str, Any]:
    """Validate a profile dictionary, dropping unknown or malformed fields."""
    if not isinstance(raw, Mapping):
        return {}
    profile: dict[str, Any] = {}
    pack = raw.get("sound_pack")
    if isinstance(pack, str) and pack.strip():
        profile["sound_pack"] = pack.strip()[:64]
    for key, default, lo, hi in (
        ("volume", 0.8, 0.0, 1.0),
        ("random_pitch", 0.03, 0.0, 0.15),
        ("key_up_volume", 1.0, 0.0, 1.0),
        ("stereo_variation", 0.0, 0.0, 1.0),
        ("min_interval_ms", 10.0, 0.0, 1000.0),
        ("hold_repeat_ms", 60.0, 20.0, 1000.0),
    ):
        if key not in raw:
            continue
        item = raw.get(key)
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            continue
        value = _number(item, default, lo, hi)
        profile[key] = (
            int(value) if key in {"min_interval_ms", "hold_repeat_ms"} else value
        )
    for key in ("key_up", "loudness_match", "hold_repeat"):
        if key in raw and isinstance(raw.get(key), bool):
            profile[key] = bool(raw.get(key))
    if "category_enabled" in raw:
        profile["category_enabled"] = _category_enabled(raw.get("category_enabled"))
    if "category_gain" in raw:
        profile["category_gain"] = _category_gain(raw.get("category_gain"))
    return profile


def sanitize_profiles(raw: Any) -> dict[str, dict[str, Any]]:
    """Validate the ``profiles`` config map; names are unique and bounded.

    Truncation is logged so a hand-written config with more than
    ``MAX_PROFILES`` entries is not silently reduced. Save paths must check
    :func:`profile_capacity_error` first; this function only protects loading.
    """
    if not isinstance(raw, Mapping):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for name, value in raw.items():
        cleaned = clean_profile_name(name)
        if not cleaned or cleaned in result:
            continue
        profile = sanitize_profile(value)
        if profile:
            result[cleaned] = profile
        while len(result) > MAX_PROFILES:
            dropped_name = next(iter(result))
            result.pop(dropped_name)
            log.warning(
                "Profiles are limited to %d; ignoring the oldest entry (%s)",
                MAX_PROFILES,
                dropped_name,
            )
    return result


def profile_capacity_error(profiles: Mapping[str, Any], name: str) -> str | None:
    """Return a user-facing error when saving ``name`` would exceed the cap."""
    cleaned = clean_profile_name(name)
    if not cleaned:
        return "Profile names must be 1-40 printable characters."
    if cleaned in profiles:
        return None
    if len(profiles) >= MAX_PROFILES:
        return (
            f"MechKeys supports at most {MAX_PROFILES} profiles. "
            "Delete or replace an existing profile before saving a new one."
        )
    return None


def capture_profile(config: Any) -> dict[str, Any]:
    """Capture the current, profile-relevant settings from a Config object."""
    raw = {
        "sound_pack": getattr(config, "sound_pack", ""),
        "volume": getattr(config, "volume", 0.8),
        "random_pitch": getattr(config, "random_pitch", 0.03),
        "key_up": getattr(config, "key_up", True),
        "key_up_volume": getattr(config, "key_up_volume", 1.0),
        "loudness_match": getattr(config, "loudness_match", False),
        "min_interval_ms": getattr(config, "min_interval_ms", 10),
        "stereo_variation": getattr(config, "stereo_variation", 0.0),
        "hold_repeat": getattr(config, "hold_repeat", False),
        "hold_repeat_ms": getattr(config, "hold_repeat_ms", 60),
        "category_enabled": getattr(config, "category_enabled", {}),
        "category_gain": getattr(config, "category_gain", {}),
    }
    return sanitize_profile(raw)


def apply_profile(config: Any, profile: Mapping[str, Any]) -> bool:
    """Apply a sanitized profile to a Config object.

    Returns ``False`` when the profile is empty or invalid, so callers can
    report a useful error instead of silently doing nothing.
    """
    clean = sanitize_profile(profile)
    if not clean:
        return False
    if "sound_pack" in clean:
        config.sound_pack = clean["sound_pack"]
        config.sounds_dir = ""
    for key in (
        "volume",
        "random_pitch",
        "key_up",
        "key_up_volume",
        "loudness_match",
        "min_interval_ms",
        "stereo_variation",
        "hold_repeat",
        "hold_repeat_ms",
    ):
        if key in clean:
            setattr(config, key, clean[key])
    if "category_enabled" in clean:
        config.category_enabled = dict(clean["category_enabled"])
    if "category_gain" in clean:
        config.category_gain = dict(clean["category_gain"])
    return True


def profile_summary(profile: Mapping[str, Any]) -> str:
    """One-line human summary used by the CLI and tray."""
    parts: list[str] = []
    if profile.get("sound_pack"):
        parts.append(str(profile["sound_pack"]))
    if "volume" in profile:
        parts.append(f"volume {round(float(profile['volume']) * 100)}%")
    if "random_pitch" in profile:
        parts.append(f"pitch +/-{float(profile['random_pitch']) * 100:.1f}%")
    return ", ".join(parts) or "(no overrides)"


def next_profile_name(
    profiles: Mapping[str, Any], current: str = ""
) -> str:
    """Return the next profile name after ``current`` (wrapping around)."""
    names = list(profiles)
    if not names:
        return ""
    try:
        index = names.index(current)
    except ValueError:
        return names[0]
    return names[(index + 1) % len(names)]
