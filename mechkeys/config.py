"""Configuration loading/saving with validation and safe defaults."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from .categories import GROUP_ORDER, HOTKEY_ACTIONS
from .profiles import sanitize_profiles
from .schedule import (
    DEFAULT_QUIET_END,
    DEFAULT_QUIET_START,
    parse_hhmm,
    parse_pause_until,
)
from .utils import appdata_dir

log = logging.getLogger(__name__)

DEFAULT_VOLUME = 0.8
DEFAULT_RANDOM_PITCH = 0.03
DEFAULT_MIN_INTERVAL_MS = 10
DEFAULT_HOTKEY = "ctrl+alt+f9"
DEFAULT_SOUND_PACK = "cherry-mx-blue"
DEFAULT_VOLUME_STEPS = (20, 40, 60, 80, 100)
DEFAULT_VOLUME_STEP = 0.05
DEFAULT_AUDIO_BUFFER = 512
DEFAULT_HOLD_REPEAT_MS = 60
CONFIG_SCHEMA = 4
MAX_RECENT_PACKS = 8
# A config file is a small preferences document. Refuse an absurdly large one
# instead of reading it into memory; a hand-edited or corrupt file should not
# be able to exhaust RAM at startup.
MAX_CONFIG_BYTES = 10 * 1024 * 1024

# Schema migrations are applied in order. Each function receives a raw config
# dictionary and returns the dictionary for the next schema version.
ConfigMigration = Callable[[dict[str, Any]], dict[str, Any]]


class ConfigError(Exception):
    """Raised when a config file exists but cannot be read/parsed."""


@dataclass
class Config:
    enabled: bool = True
    key_up: bool = True
    volume: float = DEFAULT_VOLUME
    random_pitch: float = DEFAULT_RANDOM_PITCH
    min_interval_ms: int = DEFAULT_MIN_INTERVAL_MS
    hotkey: str = DEFAULT_HOTKEY
    sound_pack: str = DEFAULT_SOUND_PACK
    sounds_dir: str = ""
    output_device: str = ""
    action_hotkeys: dict[str, str] = field(default_factory=dict)
    quiet_hours_enabled: bool = False
    quiet_hours_start: str = DEFAULT_QUIET_START
    quiet_hours_end: str = DEFAULT_QUIET_END
    pause_until: str = ""
    category_enabled: dict[str, bool] = field(default_factory=dict)
    category_gain: dict[str, float] = field(default_factory=dict)
    key_up_volume: float = 1.0
    loudness_match: bool = False
    stereo_variation: float = 0.0
    hold_repeat: bool = False
    hold_repeat_ms: int = DEFAULT_HOLD_REPEAT_MS
    mouse_sounds: bool = False
    per_app_mute_enabled: bool = False
    per_app_mute: list[str] = field(default_factory=list)
    windows_raw_input: bool = True
    mic_mute_enabled: bool = False
    trace_enabled: bool = False
    profiles: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_profile: str = ""
    volume_steps: list[int] = field(
        default_factory=lambda: list(DEFAULT_VOLUME_STEPS)
    )
    volume_step: float = DEFAULT_VOLUME_STEP
    favorite_packs: list[str] = field(default_factory=list)
    recent_packs: list[str] = field(default_factory=list)
    audio_exclusive: bool = False
    audio_buffer: int = DEFAULT_AUDIO_BUFFER
    audio_sample_rate: int = 0
    input_allow: list[str] = field(default_factory=list)
    input_exclude: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict, repr=False)
    # Set by load_config() when an existing file could not be parsed. Such a
    # config is session-only; save_config() refuses to overwrite the file until
    # the user fixes it and a successful reload clears the flag.
    load_error: str | None = field(default=None, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema": CONFIG_SCHEMA,
            "enabled": self.enabled,
            "key_up": self.key_up,
            "volume": self.volume,
            "random_pitch": self.random_pitch,
            "min_interval_ms": self.min_interval_ms,
            "hotkey": self.hotkey,
            "sound_pack": self.sound_pack,
            "sounds_dir": self.sounds_dir,
            "output_device": self.output_device,
            "quiet_hours_enabled": self.quiet_hours_enabled,
            "quiet_hours_start": self.quiet_hours_start,
            "quiet_hours_end": self.quiet_hours_end,
            "pause_until": self.pause_until,
            "key_up_volume": self.key_up_volume,
            "loudness_match": self.loudness_match,
            "stereo_variation": self.stereo_variation,
            "hold_repeat": self.hold_repeat,
            "hold_repeat_ms": self.hold_repeat_ms,
            "mouse_sounds": self.mouse_sounds,
            "per_app_mute_enabled": self.per_app_mute_enabled,
            "per_app_mute": list(self.per_app_mute),
            "windows_raw_input": self.windows_raw_input,
            "mic_mute_enabled": self.mic_mute_enabled,
            "trace_enabled": self.trace_enabled,
            "volume_steps": list(self.volume_steps),
            "volume_step": self.volume_step,
            "favorite_packs": list(self.favorite_packs),
            "recent_packs": list(self.recent_packs),
            "audio_exclusive": self.audio_exclusive,
            "audio_buffer": self.audio_buffer,
            "audio_sample_rate": self.audio_sample_rate,
        }
        if self.input_allow:
            data["input_allow"] = list(self.input_allow)
        if self.input_exclude:
            data["input_exclude"] = list(self.input_exclude)
        if self.action_hotkeys:
            data["action_hotkeys"] = dict(self.action_hotkeys)
        if self.category_enabled:
            data["category_enabled"] = dict(self.category_enabled)
        if self.category_gain:
            data["category_gain"] = dict(self.category_gain)
        if self.profiles:
            data["profiles"] = {
                name: dict(profile) for name, profile in self.profiles.items()
            }
        if self.active_profile:
            data["active_profile"] = self.active_profile
        # Preserve unknown keys the user may have added.
        for key, value in self.extra.items():
            if key not in data:
                data[key] = value
        return data


def config_path() -> Path:
    return appdata_dir(create=True) / "config.json"


def _number(value: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    # JSON permits NaN and Infinity, and a hand-edited value must not silently
    # turn into a clamped extreme (NaN in particular clamps to the low bound).
    if not math.isfinite(number):
        return default
    return min(hi, max(lo, number))


def _integer(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    return int(min(hi, max(lo, number)))


def _boolean(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def parse_min_interval_ms(text: Any) -> int | None:
    """Parse a user-entered minimum key interval, or return None if invalid."""
    try:
        value = float(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(value):
        return None
    return int(value)


def _string_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for key, item in value.items():
        if isinstance(key, str) and isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                result[key] = cleaned[:64]
    return result


def _category_bool_map(value: Any) -> dict[str, bool]:
    if not isinstance(value, dict):
        return {}
    return {
        key: bool(item)
        for key, item in value.items()
        if isinstance(key, str) and key in GROUP_ORDER and isinstance(item, bool)
    }


def _category_gain_map(value: Any) -> dict[str, float]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, float] = {}
    for key, item in value.items():
        if isinstance(key, str) and key in GROUP_ORDER:
            result[key] = _number(item, 1.0, 0.0, 2.0)
    return result


def _hhmm(value: Any, default: str) -> str:
    if isinstance(value, str) and parse_hhmm(value) is not None:
        return value.strip()
    return default


def _string_list(value: Any, limit: int = 64) -> list[str]:
    """Return unique non-empty strings, capped by ``limit``."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned[:200])
        if len(result) >= limit:
            break
    return result


def _volume_steps(value: Any) -> list[int]:
    """Validate custom tray volume steps (percent, ascending)."""
    if isinstance(value, str):
        value = [part for part in value.replace(";", ",").split(",")]
    if not isinstance(value, (list, tuple)):
        return list(DEFAULT_VOLUME_STEPS)
    steps: set[int] = set()
    for item in value:
        if isinstance(item, bool):
            continue
        if isinstance(item, str):
            item = item.strip().rstrip("%").strip()
            if not item:
                continue
        elif not isinstance(item, (int, float)):
            continue
        try:
            number = float(item)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(number):
            continue
        steps.add(int(min(100, max(0, number))))
    if not steps:
        return list(DEFAULT_VOLUME_STEPS)
    return sorted(steps)


def _active_profile(value: Any, raw_profiles: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned:
        return ""
    return cleaned if cleaned in sanitize_profiles(raw_profiles) else ""


def _migrate_1_to_2(raw: dict[str, Any]) -> dict[str, Any]:
    """Schema 1 -> 2: new fields get defaults when missing.

    Existing fields are already validated by ``config_from_dict``; this hook is
    where future renames/deprecations belong. Unknown keys are preserved by the
    caller so a downgrade never destroys user data.
    """
    migrated = dict(raw)
    migrated.setdefault("volume_steps", list(DEFAULT_VOLUME_STEPS))
    migrated.setdefault("volume_step", DEFAULT_VOLUME_STEP)
    migrated.setdefault("audio_buffer", DEFAULT_AUDIO_BUFFER)
    return migrated


def _migrate_2_to_3(raw: dict[str, Any]) -> dict[str, Any]:
    """Schema 2 -> 3: optional repeat, mouse, profile and stereo settings."""
    migrated = dict(raw)
    migrated.setdefault("hold_repeat", False)
    migrated.setdefault("hold_repeat_ms", DEFAULT_HOLD_REPEAT_MS)
    migrated.setdefault("mouse_sounds", False)
    migrated.setdefault("per_app_mute_enabled", False)
    migrated.setdefault("per_app_mute", [])
    migrated.setdefault("stereo_variation", 0.0)
    migrated.setdefault("profiles", {})
    migrated.setdefault("active_profile", "")
    return migrated


def _migrate_3_to_4(raw: dict[str, Any]) -> dict[str, Any]:
    """Schema 3 -> 4: Windows Raw Input, mic mute and latency tracing."""
    migrated = dict(raw)
    migrated.setdefault("windows_raw_input", True)
    migrated.setdefault("mic_mute_enabled", False)
    migrated.setdefault("trace_enabled", False)
    return migrated


MIGRATIONS: dict[int, ConfigMigration] = {
    1: _migrate_1_to_2,
    2: _migrate_2_to_3,
    3: _migrate_3_to_4,
}


def migrate_config(raw: Any) -> dict[str, Any]:
    """Apply config schema migrations. Invalid/non-dict input is returned as-is."""
    if not isinstance(raw, dict):
        return {}
    migrated = dict(raw)
    schema_value = migrated.get("schema")
    if isinstance(schema_value, bool):
        schema = 1
    elif isinstance(schema_value, int):
        schema = max(1, schema_value)
    elif isinstance(schema_value, float) and math.isfinite(schema_value):
        schema = max(1, int(schema_value))
    else:
        # Missing, malformed, NaN or Infinity: treat it as the oldest schema.
        schema = 1
    if schema > CONFIG_SCHEMA:
        # Keep the data; config_from_dict fills defaults for missing fields.
        log.warning(
            "Config schema %s is newer than this build (%s); loading known fields",
            str(schema)[:24],
            CONFIG_SCHEMA,
        )
        return migrated
    while schema < CONFIG_SCHEMA:
        migration = MIGRATIONS.get(schema)
        if migration is None:
            break
        migrated = migration(migrated)
        schema += 1
    migrated["schema"] = CONFIG_SCHEMA
    return migrated


_LOCK_STATE = threading.local()


def _lock_depths() -> dict[str, int]:
    depths = getattr(_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _LOCK_STATE.depths = depths
    return depths


@contextlib.contextmanager
def config_lock(path: Path | None = None, timeout: float = 5.0) -> Iterator[None]:
    """Cross-process lock around read-modify-write config operations.

    This is an advisory file lock. If it cannot be acquired (for example on a
    read-only data folder), the operation still proceeds so the app keeps
    working; the lock only removes the common last-writer-wins race.

    The lock is re-entrant within one thread. That lets a caller hold it while
    reading the external file, merging, and calling ``save_config()`` without
    waiting for a second file handle to acquire the same OS lock.
    """
    target = Path(path) if path else config_path()
    key = os.path.normcase(os.path.abspath(str(target)))
    depths = _lock_depths()
    depth = depths.get(key, 0)
    if depth:
        depths[key] = depth + 1
        try:
            yield
        finally:
            remaining = depths.get(key, 1) - 1
            if remaining > 0:
                depths[key] = remaining
            else:
                depths.pop(key, None)
        return

    depths[key] = 1
    lock_path = target.with_name(target.name + ".lock")
    acquired = False
    handle = None
    try:
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(lock_path, "a+b")
        except OSError:
            handle = None
        if handle is not None:
            try:
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
            except OSError:
                pass
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                try:
                    if sys.platform.startswith("win"):
                        import msvcrt

                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        log.warning("Could not lock %s; writing anyway", lock_path)
                        break
                    time.sleep(0.05)
        yield
    finally:
        depths.pop(key, None)
        if handle is not None:
            if acquired:
                try:
                    if sys.platform.startswith("win"):
                        import msvcrt

                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                handle.close()
            except OSError:
                pass


def config_from_dict(raw: Any) -> Config:
    if not isinstance(raw, dict):
        return Config()
    raw = migrate_config(raw)

    known = {
        "schema",
        "enabled",
        "key_up",
        "volume",
        "random_pitch",
        "min_interval_ms",
        "hotkey",
        "sound_pack",
        "sounds_dir",
        "output_device",
        "action_hotkeys",
        "quiet_hours_enabled",
        "quiet_hours_start",
        "quiet_hours_end",
        "pause_until",
        "category_enabled",
        "category_gain",
        "key_up_volume",
        "loudness_match",
        "stereo_variation",
        "hold_repeat",
        "hold_repeat_ms",
        "mouse_sounds",
        "per_app_mute_enabled",
        "per_app_mute",
        "windows_raw_input",
        "mic_mute_enabled",
        "trace_enabled",
        "profiles",
        "active_profile",
        "volume_steps",
        "volume_step",
        "favorite_packs",
        "recent_packs",
        "audio_exclusive",
        "audio_buffer",
        "audio_sample_rate",
        "input_allow",
        "input_exclude",
    }

    enabled = _boolean(raw.get("enabled"), True)
    key_up = _boolean(raw.get("key_up"), True)
    volume = _number(raw.get("volume"), DEFAULT_VOLUME, 0.0, 1.0)
    random_pitch = _number(raw.get("random_pitch"), DEFAULT_RANDOM_PITCH, 0.0, 0.15)
    min_interval_ms = _integer(
        raw.get("min_interval_ms"), DEFAULT_MIN_INTERVAL_MS, 0, 1000
    )

    hotkey = raw.get("hotkey", DEFAULT_HOTKEY)
    if not isinstance(hotkey, str):
        hotkey = DEFAULT_HOTKEY
    hotkey = hotkey.strip()[:64]

    all_action_hotkeys = _string_map(raw.get("action_hotkeys"))
    action_hotkeys = {
        key: value
        for key, value in all_action_hotkeys.items()
        if key in HOTKEY_ACTIONS and key != "toggle"
    }
    toggle_hotkey = all_action_hotkeys.get("toggle")
    if toggle_hotkey:
        # Keep one source of truth for the mute binding.
        hotkey = toggle_hotkey

    sound_pack = raw.get("sound_pack", DEFAULT_SOUND_PACK)
    if not isinstance(sound_pack, str):
        sound_pack = DEFAULT_SOUND_PACK
    sound_pack = sound_pack.strip()[:64]

    sounds_dir = raw.get("sounds_dir", "")
    if not isinstance(sounds_dir, str):
        sounds_dir = ""
    sounds_dir = sounds_dir.strip()

    output_device = raw.get("output_device", "")
    if not isinstance(output_device, str):
        output_device = ""
    output_device = output_device.strip()

    pause_until = raw.get("pause_until", "")
    if not isinstance(pause_until, str) or parse_pause_until(pause_until) is None:
        pause_until = ""

    extra = {key: value for key, value in raw.items() if key not in known}
    return Config(
        enabled=enabled,
        key_up=key_up,
        volume=volume,
        random_pitch=random_pitch,
        min_interval_ms=min_interval_ms,
        hotkey=hotkey,
        sound_pack=sound_pack,
        sounds_dir=sounds_dir,
        output_device=output_device,
        action_hotkeys=action_hotkeys,
        quiet_hours_enabled=_boolean(raw.get("quiet_hours_enabled"), False),
        quiet_hours_start=_hhmm(raw.get("quiet_hours_start"), DEFAULT_QUIET_START),
        quiet_hours_end=_hhmm(raw.get("quiet_hours_end"), DEFAULT_QUIET_END),
        pause_until=pause_until.strip(),
        category_enabled=_category_bool_map(raw.get("category_enabled")),
        category_gain=_category_gain_map(raw.get("category_gain")),
        key_up_volume=_number(raw.get("key_up_volume"), 1.0, 0.0, 1.0),
        loudness_match=_boolean(raw.get("loudness_match"), False),
        stereo_variation=_number(raw.get("stereo_variation"), 0.0, 0.0, 1.0),
        hold_repeat=_boolean(raw.get("hold_repeat"), False),
        hold_repeat_ms=_integer(
            raw.get("hold_repeat_ms"), DEFAULT_HOLD_REPEAT_MS, 20, 1000
        ),
        mouse_sounds=_boolean(raw.get("mouse_sounds"), False),
        per_app_mute_enabled=_boolean(raw.get("per_app_mute_enabled"), False),
        per_app_mute=_string_list(raw.get("per_app_mute")),
        windows_raw_input=_boolean(raw.get("windows_raw_input"), True),
        mic_mute_enabled=_boolean(raw.get("mic_mute_enabled"), False),
        trace_enabled=_boolean(raw.get("trace_enabled"), False),
        profiles=sanitize_profiles(raw.get("profiles")),
        active_profile=_active_profile(raw.get("active_profile"), raw.get("profiles")),
        volume_steps=_volume_steps(raw.get("volume_steps")),
        volume_step=_number(
            raw.get("volume_step"), DEFAULT_VOLUME_STEP, 0.01, 0.25
        ),
        favorite_packs=_string_list(raw.get("favorite_packs")),
        recent_packs=_string_list(
            raw.get("recent_packs"), limit=MAX_RECENT_PACKS
        ),
        audio_exclusive=_boolean(raw.get("audio_exclusive"), False),
        audio_buffer=_integer(
            raw.get("audio_buffer"), DEFAULT_AUDIO_BUFFER, 0, 4096
        ),
        audio_sample_rate=_integer(
            raw.get("audio_sample_rate"), 0, 0, 384000
        ),
        input_allow=_string_list(raw.get("input_allow")),
        input_exclude=_string_list(raw.get("input_exclude")),
        extra=extra,
    )


def read_config(path: Path | None = None) -> Config:
    """Read a config file. Raises ConfigError if it exists but is invalid."""
    path = path or config_path()
    try:
        size = path.stat().st_size
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"Could not read {path}: {exc}") from exc
    if size > MAX_CONFIG_BYTES:
        raise ConfigError(
            f"Config at {path} is larger than "
            f"{MAX_CONFIG_BYTES // 1024 // 1024} MB"
        )
    try:
        # utf-8-sig tolerates a BOM, which Windows editors commonly add.
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"Could not read {path}: {exc}") from exc

    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {path}: {exc}") from exc
    except RecursionError as exc:
        # CPython raises RecursionError for deeply nested JSON instead of a
        # JSONDecodeError; both are user-repairable file problems.
        raise ConfigError(
            f"Config at {path} is nested too deeply to parse"
        ) from exc
    except ValueError as exc:
        # Includes the integer-digit-limit ValueError on Python 3.11+.
        raise ConfigError(f"Invalid value in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        # A valid JSON array/string is still not a config. Refuse to load it so
        # save_config() does not overwrite whatever the user meant to write.
        raise ConfigError(f"Expected a JSON object in {path}")

    try:
        return config_from_dict(raw)
    except RecursionError as exc:
        raise ConfigError(
            f"Config at {path} is nested too deeply to validate"
        ) from exc
    except (ValueError, TypeError, OverflowError) as exc:
        raise ConfigError(f"Invalid value in {path}: {exc}") from exc


def _write_config_unlocked(config: Config, path: Path) -> Path:
    if config.load_error:
        raise ConfigError(
            f"Refusing to overwrite invalid config at {path}: {config.load_error}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = json.dumps(config.to_dict(), indent=2, ensure_ascii=False) + "\n"
    except (TypeError, ValueError, RecursionError) as exc:
        raise ConfigError(f"Could not serialize config for {path}: {exc}") from exc
    # Create the temporary file with owner-only permissions and an
    # unpredictable name; a predictable name could be pre-created as a symlink.
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, path)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return path


def save_config(config: Config, path: Path | None = None) -> Path:
    """Atomically write the config so readers never see a partial file.

    A cross-process lock serializes writers (tray app, CLI, settings window).
    Raises ConfigError instead of overwriting a file that failed to load, so a
    typo or partially-written config can be repaired by the user.
    """
    path = path or config_path()
    with config_lock(path):
        return _write_config_unlocked(config, path)


def merge_config_dicts(
    baseline: dict[str, Any] | None,
    current: dict[str, Any] | None,
    external: dict[str, Any] | None,
) -> dict[str, Any]:
    """Three-way, whole-key merge of config dictionaries.

    ``baseline`` is what the app last read or wrote, ``current`` is what it is
    about to save, and ``external`` is what appeared on disk. A key the app
    changed since the baseline wins; every other key keeps the external value.
    This lets a tray action save one setting without discarding a hand edit to
    an unrelated field.
    """
    base = baseline if isinstance(baseline, dict) else {}
    cur = current if isinstance(current, dict) else {}
    ext = external if isinstance(external, dict) else {}
    merged = dict(ext)
    for key, value in cur.items():
        if key not in base or base.get(key) != value:
            merged[key] = value
    return merged


def backup_config(path: Path | None = None) -> Path | None:
    """Copy config.json to config.json.bak before a destructive reset.

    Returns the backup path, or ``None`` when there was nothing to copy.
    Failure to back up is logged but does not block the reset; the caller
    already asked for an explicit overwrite.
    """
    path = path or config_path()
    if not path.is_file():
        return None
    backup = path.with_name(path.name + ".bak")
    try:
        shutil.copy2(path, backup)
    except OSError:
        log.warning("Could not back up %s to %s", path, backup, exc_info=True)
        return None
    log.info("Backed up %s to %s", path, backup)
    return backup


def update_config(
    mutate: Callable[[Config], Any],
    path: Path | None = None,
) -> Config:
    """Read, mutate and save config under one lock.

    Use this from the CLI instead of ``read_config`` + ``save_config`` so a
    concurrent tray save cannot be lost. If ``mutate`` returns ``False`` the
    file is left untouched.
    """
    path = path or config_path()
    with config_lock(path):
        if path.exists():
            config = read_config(path)
        else:
            config = Config()
        result = mutate(config)
        if result is not False:
            _write_config_unlocked(config, path)
        return config


def load_config(path: Path | None = None) -> Config:
    """Load config for startup, creating defaults when missing.

    Invalid files are left untouched (so the user can fix them); defaults are
    used for this session instead.
    """
    path = path or config_path()
    if not path.exists():
        config = Config()
        try:
            save_config(config, path)
            log.info("Created default config at %s", path)
        except OSError:
            log.exception("Could not create config at %s", path)
        return config

    try:
        return read_config(path)
    except ConfigError as exc:
        log.warning("Using defaults: %s", exc)
        config = Config()
        config.load_error = str(exc)
        return config


def mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def resolve_sounds_dir(config: Config, base: Path) -> Path:
    """Resolve the configured sound pack directory (default: bundled sounds)."""
    if config.sounds_dir:
        path = Path(config.sounds_dir).expanduser()
        if not path.is_absolute():
            path = base / path
        return path.resolve()
    return (base / "sounds").resolve()
