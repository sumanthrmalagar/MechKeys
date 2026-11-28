"""Pause timers and quiet-hours helpers (pure functions, easy to test)."""

from __future__ import annotations

import math
from datetime import datetime, time, timezone

DEFAULT_QUIET_START = "22:00"
DEFAULT_QUIET_END = "07:00"

# A sentinel that behaves like "until restart". The app clears it during
# startup so it does not survive a relaunch.
PAUSE_FOREVER = "9999-12-31T23:59:59+00:00"


def parse_hhmm(text: str | None) -> time | None:
    """Parse a 24-hour ``HH:MM`` string, returning None when invalid."""
    if not isinstance(text, str):
        return None
    value = text.strip()
    if len(value) != 5 or value[2] != ":":
        return None
    hour_text, minute_text = value[:2], value[3:]
    if not (hour_text.isdigit() and minute_text.isdigit()):
        return None
    hour, minute = int(hour_text), int(minute_text)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def format_hhmm(value: time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def in_quiet_hours(
    now: datetime,
    start: str | None,
    end: str | None,
) -> bool:
    """Whether ``now`` falls in a quiet window. Handles windows over midnight."""
    start_time = parse_hhmm(start)
    end_time = parse_hhmm(end)
    if start_time is None or end_time is None or start_time == end_time:
        return False
    current = now.time()
    if start_time < end_time:
        return start_time <= current < end_time
    # Overnight window, e.g. 22:00 -> 07:00.
    return current >= start_time or current < end_time


def parse_pause_until(text: str | None, now: datetime | None = None) -> datetime | None:
    """Parse a stored ISO-8601 pause timestamp.

    Naive timestamps are interpreted in the local timezone. Expired values
    still return their datetime; callers should compare against ``now``.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    cleaned = text.strip()
    # Python 3.10's fromisoformat does not accept the "Z" UTC suffix.
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        value = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.astimezone()
    return value


def pause_active(text: str | None, now: datetime | None = None) -> bool:
    """Whether a stored pause timestamp is still in the future."""
    value = parse_pause_until(text, now)
    if value is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.astimezone()
    return value > current


def pause_until_iso(minutes: float, now: datetime | None = None) -> str:
    """Return an ISO timestamp ``minutes`` in the future (UTC)."""
    from datetime import timedelta

    if not isinstance(minutes, (int, float)) or not math.isfinite(minutes):
        raise ValueError("pause minutes must be finite")
    if minutes <= 0:
        return ""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.astimezone(timezone.utc)
    try:
        deadline = current + timedelta(minutes=float(minutes))
    except OverflowError as exc:
        raise ValueError("pause duration is too far in the future") from exc
    return deadline.astimezone(timezone.utc).isoformat()
