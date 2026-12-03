"""Privacy helpers for persisted logs and diagnostic bundles.

MechKeys must never persist typed text or physical key identities in ordinary
logs, trace files or diagnostic exports.  Current builds log only sound
categories, but older builds wrote lines such as::

    Key sound: regular (KeyA)
    TRACE key=KeyA total=12.3ms ...

:func:`sanitize_log_text` removes those legacy key identities before an
existing log is exported or scrubbed in place.  It deliberately targets the
two formats MechKeys itself emitted; it is not a general-purpose anonymiser.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from pathlib import Path

log = logging.getLogger(__name__)

# ``Key sound: regular (KeyA)`` / ``Key-up sound: space (Space)``.
_KEY_SOUND = re.compile(
    r"(?P<prefix>\bKey(?:-up)? sound: [^\r\n(]+?) \([^)\r\n]*\)"
    r"(?P<suffix>[ \t\r]*)$",
    re.MULTILINE,
)
# Summary lines emitted by the trace writer: ``TRACE key=KeyA total=...``.
_TRACE_SUMMARY = re.compile(r"\bTRACE key=[^\s]+ total=")
# Raw trace rows are ``<millis>\\t<point>\\t<key>\\t<duration>``.  Preserve the
# timing data but replace the identity column.
_TRACE_ROW = re.compile(
    r"^(?P<millis>[0-9]+(?:\.[0-9]+)?\t[^\t\r\n]+\t)(?P<key>[^\t\r\n]*)(?=\t)",
    re.MULTILINE,
)
_TRACE_HEADER = re.compile(r"^# millis\tpoint\tkey\tduration_ms$", re.MULTILINE)
_TRACE_CURRENT_HEADER = re.compile(
    r"^# millis\tpoint\tevent\tduration_ms$", re.MULTILINE
)
# Current trace rows carry only an opaque event token, or "-" when the row has
# no token.  Any other third column is a legacy physical key name.
_TRACE_CURRENT_TOKEN = re.compile(r"^(?:e[0-9]{1,12}|-)$")

# A single log file is capped by RotatingFileHandler at 1 MB.  This is only a
# safety bound for unusual hand-copied files.
MAX_SCRUB_BYTES = 32 * 1024 * 1024
# The trace header is always the first line, so a small prefix identifies the
# format without reading an arbitrarily large trace into memory.
TRACE_INSPECT_BYTES = 64 * 1024


def sanitize_log_text(text: str) -> str:
    """Return *text* with legacy key identities removed."""
    if not isinstance(text, str) or not text:
        return ""
    result = _KEY_SOUND.sub(lambda match: match.group("prefix") + match.group("suffix"), text)
    result = _TRACE_SUMMARY.sub("TRACE total=", result)
    result = _TRACE_ROW.sub(lambda match: match.group("millis") + "-", result)
    result = _TRACE_HEADER.sub("# millis\tpoint\tevent\tduration_ms", result)
    return result


def _write_private(path: Path, text: str) -> None:
    """Atomically replace *path* with *text*, using owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".privacy.tmp", dir=path.parent
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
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


def scrub_log_file(path: Path) -> bool:
    """Scrub key identities from one log file in place.

    Returns True when the file was changed.  Symlinks are ignored so a
    tampered log link cannot redirect the write outside the log directory.
    """
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if path.stat().st_size > MAX_SCRUB_BYTES:
            return False
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    cleaned = sanitize_log_text(text)
    if cleaned == text:
        return False
    try:
        _write_private(path, cleaned)
    except OSError:
        log.debug("Could not scrub legacy log %s", path, exc_info=True)
        return False
    log.info("Removed legacy key identities from %s", path)
    return True


def scrub_log_files(log_path: Path) -> int:
    """Scrub the active log and its rotated siblings.  Returns files changed."""
    log_path = Path(log_path)
    changed = 0
    for candidate in [log_path, *(log_path.with_name(log_path.name + f".{i}") for i in range(1, 4))]:
        if scrub_log_file(candidate):
            changed += 1
    return changed


def _is_legacy_trace_file(path: Path) -> bool:
    """Return True only when a trace file positively uses the legacy format.

    Current builds write ``# millis point event duration_ms`` and opaque event
    tokens.  Older builds wrote a ``key`` header and physical key names.  The
    distinction matters because deleting an unrecognised file would destroy the
    user's own trace history, so unknown or empty files are kept.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            sample = handle.read(TRACE_INSPECT_BYTES)
    except OSError:
        return False
    if _TRACE_CURRENT_HEADER.search(sample):
        return False
    if _TRACE_HEADER.search(sample):
        return True
    for line in sample.splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) < 3:
            continue
        token = fields[2]
        # A current row is conclusive: keep the file even if an earlier line
        # happens to contain something that looks like a key name.
        return bool(token) and not _TRACE_CURRENT_TOKEN.fullmatch(token)
    return False


def purge_legacy_trace_files(log_dir: Path, *, min_age_seconds: float = 300.0) -> int:
    """Delete stale trace files written by builds that recorded key names.

    Current builds write opaque event identifiers, but a trace produced by an
    older build can contain a complete keystroke sequence.  Only files in the
    legacy format are removed, and only when they have not been modified
    recently, so a running tray app's live trace (which may be from an older
    build during an upgrade) is not deleted from under its writer.  Current
    traces -- including previous sessions that the user chose to keep -- are
    left alone.
    """
    removed = 0
    cutoff = time.time() - max(0.0, float(min_age_seconds))
    try:
        candidates = list(Path(log_dir).glob("mechkeys-trace-*.log"))
    except OSError:
        return 0
    for candidate in candidates:
        try:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if candidate.stat().st_mtime > cutoff:
                continue
            if not _is_legacy_trace_file(candidate):
                continue
            candidate.unlink()
            removed += 1
        except OSError:
            log.debug("Could not remove legacy trace %s", candidate, exc_info=True)
    if removed:
        log.info("Removed %d stale trace file(s) containing key names", removed)
    return removed
