"""Local diagnostic bundle creation for bug reports."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .privacy import sanitize_log_text

log = logging.getLogger(__name__)

MAX_LOG_BYTES = 256 * 1024
PRIVACY_NOTICE = (
    "MechKeys diagnostic bundle\n"
    "==========================\n\n"
    "This bundle is meant for bug reports. It contains no audio, captured key\n"
    "identities, typed text, credentials, microphone samples or trace files.\n\n"
    "It can contain configured hotkeys and static pack sample names such as\n"
    "KeyA. Local home paths and the OS username are redacted automatically.\n"
    "Device names, per-app mute names, pack names and profile names from your\n"
    "machine may remain. Review the files before sharing the archive publicly.\n"
)


def _home_paths() -> list[str]:
    try:
        home = str(Path.home())
    except Exception:
        return []
    values = {home, home.replace("\\", "/"), home.replace("/", "\\")}
    return sorted((item for item in values if len(item) > 2), key=len, reverse=True)


def redact_text(text: str) -> str:
    """Replace the local home path and OS username in diagnostic text."""
    if not isinstance(text, str):
        return ""
    result = text
    for home in _home_paths():
        result = re.sub(re.escape(home), "~", result, flags=re.IGNORECASE)
    user = (os.environ.get("USERNAME") or os.environ.get("USER") or "").strip()
    if len(user) >= 2:
        result = re.sub(
            rf"(?<![A-Za-z0-9]){re.escape(user)}(?![A-Za-z0-9])",
            "<user>",
            result,
            flags=re.IGNORECASE,
        )
    return result


def redact_value(value: Any) -> Any:
    """Recursively redact strings in a config-like structure."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_value(item) for key, item in value.items()}
    return value


def _tail_text(path: Path, max_bytes: int = MAX_LOG_BYTES) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > max_bytes:
                handle.seek(-max_bytes, 2)
                handle.readline()  # drop the partial first line
            data = handle.read()
        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""


def read_log_tail(
    path: Path | None = None, *, max_bytes: int = MAX_LOG_BYTES
) -> str:
    """Return the tail of the current log for the in-app health panel."""
    target = Path(path) if path is not None else None
    if target is None:
        from .utils import log_file_path

        target = log_file_path()
    return sanitize_log_text(
        _tail_text(target, max_bytes=max(1024, int(max_bytes)))
    )


def _target_path(target: Path | str | None) -> Path:
    if target is None or str(target).strip() == "":
        name = datetime.now().strftime("MechKeys-diagnostics-%Y%m%d-%H%M%S.zip")
        return Path.cwd() / name
    path = Path(target).expanduser()
    if path.is_dir():
        name = datetime.now().strftime("MechKeys-diagnostics-%Y%m%d-%H%M%S.zip")
        return path / name
    if path.suffix.casefold() != ".zip":
        path = path.with_suffix(".zip")
    return path


def export_diagnostics(
    target: Path | str | None,
    config: Any,
    *,
    version: str,
    config_path: Path | None = None,
    log_path: Path | None = None,
    doctor_text: str = "",
    packs_text: str = "",
    active_pack: str = "",
) -> Path:
    """Write a zip with config, logs, diagnostics and pack metadata.

    The bundle intentionally contains no audio, typed characters, physical key
    names or trace files. Current logs record key categories only; legacy log
    lines that still contain a key name are sanitised before being written.
    """
    path = _target_path(target)
    path.parent.mkdir(parents=True, exist_ok=True)

    config_data = config.to_dict() if hasattr(config, "to_dict") else {}
    if getattr(config, "load_error", None):
        config_data["_load_error"] = config.load_error

    system_lines = [
        f"MechKeys {version}",
        f"Generated: {datetime.now(timezone.utc).replace(microsecond=0).isoformat()}",
        f"Python: {sys.version.split()[0]}",
        f"Platform: {platform.platform()}",
        f"Machine: {platform.machine()}",
        f"Processor: {platform.processor()}",
        f"Config: {config_path or '(unknown)'}",
        f"Log: {log_path or '(unknown)'}",
        f"Active pack: {active_pack or '(unknown)'}",
    ]

    manifest = {
        "version": version,
        "generated": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "active_pack": active_pack,
        "files": [
            "README.txt",
            "manifest.json",
            "system.txt",
            "config.json",
            "doctor.txt",
            "packs.txt",
            "log.txt",
        ],
    }

    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    os.close(fd)
    temp = Path(temp_name)
    try:
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.txt", PRIVACY_NOTICE)
            archive.writestr(
                "manifest.json",
                json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
            )
            archive.writestr("system.txt", redact_text("\n".join(system_lines)) + "\n")
            archive.writestr(
                "config.json",
                json.dumps(
                    redact_value(config_data), indent=2, ensure_ascii=False
                )
                + "\n",
            )
            archive.writestr(
                "doctor.txt", redact_text(doctor_text or "(not available)\n")
            )
            archive.writestr(
                "packs.txt", redact_text(packs_text or "(not available)\n")
            )
            archive.writestr(
                "log.txt",
                redact_text(
                    sanitize_log_text(
                        _tail_text(log_path) if log_path else "(no log path)\n"
                    )
                ),
            )
        temp.replace(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    log.info("Wrote diagnostics bundle to %s", path)
    return path
