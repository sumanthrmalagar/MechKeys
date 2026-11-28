"""Secure import of native, community V2 and best-effort V1 sound packs.

Community V2/V1 packs are converted once at import time into a native pack.json
plus WAV samples, so the runtime mixer stays fast. Native compressed audio is
also converted to WAV and manifest paths are rewritten.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat as stat_module
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
import soundfile as sf

from .packs import (
    AUDIO_EXTENSIONS,
    CATEGORY_KEY_GROUPS,
    CATEGORY_NAMES,
    REGULAR_KEY_NAMES,
    _canonical_key_name,
    _normalize_sounds,
    _sanitize_id,
)

log = logging.getLogger(__name__)

MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED = 128 * 1024 * 1024
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_FILES = 400
MAX_DIRECTORIES = 1000
MAX_PATH_DEPTH = 32
MAX_COMPRESSION_RATIO = 250
MAX_SOURCE_SECONDS = 120.0
# Conversion output is bounded independently of the input archive: a tiny
# config can reference the same audio many times and amplify it into hundreds of
# thousands of files or hundreds of megabytes of WAV data.
MAX_OUTPUT_FILES = MAX_FILES
MAX_OUTPUT_BYTES = MAX_TOTAL_UNCOMPRESSED
MAX_SOURCE_CHANNELS = 4
MAX_SOURCE_RATE = 192_000
# Folder imports used to bypass every limit that the ZIP path enforced. Apply
# the same hard caps to a dropped/selected folder, plus a small manifest cap so
# a multi-megabyte JSON file cannot stall the scan.
MAX_MANIFEST_BYTES = 1 * 1024 * 1024
MAX_RECOVERY_MARKER_BYTES = 64 * 1024
MAX_NAME_CHARS = 120
MAX_TEXT_CHARS = 2000
# Increment when conversion output changes; it is part of the converted-cache
# identity so old WAV slices are not reused after a converter fix.
CONVERTER_VERSION = 1
_REPLACE_MARKER_SUFFIX = ".replacing.json"
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(
    stat_module, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
)
# A community V2 definition can reuse one source audio file for many keys and
# timing slices. Bound the converted output so a small archive cannot fill the
# disk by referencing the same long source hundreds of times.
MAX_OUTPUT_SECONDS = 600.0
# Decoded PCM is cached while a V1/V2 pack is converted. One tiny compressed
# source can decode to a large float array; bound the cache so a pack with many
# unique long sources cannot exhaust memory.
MAX_DECODED_CACHE_BYTES = 256 * 1024 * 1024

ALLOWED_EXTENSIONS = {
    ".json",
    ".wav",
    ".wave",
    ".ogg",
    ".oga",
    ".opus",
    ".mp3",
    ".flac",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".txt",
    ".md",
    ".license",
}

ALLOWED_BARE_NAMES = {
    "license",
    "licence",
    "copying",
    "notice",
    "attribution",
    "readme",
}

LICENSE_URLS = {
    "mit": "https://opensource.org/license/mit",
    "cc0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "cc0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "cc by 4.0": "https://creativecommons.org/licenses/by/4.0/",
    "cc-by-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "apache-2.0": "https://www.apache.org/licenses/LICENSE-2.0",
}


class PackImportError(RuntimeError):
    """Raised when a pack ZIP cannot be inspected or installed."""


@dataclass
class ImportPreview:
    path: Path
    kind: str = "unknown"
    name: str = ""
    author: str = ""
    license: str = ""
    source: str = ""
    version: str = "1.0.0"
    pack_id: str = ""
    file_count: int = 0
    total_bytes: int = 0
    warnings: list[str] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict, repr=False)
    pack_data: dict[str, Any] = field(default_factory=dict, repr=False)
    root_prefix: str = ""
    source_hash: str = ""

    @property
    def label(self) -> str:
        return self.name or self.pack_id or self.path.name


def preview_format_label(kind: str) -> str:
    """Human label for an import preview without exposing internal kind IDs."""
    return {
        "mechvibes-v2": "community V2",
        "mechvibes-v1": "community V1",
        "thock": "community config",
        "native": "native",
    }.get(str(kind or ""), str(kind or "unknown"))


@dataclass
class ImportResult:
    folder: Path
    pack_id: str
    name: str
    author: str
    license: str
    warnings: list[str] = field(default_factory=list)
    source_hash: str = ""


def source_content_hash(path: Path) -> str:
    """SHA-256 of a pack source, independent of timestamps.

    Folder imports hash relative paths and file bytes so re-importing the same
    content is detectable even after copying it to another drive. ZIP imports
    hash the archive bytes.
    """
    path = Path(path)
    digest = hashlib.sha256()
    try:
        if path.is_dir():
            for file in sorted(
                item
                for item in path.rglob("*")
                if item.is_file() and not item.is_symlink()
            ):
                relative = file.relative_to(path).as_posix()
                digest.update(relative.encode("utf-8", errors="replace"))
                digest.update(b"\0")
                with file.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                digest.update(b"\0")
        elif path.is_file():
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def _hash_stream(handle) -> str:
    """SHA-256 of an already-open binary stream, leaving it at EOF."""
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def installed_source_hash(folder: Path) -> str:
    """Read the source hash recorded by a previous import, if any."""
    try:
        text = (Path(folder) / "SOURCE.txt").read_text(
            encoding="utf-8", errors="replace"
        )
    except OSError:
        return ""
    for line in text.splitlines():
        for prefix in ("Source SHA-256:", "Original SHA-256:"):
            if line.startswith(prefix):
                value = line[len(prefix) :].strip()
                if value:
                    return value
    return ""


def _is_link(path: Path) -> bool:
    """Return True for symlinks, junctions and other Windows reparse points."""
    try:
        if path.is_symlink():
            return True
        result = path.lstat()
    except OSError:
        return False
    return bool(
        getattr(result, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
    )


def _validate_folder_source(root: Path) -> tuple[int, int]:
    """Apply the ZIP import limits to a pack folder.

    Returns ``(file_count, total_bytes)``. Raises :class:`PackImportError` for
    symlinks/reparse points, unsafe path components, oversized files/manifests,
    too many files, or a folder that expands past the uncompressed budget.
    """
    root = Path(root)
    count = 0
    directories = 0
    total = 0
    pending = [root]
    while pending:
        current = pending.pop()
        directories += 1
        if directories > MAX_DIRECTORIES:
            raise PackImportError(
                f"Pack has too many directories; limit is {MAX_DIRECTORIES}"
            )
        try:
            with os.scandir(current) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
        except OSError as exc:
            raise PackImportError(f"Could not read {current}: {exc}") from exc
        for entry in entries:
            path = Path(entry.path)
            try:
                stat_result = entry.stat(follow_symlinks=False)
                if entry.is_symlink() or (
                    getattr(stat_result, "st_file_attributes", 0)
                    & _FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    raise PackImportError(
                        f"Symlinks and reparse points are not allowed in packs: {path}"
                    )
                relative_path = path.relative_to(root)
                if len(relative_path.parts) > MAX_PATH_DEPTH:
                    raise PackImportError(
                        f"Pack path is nested too deeply: {relative_path.as_posix()!r}"
                    )
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                relative = relative_path.as_posix()
            except OSError as exc:
                raise PackImportError(f"Could not inspect {path}: {exc}") from exc
            if ":" in relative:
                raise PackImportError(f"Unsafe path component in {relative!r}")
            size = int(stat_result.st_size)
            if entry.name.casefold().endswith(".json") and size > MAX_MANIFEST_BYTES:
                raise PackImportError(
                    f"Manifest {relative!r} is larger than "
                    f"{MAX_MANIFEST_BYTES // 1024 // 1024} MB"
                )
            if size > MAX_FILE_BYTES:
                raise PackImportError(
                    f"File is too large ({size / 1024 / 1024:.1f} MB): {relative!r}"
                )
            count += 1
            total += size
            if count > MAX_FILES:
                raise PackImportError(
                    f"Pack has too many files; limit is {MAX_FILES}"
                )
            if total > MAX_TOTAL_UNCOMPRESSED:
                raise PackImportError(
                    "Pack is larger than "
                    f"{MAX_TOTAL_UNCOMPRESSED / 1024 / 1024:.0f} MB"
                )
    return count, total


def _account_output(path: Path, files: int, total: int) -> tuple[int, int]:
    """Add one generated file to the conversion budget."""
    try:
        size = int(path.stat().st_size)
    except OSError as exc:
        raise PackImportError(f"Could not inspect converted file: {exc}") from exc
    files += 1
    total += size
    if files > MAX_OUTPUT_FILES:
        raise PackImportError(
            f"Converted pack has too many files; limit is {MAX_OUTPUT_FILES}"
        )
    if total > MAX_OUTPUT_BYTES:
        raise PackImportError(
            "Converted pack is larger than "
            f"{MAX_OUTPUT_BYTES / 1024 / 1024:.0f} MB"
        )
    return files, total


def _validate_output_tree(output: Path) -> None:
    """Validate the final converted tree before it is installed."""
    files = 0
    total = 0
    for path in output.rglob("*"):
        if not path.is_file():
            continue
        files, total = _account_output(path, files, total)
        if path.name.casefold() in {"pack.json", "config.json"}:
            if path.stat().st_size > MAX_MANIFEST_BYTES:
                raise PackImportError(
                    f"Converted manifest is larger than "
                    f"{MAX_MANIFEST_BYTES // 1024 // 1024} MB: {path.name}"
                )


def _read_folder_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise PackImportError(
                f"Manifest is larger than {MAX_MANIFEST_BYTES // 1024 // 1024} MB: "
                f"{path}"
            )
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except PackImportError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise PackImportError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PackImportError(f"Expected a JSON object in {path}")
    return data


def _folder_stats(folder: Path) -> tuple[int, int]:
    count = 0
    total = 0
    try:
        for path in folder.rglob("*"):
            if not path.is_file():
                continue
            count += 1
            try:
                total += path.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return count, total


def _safe_relative_audio_path(raw: str) -> PurePosixPath | None:
    """Return a normalized manifest audio path, or None when it is unsafe."""
    relative = PurePosixPath(str(raw).replace("\\", "/"))
    if (
        not relative.parts
        or relative.is_absolute()
        or relative.drive
        or ".." in relative.parts
        or any(":" in part for part in relative.parts)
    ):
        return None
    return relative


def _fs_path_key(value: str) -> str:
    """Path comparison key that mirrors the host filesystem's case rules."""
    return os.path.normcase(PurePosixPath(value).as_posix())


def _declared_audio_warnings(
    config: dict[str, Any],
    pack_data: dict[str, Any],
    exists,
) -> list[str]:
    """Validate audio paths declared by a native/thock manifest.

    The library silently drops manifest entries whose files are missing or
    unsafe, so a pack can pass a superficial ZIP/folder inspection and then
    disappear from the library. Report those references during inspection.
    """
    sounds = _normalize_sounds(pack_data.get("sounds"))
    if not sounds:
        sounds = _normalize_sounds(config.get("sounds"))
    if not sounds:
        return []
    warnings: list[str] = []
    usable_down = 0
    for key, entry in sounds.items():
        for direction in ("down", "up"):
            for raw in entry.get(direction, []):
                relative = _safe_relative_audio_path(raw)
                if relative is None:
                    warnings.append(f"{key}: ignored unsafe audio path {raw!r}")
                    continue
                if not exists(relative.as_posix()):
                    warnings.append(f"{key}: missing audio file {raw!r}")
                    continue
                if direction == "down":
                    usable_down += 1
    if usable_down == 0:
        warnings.append(
            "No usable audio file is referenced by the pack manifest."
        )
    return warnings


def inspect_pack_folder(
    path: Path,
    *,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportPreview:
    """Inspect a pack folder (native, community V2 or best-effort V1)."""
    path = Path(path)
    if not path.is_dir():
        raise PackImportError(f"Pack folder not found: {path}")
    _validate_folder_source(path)

    config = _read_folder_json(path / "config.json") or {}
    pack_data = _read_folder_json(path / "pack.json") or {}
    if not config and not pack_data:
        has_audio = any(
            item.is_file() and item.suffix.casefold() in AUDIO_EXTENSIONS
            for item in path.rglob("*")
        )
        if not has_audio:
            raise PackImportError(
                "No pack.json/config.json or supported audio files found in the folder"
            )

    kind = _detect_kind(config, pack_data)
    warnings: list[str] = []
    has_audio = any(
        item.is_file() and item.suffix.casefold() in AUDIO_EXTENSIONS
        for item in path.rglob("*")
    )
    if not has_audio:
        warnings.append(
            "No supported audio files were found; add WAV/FLAC/OGG/MP3 samples "
            "before using this pack."
        )
    if kind == "mechvibes-v1":
        warnings.append(
            "Community V1 packs are converted on a best-effort basis. "
            "Check the imported samples and consider re-saving the pack in "
            "a V2-compatible editor."
        )
    if kind == "unknown":
        warnings.append("Could not detect the pack format.")

    metadata = _metadata(
        path,
        config,
        pack_data,
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )
    warnings.extend(_license_warnings(metadata["license"]))
    if kind in {"native", "thock"}:
        warnings.extend(
            _declared_audio_warnings(
                config,
                pack_data,
                lambda relative: (
                    path / Path(*PurePosixPath(relative).parts)
                ).is_file(),
            )
        )
    if kind == "mechvibes-v2" and not _v2_folder_audio_present(path, config):
        warnings.append("No usable audio file was found for this community V2 pack.")
    file_count, total_bytes = _folder_stats(path)
    return ImportPreview(
        path=path,
        kind=kind,
        name=metadata["name"],
        author=metadata["author"],
        license=metadata["license"],
        source=metadata["source"],
        version=metadata["version"],
        pack_id=metadata["id"],
        file_count=file_count,
        total_bytes=total_bytes,
        warnings=warnings,
        config=config,
        pack_data=pack_data,
        root_prefix="",
        source_hash=source_content_hash(path),
    )


def inspect_pack_source(
    path: Path,
    *,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportPreview:
    """Inspect a ZIP or a folder."""
    path = Path(path)
    if path.is_dir():
        return inspect_pack_folder(
            path,
            license_override=license_override,
            source_override=source_override,
            name_override=name_override,
        )
    return inspect_pack_zip(
        path,
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )


def inspect_pack_zip(
    path: Path,
    *,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportPreview:
    path = Path(path)
    if not path.is_file():
        raise PackImportError(f"ZIP file not found: {path}")
    if path.stat().st_size > MAX_ZIP_BYTES:
        raise PackImportError(
            f"ZIP is too large ({path.stat().st_size / 1024 / 1024:.1f} MB); "
            f"limit is {MAX_ZIP_BYTES / 1024 / 1024:.0f} MB"
        )

    try:
        with zipfile.ZipFile(path) as zf:
            infos, total_bytes = _validate_zip(zf)
            prefix = _find_manifest_prefix(infos)
            config = _read_zip_json(zf, prefix + "config.json")
            pack_data = _read_zip_json(zf, prefix + "pack.json")
    except zipfile.BadZipFile as exc:
        raise PackImportError(f"Not a valid ZIP file: {exc}") from exc

    if config is None and pack_data is None:
        # A flat folder of supported audio files is allowed.
        has_audio = any(
            PurePosixPath(info.filename.replace("\\", "/")).suffix.casefold()
            in AUDIO_EXTENSIONS
            for info in infos
        )
        if not has_audio:
            raise PackImportError(
                "No pack.json/config.json or supported audio files found in the ZIP"
            )
    config = config or {}
    pack_data = pack_data or {}

    kind = _detect_kind(config, pack_data)
    warnings: list[str] = []
    has_audio = any(
        PurePosixPath(info.filename.replace("\\", "/")).suffix.casefold()
        in AUDIO_EXTENSIONS
        for info in infos
        if not info.is_dir()
    )
    if not has_audio:
        warnings.append(
            "No supported audio files were found; add WAV/FLAC/OGG/MP3 samples "
            "before using this pack."
        )
    if kind == "mechvibes-v1":
        warnings.append(
            "Community V1 packs are converted on a best-effort basis. "
            "Check the imported samples and consider re-saving the pack in "
            "a V2-compatible editor."
        )
    if kind == "unknown":
        warnings.append("Could not detect the pack format.")

    metadata = _metadata(
        path,
        config,
        pack_data,
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )
    warnings.extend(_license_warnings(metadata["license"]))
    if kind in {"native", "thock"}:
        zip_names = {
            _fs_path_key(info.filename.replace("\\", "/"))
            for info in infos
            if not info.is_dir()
        }
        warnings.extend(
            _declared_audio_warnings(
                config,
                pack_data,
                lambda relative: (
                    _fs_path_key(prefix + relative) in zip_names
                ),
            )
        )
    if kind == "mechvibes-v2" and not _v2_audio_present(infos, prefix, config):
        warnings.append("No usable audio file was found for this community V2 pack.")

    return ImportPreview(
        path=path,
        kind=kind,
        name=metadata["name"],
        author=metadata["author"],
        license=metadata["license"],
        source=metadata["source"],
        version=metadata["version"],
        pack_id=metadata["id"],
        file_count=len([info for info in infos if not info.is_dir()]),
        total_bytes=total_bytes,
        warnings=warnings,
        config=config or {},
        pack_data=pack_data or {},
        root_prefix=prefix,
        source_hash=source_content_hash(path),
    )


def _reject_unusable_manifest(preview: ImportPreview) -> None:
    """Refuse to install a native pack whose manifest has no usable audio."""
    for warning in preview.warnings:
        if warning.startswith("No usable audio file is referenced"):
            raise PackImportError(warning)


def import_pack_zip(
    path: Path,
    dest_dir: Path,
    *,
    replace: bool = False,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportResult:
    path = Path(path)
    dest_dir = Path(dest_dir)
    preview = inspect_pack_zip(
        path,
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )
    if preview.kind == "unknown":
        raise PackImportError("\n".join(preview.warnings) or "Unsupported pack format")
    _reject_unusable_manifest(preview)

    dest = _check_destination(dest_dir, preview.pack_id, replace)
    work = Path(tempfile.mkdtemp(prefix="mechkeys-import-"))
    extracted = work / "extracted"
    output = work / "output"
    extracted.mkdir()
    output.mkdir()

    try:
        # Hash and extract from the same open handle. A file replaced after the
        # hash check cannot change the bytes we actually unpack.
        try:
            source_handle = path.open("rb")
        except OSError as exc:
            raise PackImportError(f"Could not read ZIP: {exc}") from exc
        try:
            if (
                preview.source_hash
                and _hash_stream(source_handle) != preview.source_hash
            ):
                raise PackImportError(
                    "The source changed after it was inspected; try again."
                )
            source_handle.seek(0)
            with zipfile.ZipFile(source_handle) as zf:
                infos, _ = _validate_zip(zf)
                _extract_zip(zf, infos, extracted)
        finally:
            source_handle.close()

        root = _locate_pack_root(extracted, preview.root_prefix)
        warnings = list(preview.warnings)

        if preview.kind == "mechvibes-v2":
            _convert_mechvibes_v2(root, output, preview, path, warnings)
        elif preview.kind == "mechvibes-v1":
            _convert_mechvibes_v1(root, output, preview, path, warnings)
        else:
            _copy_native_pack(root, output, preview, path, warnings)

        return _finish_import(output, dest, preview, warnings, path.name)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def import_pack_folder(
    path: Path,
    dest_dir: Path,
    *,
    replace: bool = False,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportResult:
    """Import a pack folder (native, community V2 or best-effort V1)."""
    path = Path(path)
    dest_dir = Path(dest_dir)
    preview = inspect_pack_folder(
        path,
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )
    if preview.kind == "unknown":
        raise PackImportError("\n".join(preview.warnings) or "Unsupported pack format")
    _reject_unusable_manifest(preview)
    if preview.source_hash and source_content_hash(path) != preview.source_hash:
        raise PackImportError("The source changed after it was inspected; try again.")

    dest = _check_destination(dest_dir, preview.pack_id, replace)
    work = Path(tempfile.mkdtemp(prefix="mechkeys-import-"))
    output = work / "output"
    output.mkdir()
    try:
        warnings = list(preview.warnings)
        if preview.kind == "mechvibes-v2":
            _convert_mechvibes_v2(path, output, preview, None, warnings)
        elif preview.kind == "mechvibes-v1":
            _convert_mechvibes_v1(path, output, preview, None, warnings)
        else:
            _copy_native_pack(path, output, preview, None, warnings)
        return _finish_import(output, dest, preview, warnings, path.name)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def import_pack_source(
    path: Path,
    dest_dir: Path,
    *,
    replace: bool = False,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportResult:
    """Dispatch to folder or ZIP import."""
    path = Path(path)
    if path.is_dir():
        return import_pack_folder(
            path,
            dest_dir,
            replace=replace,
            license_override=license_override,
            source_override=source_override,
            name_override=name_override,
        )
    return import_pack_zip(
        path,
        dest_dir,
        replace=replace,
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )


def _check_destination(dest_dir: Path, pack_id: str, replace: bool) -> Path:
    dest = dest_dir / pack_id
    if dest.exists() and not replace:
        raise PackImportError(
            f"A pack with id {pack_id!r} already exists: {dest}"
        )
    dest_dir.mkdir(parents=True, exist_ok=True)
    return dest


@contextlib.contextmanager
def _import_lock(dest_dir: Path):
    """Best-effort cross-process lock around a pack replacement.

    The lock is advisory: a read-only or removed data folder must not make the
    import unusable, so failure to create/open the lock file proceeds unlocked.
    """
    lock_path = Path(dest_dir) / ".mechkeys-import.lock"
    handle = None
    acquired = False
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
            deadline = time.monotonic() + 10.0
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
                        log.warning("Could not lock %s; importing anyway", lock_path)
                        break
                    time.sleep(0.05)
        yield
    finally:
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


def _replace_marker_path(dest: Path) -> Path:
    return dest.parent / f".{dest.name}{_REPLACE_MARKER_SUFFIX}"


def _write_replace_marker(dest: Path, backup: Path | None, phase: str) -> None:
    marker = _replace_marker_path(dest)
    payload = {
        "dest": dest.name,
        "backup": backup.name if backup is not None else "",
        "phase": phase,
        "pid": os.getpid(),
        "created": time.time(),
    }
    temp: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(
            prefix=marker.name + ".", suffix=".tmp", dir=marker.parent
        )
        temp = Path(temp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(json.dumps(payload))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, marker)
    except OSError:
        log.warning("Could not write import recovery marker %s", marker)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def _clear_replace_marker(dest: Path) -> None:
    try:
        _replace_marker_path(dest).unlink(missing_ok=True)
    except OSError:
        pass


def _remove_path(path: Path) -> None:
    try:
        if path.is_dir() and not _is_link(path):
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        log.debug("Could not remove %s", path, exc_info=True)


def _safe_marker_name(value: Any) -> str:
    """Only accept a bare file name from a recovery marker."""
    text = str(value or "").strip()
    if not text or Path(text).name != text or text in {".", ".."}:
        return ""
    return text


def recover_interrupted_imports(dest_dir: Path) -> list[str]:
    """Restore packs left behind by an interrupted replacement.

    A crash between the two renames leaves the destination missing and the
    only copy in a dot-prefixed ``.name.replaced-<pid>`` backup that the pack
    library deliberately skips. Run this before scanning the user pack folder:
    the old pack is put back (or the backup is cleaned when the new pack made
    it into place).
    """
    dest_dir = Path(dest_dir)
    if not dest_dir.is_dir():
        return []
    warnings: list[str] = []
    with _import_lock(dest_dir):
        markers = sorted(dest_dir.glob(f".*{_REPLACE_MARKER_SUFFIX}"))
        for marker in markers:
            try:
                if _is_link(marker) or marker.stat().st_size > MAX_RECOVERY_MARKER_BYTES:
                    marker.unlink(missing_ok=True)
                    continue
                data = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            dest_name = _safe_marker_name(data.get("dest")) if isinstance(data, dict) else ""
            backup_name = _safe_marker_name(data.get("backup")) if isinstance(data, dict) else ""
            if not dest_name:
                try:
                    marker.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            dest = dest_dir / dest_name
            backup = dest_dir / backup_name if backup_name else None
            phase = (
                str(data.get("phase") or "")
                if isinstance(data, dict)
                else ""
            )
            if phase == "move" and backup is not None and backup.exists():
                # The new pack was still being moved into place. A partially
                # copied destination cannot be trusted, so put the old pack
                # back even if `dest` exists.
                try:
                    if dest.exists():
                        _remove_path(dest)
                    os.replace(backup, dest)
                    warnings.append(
                        f"Restored {dest.name} after an interrupted replacement"
                    )
                    log.warning("Restored pack %s from %s", dest, backup)
                except OSError as exc:
                    warnings.append(
                        f"Could not restore {dest.name} from {backup.name}: {exc}"
                    )
                    log.exception("Could not restore %s from %s", dest, backup)
            elif not dest.exists() and backup is not None and backup.exists():
                try:
                    os.replace(backup, dest)
                    warnings.append(
                        f"Recovered {dest.name} from an interrupted replacement"
                    )
                    log.warning("Recovered pack %s from %s", dest, backup)
                except OSError as exc:
                    warnings.append(
                        f"Could not recover {dest.name} from {backup.name}: {exc}"
                    )
                    log.exception("Could not recover %s from %s", dest, backup)
            elif dest.exists() and backup is not None and backup.exists():
                _remove_path(backup)
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass

        # A crash while building the incoming copy leaves a hidden folder that
        # the library ignores. It cannot be the new pack (the swap never
        # happened), so reclaim the disk space.
        for incoming in sorted(dest_dir.glob(".*.incoming-*")):
            _remove_path(incoming)

        # Backups written by versions that predate the marker. Restore only
        # when the destination is gone; otherwise the new pack is in place.
        for backup in sorted(dest_dir.glob(".*.replaced-*")):
            if not backup.is_dir():
                continue
            name = backup.name
            if name.startswith(".") and ".replaced-" in name:
                base = name[1:].split(".replaced-", 1)[0]
                if not base:
                    continue
                dest = dest_dir / base
                if not dest.exists():
                    try:
                        os.replace(backup, dest)
                        warnings.append(
                            f"Recovered {dest.name} from a legacy backup"
                        )
                        log.warning("Recovered legacy pack backup %s", backup)
                    except OSError:
                        log.exception("Could not restore legacy backup %s", backup)
                else:
                    _remove_path(backup)
    return warnings


def _finish_import(
    output: Path,
    dest: Path,
    preview: ImportPreview,
    warnings: list[str],
    source_name: str,
) -> ImportResult:
    _validate_output_tree(output)
    # Build the incoming copy on the destination volume first. The slow part
    # (a cross-volume copy when the system temp lives elsewhere) happens before
    # the lock, so the replacement itself is a pair of same-volume renames.
    # Keep the old pack next to the destination until the swap succeeds, so a
    # full disk or a failed copy cannot leave the user without either version.
    dest.parent.mkdir(parents=True, exist_ok=True)
    incoming = dest.with_name(f".{dest.name}.incoming-{os.getpid()}")
    backup: Path | None = None
    with _import_lock(dest.parent):
        # Create the staging copy only while holding the import lock. A
        # concurrent scan's recovery pass also takes this lock, so it cannot
        # delete a live incoming directory.
        _remove_path(incoming)
        try:
            shutil.move(str(output), str(incoming))
        except Exception:
            _remove_path(incoming)
            raise
        if dest.exists():
            backup = dest.with_name(f".{dest.name}.replaced-{os.getpid()}")
            if backup.exists():
                _remove_path(backup)
            _write_replace_marker(dest, backup, "backup")
            os.replace(dest, backup)
            _write_replace_marker(dest, backup, "move")
        try:
            if dest.exists():
                _remove_path(dest)
            os.replace(incoming, dest)
        except Exception:
            if backup is not None:
                try:
                    if dest.exists():
                        _remove_path(dest)
                    os.replace(backup, dest)
                except OSError:
                    log.exception(
                        "Could not restore the previous pack after a failed import: %s",
                        dest,
                    )
            _clear_replace_marker(dest)
            _remove_path(incoming)
            raise
        if backup is not None:
            _remove_path(backup)
        _clear_replace_marker(dest)
    log.info("Imported sound pack %s from %s", preview.pack_id, source_name)
    return ImportResult(
        folder=dest,
        pack_id=preview.pack_id,
        name=preview.name,
        author=preview.author,
        license=preview.license,
        warnings=warnings,
        source_hash=preview.source_hash,
    )


def convert_mechvibes_v2_folder(
    folder: Path,
    output: Path,
    *,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportResult:
    """Convert a community V2 folder into a native pack in ``output``.

    This is used for folders dropped into the user packs directory. The source
    folder is never modified.
    """
    folder = Path(folder)
    output = Path(output)
    _validate_folder_source(folder)
    config_path = folder / "config.json"
    if not config_path.is_file():
        raise PackImportError(f"config.json not found in {folder}")
    try:
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PackImportError(f"Invalid config.json in {folder}: {exc}") from exc
    if not isinstance(config, dict):
        raise PackImportError(f"Expected a JSON object in {config_path}")

    metadata = _metadata(
        folder,
        config,
        {},
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )
    preview = ImportPreview(
        path=folder,
        kind="mechvibes-v2",
        name=metadata["name"],
        author=metadata["author"],
        license=metadata["license"],
        source=metadata["source"],
        version=metadata["version"],
        pack_id=metadata["id"],
        config=config,
        root_prefix="",
        source_hash=source_content_hash(folder),
    )
    warnings = _license_warnings(metadata["license"])
    output.mkdir(parents=True, exist_ok=True)
    _convert_mechvibes_v2(folder, output, preview, None, warnings)
    _validate_output_tree(output)
    return ImportResult(
        folder=output,
        pack_id=preview.pack_id,
        name=preview.name,
        author=preview.author,
        license=preview.license,
        warnings=warnings,
        source_hash=preview.source_hash,
    )


def convert_mechvibes_v1_folder(
    folder: Path,
    output: Path,
    *,
    license_override: str = "",
    source_override: str = "",
    name_override: str = "",
) -> ImportResult:
    """Convert a legacy community V1 folder with best-effort key mapping."""
    folder = Path(folder)
    output = Path(output)
    _validate_folder_source(folder)
    config = _read_folder_json(folder / "config.json")
    if config is None:
        raise PackImportError(f"config.json not found in {folder}")
    metadata = _metadata(
        folder,
        config,
        {},
        license_override=license_override,
        source_override=source_override,
        name_override=name_override,
    )
    preview = ImportPreview(
        path=folder,
        kind="mechvibes-v1",
        name=metadata["name"],
        author=metadata["author"],
        license=metadata["license"],
        source=metadata["source"],
        version=metadata["version"],
        pack_id=metadata["id"],
        config=config,
        root_prefix="",
        warnings=[
            "Community V1 conversion is best-effort; verify the imported samples."
        ],
        source_hash=source_content_hash(folder),
    )
    warnings = list(preview.warnings)
    output.mkdir(parents=True, exist_ok=True)
    _convert_mechvibes_v1(folder, output, preview, None, warnings)
    _validate_output_tree(output)
    return ImportResult(
        folder=output,
        pack_id=preview.pack_id,
        name=preview.name,
        author=preview.author,
        license=preview.license,
        warnings=warnings,
        source_hash=preview.source_hash,
    )


def _v2_folder_audio_present(folder: Path, config: dict[str, Any]) -> bool:
    audio_file = _string(config.get("audio_file"))
    if audio_file:
        try:
            candidate = _safe_source_path(folder, audio_file)
        except PackImportError:
            candidate = None
        if candidate is not None and candidate.is_file():
            return True
    try:
        return any(
            item.is_file() and item.suffix.casefold() in AUDIO_EXTENSIONS
            for item in folder.rglob("*")
        )
    except OSError:
        return False


# --------------------------------------------------------------------- ZIP


def _validate_zip(zf: zipfile.ZipFile) -> tuple[list[zipfile.ZipInfo], int]:
    infos = zf.infolist()
    if len(infos) > MAX_FILES:
        raise PackImportError(
            f"ZIP has too many files ({len(infos)}); limit is {MAX_FILES}"
        )
    total = 0
    destinations: set[str] = set()
    windows_reserved = {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
    for info in infos:
        name = info.filename.replace("\\", "/")
        path = PurePosixPath(name)
        if (
            not name
            or path.is_absolute()
            or path.drive
            or ".." in path.parts
            or any(ord(char) < 32 for char in name)
            # PurePosixPath treats "C:" as a plain component, so check the
            # Windows drive/ADS separator explicitly.
            or any(":" in part for part in path.parts)
            # Windows silently strips trailing dots/spaces. Rejecting them
            # avoids two entries collapsing onto one destination file.
            or any(part.endswith((".", " ")) for part in path.parts if part)
            or any(
                part.split(".", 1)[0].casefold() in windows_reserved
                for part in path.parts
                if part
            )
            or len(path.parts) > MAX_PATH_DEPTH
        ):
            raise PackImportError(f"Unsafe ZIP entry: {info.filename!r}")
        if info.is_dir():
            continue
        # Case-insensitive duplicate detection matches Windows/macOS behavior
        # and prevents a later member from overwriting an earlier sample.
        key = path.as_posix().casefold()
        if key in destinations:
            raise PackImportError(f"Duplicate ZIP entry: {info.filename!r}")
        destinations.add(key)
        extension = path.suffix.casefold()
        if (
            extension not in ALLOWED_EXTENSIONS
            and path.name.casefold() not in ALLOWED_BARE_NAMES
        ):
            raise PackImportError(
                f"File type not allowed in sound packs: {info.filename!r}"
            )
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise PackImportError(f"Symlinks are not allowed: {info.filename!r}")
        if info.file_size > MAX_FILE_BYTES:
            raise PackImportError(
                f"File is too large ({info.file_size / 1024 / 1024:.1f} MB): "
                f"{info.filename!r}"
            )
        if (
            info.compress_size > 0
            and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO
        ):
            raise PackImportError(f"Suspicious compression ratio: {info.filename!r}")
        total += info.file_size
        if total > MAX_TOTAL_UNCOMPRESSED:
            raise PackImportError(
                f"ZIP expands to more than {MAX_TOTAL_UNCOMPRESSED / 1024 / 1024:.0f} MB"
            )
    return infos, total


def _extract_zip(
    zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], target: Path
) -> None:
    target = target.resolve()
    for info in infos:
        if info.is_dir():
            continue
        relative = PurePosixPath(info.filename.replace("\\", "/"))
        destination = (target / Path(*relative.parts)).resolve()
        if target not in destination.parents and destination != target:
            raise PackImportError(f"Unsafe ZIP entry: {info.filename!r}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as source, destination.open("wb") as handle:
            shutil.copyfileobj(source, handle)


def _find_manifest_prefix(infos: list[zipfile.ZipInfo]) -> str:
    names = {
        PurePosixPath(info.filename.replace("\\", "/")).as_posix()
        for info in infos
        if not info.is_dir()
    }
    if "config.json" in names or "pack.json" in names:
        return ""
    top_level = {
        PurePosixPath(name).parts[0]
        for name in names
        if len(PurePosixPath(name).parts) > 1
    }
    if len(top_level) == 1:
        prefix = next(iter(top_level)) + "/"
        if prefix + "config.json" in names or prefix + "pack.json" in names:
            return prefix
    # Find a single manifest one directory deep.
    candidates = [
        name for name in names if name.endswith("/config.json") or name.endswith("/pack.json")
    ]
    if len(candidates) == 1:
        return candidates[0].rsplit("/", 1)[0] + "/"
    return ""


def _read_zip_json(zf: zipfile.ZipFile, name: str) -> dict[str, Any] | None:
    if name not in zf.namelist():
        return None
    try:
        info = zf.getinfo(name)
        # _validate_zip caps ordinary files at 32 MB; manifests have a tighter
        # 1 MB budget so a tiny archive cannot force a huge in-memory JSON parse.
        if info.file_size > MAX_MANIFEST_BYTES:
            raise PackImportError(
                f"Manifest is larger than {MAX_MANIFEST_BYTES // 1024 // 1024} MB: "
                f"{name}"
            )
        with zf.open(info) as handle:
            raw = handle.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise PackImportError(
                f"Manifest is larger than {MAX_MANIFEST_BYTES // 1024 // 1024} MB: "
                f"{name}"
            )
        data = json.loads(raw.decode("utf-8-sig"))
    except PackImportError:
        raise
    except Exception as exc:
        raise PackImportError(f"Invalid JSON in {name}: {exc}") from exc
    if not isinstance(data, dict):
        raise PackImportError(f"Expected a JSON object in {name}")
    return data


def _locate_pack_root(extracted: Path, prefix: str) -> Path:
    if prefix:
        root = extracted / Path(*PurePosixPath(prefix.rstrip("/")).parts)
        if root.is_dir():
            return root
    if (extracted / "config.json").is_file() or (extracted / "pack.json").is_file():
        return extracted
    for candidate in extracted.iterdir():
        if candidate.is_dir() and (
            (candidate / "config.json").is_file()
            or (candidate / "pack.json").is_file()
            or any(candidate.glob("*.wav"))
        ):
            return candidate
    return extracted


# --------------------------------------------------------------- metadata


def _detect_kind(config: dict[str, Any], pack_data: dict[str, Any]) -> str:
    if config.get("definitions") or config.get("defs"):
        return "mechvibes-v2"
    version = config.get("config_version")
    if str(version) == "2":
        return "mechvibes-v2"
    if config.get("defines") or config.get("sound"):
        return "mechvibes-v1"
    if config.get("sounds") or pack_data.get("sounds") or pack_data.get("schema"):
        return "thock" if config.get("sounds") and not pack_data.get("sounds") else "native"
    return "native"


def _metadata(
    path: Path,
    config: dict[str, Any],
    pack_data: dict[str, Any],
    *,
    license_override: str,
    source_override: str,
    name_override: str,
) -> dict[str, str]:
    metadata = config.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}

    name = (
        name_override.strip()
        or _string(pack_data.get("name"))
        or _string(metadata.get("name"))
        or _string(config.get("name"))
        or path.stem
    )
    author = (
        _string(pack_data.get("author"))
        or _string(metadata.get("author"))
        or _string(config.get("author"))
        or "Unknown"
    )
    license_name = (
        license_override.strip()
        or _string(pack_data.get("license"))
        or _license_name(config.get("license"))
        or _string(metadata.get("license"))
        or "Unknown"
    )
    source = (
        source_override.strip()
        or _string(pack_data.get("source"))
        or f"Imported from {path.name}"
    )
    version = (
        _string(pack_data.get("version"))
        or _string(config.get("version"))
        or "1.0.0"
    )
    raw_id = (
        _string(pack_data.get("id"))
        or _string(config.get("id"))
        or _string(metadata.get("id"))
        or name
    )
    return {
        "id": _sanitize_id(raw_id),
        "name": _clean_text(name)[:MAX_NAME_CHARS],
        "author": _clean_text(author)[:MAX_NAME_CHARS],
        "license": _clean_text(license_name)[:MAX_NAME_CHARS],
        "source": _clean_text(source)[:MAX_TEXT_CHARS],
        "version": _clean_text(version)[:40],
    }


def _string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_text(value: str) -> str:
    """Remove control characters/ANSI escapes from pack-provided text."""
    if not isinstance(value, str):
        return ""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", value).strip()


def _license_name(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return _string(value.get("type"))
    return ""


def _license_url(license_name: str) -> str:
    return LICENSE_URLS.get(license_name.strip().casefold(), "")


def _license_warnings(license_name: str) -> list[str]:
    lowered = license_name.strip().casefold()
    if not lowered or lowered == "unknown":
        return [
            "License is unknown. MechKeys cannot verify that this pack may be "
            "redistributed; it will only be installed for local use."
        ]
    if lowered in {"personal use", "personal", "custom"}:
        return [
            f"License is {license_name!r}. Use this pack for personal use only "
            "and do not redistribute it."
        ]
    return []


def _v2_audio_present(
    infos: list[zipfile.ZipInfo], prefix: str, config: dict[str, Any]
) -> bool:
    names = {
        PurePosixPath(info.filename.replace("\\", "/")).as_posix()
        for info in infos
        if not info.is_dir()
    }
    audio_file = _string(config.get("audio_file"))
    if audio_file:
        candidate = PurePosixPath(prefix + audio_file.replace("\\", "/")).as_posix()
        if candidate in names:
            return True
    return any(
        PurePosixPath(name).suffix.casefold() in AUDIO_EXTENSIONS for name in names
    )


# ------------------------------------------------------------ conversion


def _convert_mechvibes_v2(
    root: Path,
    output: Path,
    preview: ImportPreview,
    zip_path: Path | None,
    warnings: list[str],
) -> None:
    config = preview.config
    definitions = config.get("definitions") or config.get("defs")
    if not isinstance(definitions, dict) or not definitions:
        raise PackImportError("Community V2 pack has no key definitions")

    audio_file = _string(config.get("audio_file"))
    method = _string(config.get("definition_method")).casefold()
    if not method:
        method = "single" if audio_file else "multi"
    if method not in {"single", "multi"}:
        raise PackImportError(f"Unsupported community pack definition_method: {method!r}")

    audio_dir = output / "audio"
    audio_dir.mkdir()
    cache: dict[Path, tuple[np.ndarray, int]] = _DecodedAudioCache()
    sounds: dict[str, dict[str, list[str]]] = {}
    used_names: set[str] = set()
    output_seconds = 0.0
    output_files = 0
    output_bytes = 0

    for key, definition in definitions.items():
        if not isinstance(key, str) or not isinstance(definition, dict):
            continue
        source_name = _string(definition.get("audio_file")) or audio_file
        if not source_name:
            warnings.append(f"{key}: no audio_file")
            continue
        try:
            source_path = _safe_source_path(root, source_name)
        except PackImportError as exc:
            warnings.append(f"{key}: {exc}")
            continue
        if not source_path.is_file():
            warnings.append(f"{key}: missing audio file {source_name!r}")
            continue
        try:
            data, rate = _read_audio(source_path, cache)
        except Exception as exc:
            warnings.append(f"{key}: could not decode {source_name!r}: {exc}")
            continue

        timing = definition.get("timing")
        pairs = _timing_pairs(timing) if timing is not None else None
        if timing is not None and pairs is None:
            warnings.append(f"{key}: invalid timing data")
            continue
        if pairs is not None and len(pairs) > 2:
            warnings.append(f"{key}: more than two timing segments; skipped")
            continue
        if pairs is None:
            if method == "single":
                warnings.append(f"{key}: single pack entry has no timing; skipped")
                continue
            segments = {"down": [(0.0, len(data) / rate * 1000.0)], "up": []}
        else:
            segments = {
                "down": pairs[:1],
                "up": pairs[1:2],
            }

        entry: dict[str, list[str]] = {"down": [], "up": []}
        for direction in ("down", "up"):
            for index, (start_ms, end_ms) in enumerate(segments[direction]):
                start = int(round(start_ms * rate / 1000.0))
                end = int(round(end_ms * rate / 1000.0))
                start = max(0, min(start, len(data)))
                end = max(0, min(end, len(data)))
                if end <= start:
                    warnings.append(
                        f"{key}: empty {direction} segment [{start_ms}, {end_ms}]"
                    )
                    continue
                chunk = data[start:end]
                if chunk.shape[1] > 2:
                    chunk = chunk[:, :2]
                if not np.isfinite(chunk).all():
                    chunk = np.nan_to_num(
                        chunk, nan=0.0, posinf=0.0, neginf=0.0
                    )
                segment_seconds = len(chunk) / float(rate)
                if output_seconds + segment_seconds > MAX_OUTPUT_SECONDS:
                    raise PackImportError(
                        "Converted audio would exceed "
                        f"{MAX_OUTPUT_SECONDS:.0f} seconds; the pack's timing "
                        "slices are too large or reused too often"
                    )
                output_seconds += segment_seconds
                filename = _unique_audio_filename(
                    _audio_filename(
                        key, direction, index, len(segments[direction])
                    ),
                    used_names,
                )
                relative = f"audio/{filename}"
                destination = output / relative
                sf.write(str(destination), chunk, rate, subtype="PCM_16")
                output_files, output_bytes = _account_output(
                    destination, output_files, output_bytes
                )
                entry[direction].append(relative)
        if entry["down"]:
            sounds[key] = entry

    if not sounds:
        raise PackImportError("No usable audio segments could be extracted from the pack")

    _add_category_groups(sounds)
    _write_import_metadata(
        output,
        preview,
        zip_path,
        sounds,
        config,
        warnings,
    )


def _v1_source_names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    if isinstance(value, dict):
        for key in ("audio_file", "sound", "file", "path"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return [candidate]
    return []


def _v1_key_name(key: str) -> str | None:
    raw = str(key or "").strip()
    canonical = _canonical_key_name(raw)
    if canonical is not None:
        return canonical
    compact = re.sub(r"[\s_-]+", "", raw.casefold())
    if compact in CATEGORY_NAMES:
        return compact
    if len(compact) == 1 and compact.isalpha():
        return f"Key{compact.upper()}"
    if len(compact) == 1 and compact.isdigit():
        return f"Digit{compact}"
    return None


def _convert_mechvibes_v1(
    root: Path,
    output: Path,
    preview: ImportPreview,
    zip_path: Path | None,
    warnings: list[str],
) -> None:
    """Best-effort conversion of the old ``defines``/``sound`` format.

    V1 packs usually map a key name to one or more audio files. We copy those
    files as WAV (converting compressed formats) and keep the original names so
    the rest of the library/runtime path is identical to a native pack.
    """
    config = preview.config
    definitions = config.get("defines")
    entries: list[tuple[str, list[str]]] = []
    if isinstance(definitions, dict):
        for key, value in definitions.items():
            names = _v1_source_names(value)
            if names:
                entries.append((str(key), names))

    fallback = _string(config.get("sound"))
    if not entries and fallback:
        entries.append(("regular", [fallback]))

    audio_dir = output / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cache: dict[Path, tuple[np.ndarray, int]] = _DecodedAudioCache()
    sounds: dict[str, dict[str, list[str]]] = {}
    used_names: set[str] = set()
    converted = 0
    output_seconds = 0.0
    output_files = 0
    output_bytes = 0

    for raw_key, source_names in entries:
        key = _v1_key_name(raw_key)
        if key is None:
            warnings.append(f"{raw_key}: unrecognized key name; skipped")
            continue
        entry = sounds.setdefault(key, {"down": [], "up": []})
        for index, source_name in enumerate(source_names[:16]):
            try:
                source_path = _safe_source_path(root, source_name)
            except PackImportError as exc:
                warnings.append(f"{raw_key}: {exc}")
                continue
            if not source_path.is_file():
                warnings.append(f"{raw_key}: missing audio file {source_name!r}")
                continue
            try:
                data, rate = _read_audio(source_path, cache)
            except Exception as exc:
                warnings.append(
                    f"{raw_key}: could not decode {source_name!r}: {exc}"
                )
                continue
            if data.shape[1] > 2:
                data = data[:, :2]
            if not np.isfinite(data).all():
                data = np.nan_to_num(data, nan=0.0, posinf=0.0, neginf=0.0)
            duration = len(data) / float(rate)
            if output_seconds + duration > MAX_OUTPUT_SECONDS:
                raise PackImportError(
                    "Converted audio would exceed "
                    f"{MAX_OUTPUT_SECONDS:.0f} seconds; the V1 pack is too "
                    "large to convert safely"
                )
            output_seconds += duration
            filename = _unique_audio_filename(
                _audio_filename(raw_key, "down", index, len(source_names)),
                used_names,
            )
            relative = f"audio/{filename}"
            destination = output / relative
            sf.write(str(destination), data, rate, subtype="PCM_16")
            output_files, output_bytes = _account_output(
                destination, output_files, output_bytes
            )
            entry["down"].append(relative)
            converted += 1

    sounds = {
        key: entry for key, entry in sounds.items() if entry.get("down")
    }
    if not sounds:
        raise PackImportError(
            "No usable audio files could be converted from the community V1 pack"
        )

    _add_category_groups(sounds)
    _write_import_metadata(
        output,
        preview,
        zip_path,
        sounds,
        config,
        warnings,
        source_kind="Community V1 (best effort)",
        changes=(
            f"Converted {converted} V1 key definition file(s) to WAV. "
            "Key names were mapped to MechKeys/W3C names where possible. "
            "This conversion is best-effort; verify the result."
        ),
    )


def _safe_source_path(root: Path, source_name: str) -> Path:
    relative = PurePosixPath(source_name.replace("\\", "/"))
    if (
        not relative.parts
        or relative.is_absolute()
        or relative.drive
        or ".." in relative.parts
        # PurePosixPath does not recognize Windows drive prefixes. Reject the
        # colon here, then verify the resolved target stays inside the
        # extraction root (covers junctions/symlinks and drive-relative paths).
        or any(":" in part for part in relative.parts)
    ):
        raise PackImportError(f"unsafe audio path {source_name!r}")
    root = root.resolve()
    target = (root / Path(*relative.parts)).resolve()
    if target != root and root not in target.parents:
        raise PackImportError(f"unsafe audio path {source_name!r}")
    return target


class _DecodedAudioCache(dict):
    """Insertion-ordered decoded-audio cache with a byte budget.

    A source is kept in memory only while definitions that reference it are
    close together. The most recently added entry is always retained, so one
    source larger than the budget can still be used.
    """

    def __init__(self, max_bytes: int = MAX_DECODED_CACHE_BYTES):
        super().__init__()
        self.max_bytes = max(0, int(max_bytes))
        self._bytes = 0

    def __setitem__(self, key, value) -> None:
        if key in self:
            self._bytes -= super().__getitem__(key)[0].nbytes
            # Re-insert so the just-written source is the newest entry.
            super().__delitem__(key)
        super().__setitem__(key, value)
        self._bytes += value[0].nbytes
        while self._bytes > self.max_bytes and len(self) > 1:
            oldest = next(iter(self))
            if oldest == key:
                break
            self._bytes -= super().__getitem__(oldest)[0].nbytes
            super().__delitem__(oldest)

    def __delitem__(self, key) -> None:
        self._bytes -= super().__getitem__(key)[0].nbytes
        super().__delitem__(key)

    def clear(self) -> None:
        super().clear()
        self._bytes = 0

    @property
    def bytes(self) -> int:
        return self._bytes


def _read_audio(
    path: Path, cache: dict[Path, tuple[np.ndarray, int]]
) -> tuple[np.ndarray, int]:
    cached = cache.get(path)
    if cached is not None:
        return cached
    try:
        info = sf.info(str(path))
    except Exception as exc:
        raise PackImportError(f"could not read audio metadata: {exc}") from exc
    if info.frames <= 0 or info.samplerate <= 0:
        raise PackImportError("empty audio file")
    if info.channels > MAX_SOURCE_CHANNELS:
        raise PackImportError(
            f"audio has too many channels ({info.channels}); "
            f"limit is {MAX_SOURCE_CHANNELS}"
        )
    if info.samplerate > MAX_SOURCE_RATE:
        raise PackImportError(
            f"audio sample rate is too high ({info.samplerate}); "
            f"limit is {MAX_SOURCE_RATE}"
        )
    if info.frames / info.samplerate > MAX_SOURCE_SECONDS:
        # Check the duration before decoding: a small compressed file can
        # expand to many hours of PCM and otherwise exhaust memory.
        raise PackImportError(
            f"audio file is longer than {MAX_SOURCE_SECONDS:.0f} seconds"
        )
    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    if data.size == 0 or rate <= 0:
        raise PackImportError("empty audio file")
    if data.shape[1] < 1:
        raise PackImportError("invalid channel count")
    cache[path] = (data, int(rate))
    return cache[path]


def _timing_pairs(value: Any) -> list[tuple[float, float]] | None:
    if not isinstance(value, list):
        return None
    pairs: list[tuple[float, float]] = []
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        try:
            start = float(pair[0])
            end = float(pair[1])
        except (TypeError, ValueError, OverflowError):
            return None
        if not (math.isfinite(start) and math.isfinite(end)):
            return None
        if end <= start:
            continue
        pairs.append((start, end))
    return pairs


def _audio_filename(
    key: str, direction: str, index: int, total: int
) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key).strip("._-") or "key"
    suffix = "" if direction == "down" else "-up"
    if total > 1:
        suffix += f"-{index + 1}"
    return f"{safe}{suffix}.wav"


def _unique_audio_filename(filename: str, used: set[str]) -> str:
    """Return a filename unused in ``used`` and record it.

    Different definition keys can collapse to the same sanitized filename
    (``a`` and ``a!``), and a key can already look like the previous fallback
    (``a-1``). Re-check every candidate instead of accepting a second collision.
    """
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    candidate = filename
    counter = 1
    while candidate in used:
        candidate = f"{stem}-{counter}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


def _add_category_groups(sounds: dict[str, dict[str, list[str]]]) -> None:
    for category, keys in CATEGORY_KEY_GROUPS.items():
        paths: list[str] = []
        for key in keys:
            entry = sounds.get(key)
            if entry:
                paths.extend(entry["down"])
        if paths:
            sounds.setdefault(category, {"down": paths, "up": []})

    regular: list[str] = []
    for key in REGULAR_KEY_NAMES:
        entry = sounds.get(key)
        if entry:
            regular.extend(entry["down"])
    if regular:
        sounds["regular"] = {"down": regular, "up": []}
    else:
        all_down = [
            path
            for entry in sounds.values()
            for path in entry["down"]
            if path not in regular
        ]
        if all_down:
            sounds["default"] = {"down": all_down, "up": []}


def _write_import_metadata(
    output: Path,
    preview: ImportPreview,
    zip_path: Path | None,
    sounds: dict[str, dict[str, list[str]]],
    config: dict[str, Any],
    warnings: list[str],
    *,
    source_kind: str = "Community V2",
    changes: str = (
        "Converted each key's timing segment to a WAV file. Key-down "
        "segments are used for playback; key-up segments are stored for "
        "future use. Samples are normalized at load time by MechKeys."
    ),
) -> None:
    options = config.get("options")
    if not isinstance(options, dict):
        options = {}
    gain = options.get("recommended_volume", 1.0)
    if isinstance(gain, bool) or not isinstance(gain, (int, float)):
        gain = 1.0
    else:
        gain = float(gain)
        if not math.isfinite(gain):
            gain = 1.0
    gain = min(4.0, max(0.0, gain))
    random_pitch = options.get("random_pitch")
    pitch_variation = 0.05 if random_pitch is True else 0.0 if random_pitch is False else None

    pack = {
        "schema": 1,
        "id": preview.pack_id,
        "name": preview.name,
        "brand": "Imported",
        "switch": "",
        "type": "",
        "description": _string(config.get("description"))
        or "Imported community sound pack.",
        "author": preview.author,
        "license": preview.license,
        "license_url": _license_url(preview.license),
        "source": preview.source,
        "version": preview.version,
        "normalize": "pack",
        "gain": gain,
        "pitch_variation": pitch_variation,
        "sounds": sounds,
    }
    (output / "pack.json").write_text(
        json.dumps(pack, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (output / "mechvibes-config.json").write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    _write_source_and_notices(
        output,
        preview,
        zip_path,
        warnings,
        kind=source_kind,
        changes=changes,
    )


# -------------------------------------------------------------- native copy


def _manifest_path_key(value: str) -> str:
    """Normalize a manifest audio path for comparison.

    Pack authors on Windows sometimes use backslashes or a ``./`` prefix.
    The loader accepts those forms, so the conversion rewriter must match them
    too, and must not depend on filename case (Windows packs are commonly
    written on a case-insensitive filesystem).
    """
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.casefold()


def _rewrite_manifest_audio(path: Path, mapping: dict[str, str]) -> bool:
    """Update audio paths in a manifest after compressed files became WAV."""
    if not mapping or not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False

    changed = False
    normalized = {_manifest_path_key(key): value for key, value in mapping.items()}

    def visit(value: Any) -> Any:
        nonlocal changed
        if isinstance(value, str):
            replacement = mapping.get(value)
            if replacement is None:
                replacement = normalized.get(_manifest_path_key(value))
            if replacement is not None:
                changed = True
                return replacement
            return value
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, dict):
            return {key: visit(item) for key, item in value.items()}
        return value

    updated = visit(data)
    if changed:
        try:
            path.write_text(
                json.dumps(updated, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError:
            return False
    return changed


def _copy_native_pack(
    root: Path,
    output: Path,
    preview: ImportPreview,
    zip_path: Path | None,
    warnings: list[str],
) -> None:
    _validate_folder_source(root)
    has_audio = False
    converted: dict[str, str] = {}
    output_seconds = 0.0
    output_files = 0
    output_bytes = 0
    files = sorted(
        (path for path in root.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(root).as_posix().casefold(),
    )
    # Audio that is copied verbatim keeps its name. Reserve those paths before
    # converting anything so a compressed source (a.flac) can never overwrite a
    # same-stem WAV that is also part of the pack.
    reserved: set[str] = set()
    for path in files:
        relative = path.relative_to(root)
        extension = path.suffix.casefold()
        allowed = (
            extension in ALLOWED_EXTENSIONS
            or path.name.casefold() in ALLOWED_BARE_NAMES
        )
        if allowed and not (
            extension in AUDIO_EXTENSIONS and extension not in {".wav", ".wave"}
        ):
            reserved.add(_manifest_path_key(relative.as_posix()))
    claimed: set[str] = set()

    def unique_destination(desired: Path) -> Path:
        candidate = desired
        counter = 1
        while True:
            key = _manifest_path_key(candidate.as_posix())
            if key not in reserved and key not in claimed:
                claimed.add(key)
                return candidate
            candidate = desired.with_name(
                f"{desired.stem}-{counter}{desired.suffix}"
            )
            counter += 1

    for path in files:
        relative = path.relative_to(root)
        if _is_link(path):
            warnings.append(f"{relative.as_posix()}: skipped symlink/reparse point")
            continue
        extension = path.suffix.casefold()
        if extension in AUDIO_EXTENSIONS:
            has_audio = True
        if (
            extension not in ALLOWED_EXTENSIONS
            and path.name.casefold() not in ALLOWED_BARE_NAMES
        ):
            continue

        if extension in AUDIO_EXTENSIONS and extension not in {".wav", ".wave"}:
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    raise PackImportError("file is too large to convert")
                info = sf.info(str(path))
                if info.frames <= 0 or info.samplerate <= 0:
                    raise PackImportError("empty audio file")
                if info.channels > MAX_SOURCE_CHANNELS:
                    raise PackImportError(
                        f"audio has too many channels ({info.channels}); "
                        f"limit is {MAX_SOURCE_CHANNELS}"
                    )
                if info.samplerate > MAX_SOURCE_RATE:
                    raise PackImportError(
                        f"audio sample rate is too high ({info.samplerate}); "
                        f"limit is {MAX_SOURCE_RATE}"
                    )
                if info.frames / info.samplerate > MAX_SOURCE_SECONDS:
                    raise PackImportError(
                        "audio file is longer than "
                        f"{MAX_SOURCE_SECONDS:.0f} seconds"
                    )
                duration = info.frames / info.samplerate
                if output_seconds + duration > MAX_OUTPUT_SECONDS:
                    raise PackImportError(
                        "pack's converted audio would exceed "
                        f"{MAX_OUTPUT_SECONDS:.0f} seconds"
                    )
                data, rate = sf.read(str(path), dtype="float32", always_2d=True)
                if data.size == 0 or rate <= 0:
                    raise PackImportError("empty audio file")
                if not np.isfinite(data).all():
                    data = np.nan_to_num(
                        data, nan=0.0, posinf=0.0, neginf=0.0
                    )
                relative_destination = unique_destination(
                    relative.with_suffix(".wav")
                )
                destination = output / relative_destination
                destination.parent.mkdir(parents=True, exist_ok=True)
                sf.write(str(destination), data, rate, subtype="PCM_16")
                output_files, output_bytes = _account_output(
                    destination, output_files, output_bytes
                )
                output_seconds += duration
                converted[relative.as_posix()] = relative_destination.as_posix()
                continue
            except Exception as exc:
                warnings.append(
                    f"{relative.as_posix()}: could not convert to WAV ({exc}); "
                    "keeping the original file"
                )

        relative_destination = relative
        claimed.add(_manifest_path_key(relative_destination.as_posix()))
        destination = output / relative_destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        output_files, output_bytes = _account_output(
            destination, output_files, output_bytes
        )

    if not has_audio:
        raise PackImportError("Native packs must contain at least one audio file")

    for manifest_name in ("pack.json", "config.json"):
        _rewrite_manifest_audio(output / manifest_name, converted)

    if not (output / "pack.json").is_file() and not (output / "config.json").is_file():
        pack = {
            "schema": 1,
            "id": preview.pack_id,
            "name": preview.name,
            "brand": "Imported",
            "switch": "",
            "type": "",
            "description": "Imported WAV sound pack.",
            "author": preview.author,
            "license": preview.license,
            "license_url": _license_url(preview.license),
            "source": preview.source,
            "version": preview.version,
            "normalize": "pack",
            "gain": 1.0,
        }
        (output / "pack.json").write_text(
            json.dumps(pack, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    _write_source_and_notices(
        output,
        preview,
        zip_path,
        warnings,
        kind="native audio pack",
        changes=(
            f"Converted {len(converted)} compressed audio file(s) to 16-bit WAV "
            "and updated manifest paths."
            if converted
            else "Imported without audio conversion."
        ),
    )


def _write_source_and_notices(
    output: Path,
    preview: ImportPreview,
    zip_path: Path | None,
    warnings: list[str],
    *,
    kind: str,
    changes: str,
) -> None:
    imported_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    if zip_path is not None:
        digest = preview.source_hash or hashlib.sha256(
            zip_path.read_bytes()
        ).hexdigest()
        safe_zip_name = _clean_text(zip_path.name)[:200]
        origin_lines = (
            f"Original ZIP: {safe_zip_name}\n"
            f"Original SHA-256: {digest}\n"
        )
        origin_label = f"`{safe_zip_name}`"
    else:
        # Do not bake the user's absolute local path into a pack that may be
        # shared; the folder name is enough provenance.
        origin_lines = f"Original folder: {preview.path.name}\n"
        origin_label = f"folder `{preview.path.name}`"
    source_text = (
        f"Pack: {preview.name}\n"
        f"Author: {preview.author}\n"
        f"License: {preview.license}\n"
        f"Source: {preview.source}\n"
        f"Format: {kind}\n"
        f"{origin_lines}"
        f"Source SHA-256: {preview.source_hash or '(not recorded)'}\n"
        f"Imported at: {imported_at}\n"
    )
    (output / "SOURCE.txt").write_text(source_text, encoding="utf-8")

    attribution = (
        f"# {preview.name}\n\n"
        f"- Author: {preview.author}\n"
        f"- License: {preview.license}\n"
        f"- Source: {preview.source}\n"
        f"- Imported by MechKeys from {origin_label}\n\n"
        f"## Changes\n\n{changes}\n"
    )
    if warnings:
        attribution += "\n## Import warnings\n\n" + "\n".join(
            f"- {warning}" for warning in warnings
        ) + "\n"
    (output / "IMPORT-NOTES.md").write_text(attribution, encoding="utf-8")
    if not (output / "ATTRIBUTION.md").is_file():
        (output / "ATTRIBUTION.md").write_text(attribution, encoding="utf-8")

    if not any(
        (output / name).is_file()
        for name in (
            "LICENSE",
            "LICENSE.txt",
            "LICENCE",
            "LICENCE.txt",
            "COPYING",
            "COPYING.txt",
            "NOTICE",
            "NOTICE.txt",
        )
    ):
        license_text = (
            f"License: {preview.license}\n"
            f"Author: {preview.author}\n"
            f"Source: {preview.source}\n"
        )
        url = _license_url(preview.license)
        if url:
            license_text += f"License URL: {url}\n"
        license_text += (
            "\nThis pack was imported locally by the user. See the original "
            "source for the complete license text and attribution.\n"
        )
        (output / "LICENSE.txt").write_text(license_text, encoding="utf-8")
