"""A tiny local control channel between the CLI and the running tray app.

Commands are small JSON files in a per-user inbox; the tray app processes them
and writes a result file to the outbox. This avoids opening a network port and
works the same way on Windows and Linux. The directory lives under the user's
local MechKeys data, so only the same user can write commands.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from .utils import local_appdata_dir

log = logging.getLogger(__name__)

COMMAND_TTL_SECONDS = 120.0
POLL_INTERVAL_SECONDS = 0.15
# Command/result files are small JSON documents. Cap them so a same-user
# process cannot make the tray app allocate an unbounded string on every poll.
MAX_CONTROL_BYTES = 1 * 1024 * 1024
MAX_ACTION_CHARS = 64
_COMMAND_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# Orphan cleanup walks both folders. Expired files only need to disappear
# within the command TTL, so scanning for them on every poll is wasted I/O.
CLEANUP_INTERVAL_SECONDS = 30.0
# Completed command IDs are remembered so a caller that timed out can ask what
# happened before repeating a non-idempotent action (toggle, next pack/profile).
PROCESSED_KEEP = 256
COMMAND_STATUS_ACTION = "__command_status"


def control_dir(create: bool = True) -> Path:
    path = local_appdata_dir(create=create) / "control"
    if create:
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            # Let the caller surface a useful error when it writes the file.
            pass
    return path


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _inbox() -> Path:
    return _private_dir(control_dir() / "inbox")


def _outbox() -> Path:
    return _private_dir(control_dir() / "outbox")


def _valid_command_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_COMMAND_ID.fullmatch(value))


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    encoded = payload.encode("utf-8")
    if len(encoded) > MAX_CONTROL_BYTES:
        raise OSError(f"Control payload is larger than {MAX_CONTROL_BYTES} bytes")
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


def _cleanup(directory: Path, max_age: float = COMMAND_TTL_SECONDS) -> None:
    """Remove orphaned command/result files without failing the caller."""
    cutoff = time.time() - max_age
    try:
        files = list(directory.iterdir())
    except OSError:
        return
    for path in files:
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def send_action(
    action: str,
    *,
    timeout: float = 2.0,
    command_id: str | None = None,
    keep_on_timeout: bool = False,
    **payload: Any,
) -> dict[str, Any] | None:
    """Send a command to the running app.

    Returns the result dict, or ``None`` when no app answered in time. The
    caller can then fall back to editing config.json for idempotent actions.

    ``command_id`` lets the caller ask the app later whether this exact command
    ran (see :func:`query_command`). ``keep_on_timeout`` leaves the command file
    in place so a non-idempotent action is still applied once when the app is
    merely busy; the caller must then report "queued" rather than "done".
    """
    if not isinstance(action, str) or not action:
        raise ValueError("action must be a non-empty string")
    if len(action) > MAX_ACTION_CHARS:
        raise ValueError(f"action must be at most {MAX_ACTION_CHARS} characters")
    command_id = command_id or uuid.uuid4().hex
    if not _valid_command_id(command_id):
        raise ValueError("command_id contains unsafe characters")
    command = {
        "id": command_id,
        "action": action,
        "payload": payload,
        "created": time.time(),
    }
    inbox = _inbox()
    outbox = _outbox()
    name = f"{time.time_ns():020d}-{command_id}.json"
    command_path = inbox / name
    try:
        _atomic_write_json(command_path, command)
    except OSError as exc:
        log.warning("Could not write control command: %s", exc)
        raise OSError(f"Could not write control command: {exc}") from exc

    deadline = time.monotonic() + max(0.0, timeout)
    result_path = outbox / f"{command_id}.json"
    try:
        while time.monotonic() < deadline:
            try:
                if result_path.stat().st_size > MAX_CONTROL_BYTES:
                    return {"ok": False, "message": "Control response is too large"}
                raw = result_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                time.sleep(0.05)
                continue
            except OSError:
                time.sleep(0.05)
                continue
            try:
                result = json.loads(raw)
            except json.JSONDecodeError:
                result = {"ok": False, "message": "Invalid control response"}
            if isinstance(result, dict):
                return result
            return {"ok": False, "message": "Invalid control response"}
        return None
    finally:
        try:
            result_path.unlink(missing_ok=True)
        except OSError:
            pass
        if not keep_on_timeout:
            try:
                command_path.unlink(missing_ok=True)
            except OSError:
                pass
        _cleanup(inbox)
        _cleanup(outbox)


def query_command(command_id: str, *, timeout: float = 1.5) -> dict[str, Any] | None:
    """Ask the running app whether ``command_id`` was processed.

    The returned payload (``data``) has ``processed`` and, when known,
    ``in_flight`` plus the original ``result``.
    """
    if not command_id:
        return None
    return send_action(
        COMMAND_STATUS_ACTION, timeout=timeout, target=command_id
    )


def _result(command_id: str, ok: bool, message: str, data: Any = None) -> dict[str, Any]:
    return {
        "id": command_id,
        "ok": bool(ok),
        "message": message,
        "data": data,
        "finished": time.time(),
    }


class ControlServer:
    """Processes command files while the tray app is running."""

    def __init__(
        self,
        handler: Callable[[str, dict[str, Any]], Any],
        stop_event: threading.Event | None = None,
    ):
        self._handler = handler
        self._stop = stop_event or threading.Event()
        self._thread: threading.Thread | None = None
        # Resolving (and creating) the folders costs several milliseconds on
        # Windows, so do it once instead of on every 150 ms poll.
        self._inbox: Path | None = None
        self._outbox: Path | None = None
        self._last_cleanup = 0.0
        # Completed IDs are kept in memory only; they answer a caller that
        # timed out moments ago, not a question about a previous app session.
        self._journal_lock = threading.Lock()
        self._in_progress: dict[str, float] = {}
        self._processed: OrderedDict[str, dict[str, Any]] = OrderedDict()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _paths(self) -> tuple[Path, Path]:
        """Return the queue folders, creating them only on first use."""
        if self._inbox is None or self._outbox is None:
            try:
                self._inbox = _inbox()
                self._outbox = _outbox()
            except OSError:
                # A locked-down or read-only profile must not abort startup.
                # poll_once retries creation when the folder is missing.
                root = control_dir(create=False)
                self._inbox = self._inbox or root / "inbox"
                self._outbox = self._outbox or root / "outbox"
        return self._inbox, self._outbox

    def start(self) -> None:
        if self.running:
            return
        self._paths()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="MechKeysControl", daemon=True
        )
        self._thread.start()
        log.info("Local control channel started at %s", control_dir(create=False))

    def stop(self, *, timeout: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            try:
                thread.join(timeout=max(0.0, timeout))
            except Exception:
                pass

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("Control channel failed")
            self._stop.wait(POLL_INTERVAL_SECONDS)

    def poll_once(self) -> int:
        """Process all waiting commands. Returns the number handled."""
        inbox, outbox = self._paths()
        paths: list[Path] = []
        try:
            with os.scandir(inbox) as entries:
                for entry in entries:
                    if not entry.name.endswith(".json"):
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_file() and entry.stat().st_size <= MAX_CONTROL_BYTES:
                            paths.append(Path(entry.path))
                    except OSError:
                        continue
        except FileNotFoundError:
            # The folder was removed while running; recreate it on the next
            # poll instead of paying mkdir on every poll.
            self._inbox = None
            return 0
        except OSError:
            return 0
        paths.sort()
        handled = 0
        for path in paths:
            if self._stop.is_set():
                break
            try:
                raw = path.read_text(encoding="utf-8")
                command = json.loads(raw)
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("Ignoring invalid control file %s: %s", path.name, exc)
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue

            raw_command_id = command.get("id") if isinstance(command, dict) else None
            if not _valid_command_id(raw_command_id):
                # Never let a command file choose an outbox path. A malformed id
                # gets a fresh UUID and an error result instead of a traversal.
                rejected_id = uuid.uuid4().hex
                result = _result(rejected_id, False, "Invalid command id")
                if not self._write_result(outbox / f"{rejected_id}.json", result):
                    # Leave the command in place so a transient disk problem can
                    # be retried instead of silently losing the error response.
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                handled += 1
                continue
            command_id = str(raw_command_id)
            result_path = outbox / f"{command_id}.json"
            if self._result_is_current(result_path, path):
                # A previous attempt wrote the result but crashed or failed to
                # unlink the command. Never repeat a non-idempotent action just
                # because the inbox cleanup did not finish.
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                handled += 1
                continue

            created = command.get("created") if isinstance(command, dict) else None
            if isinstance(created, (int, float)) and time.time() - created > COMMAND_TTL_SECONDS:
                result = _result(command_id, False, "Command expired")
            else:
                action = command.get("action") if isinstance(command, dict) else None
                payload = command.get("payload") if isinstance(command, dict) else None
                if not isinstance(action, str) or not action:
                    result = _result(command_id, False, "Missing action")
                elif action == COMMAND_STATUS_ACTION:
                    target = (
                        str(payload.get("target", ""))
                        if isinstance(payload, dict)
                        else ""
                    )
                    result = self._command_status(command_id, target)
                else:
                    journaled = self._journaled_result(command_id)
                    if journaled is not None:
                        # The action already ran but its result could not be
                        # written. Retry only the result write.
                        result = journaled
                    else:
                        self._mark_started(command_id)
                        try:
                            result = self._invoke(
                                command_id,
                                action,
                                payload if isinstance(payload, dict) else {},
                            )
                            self.remember_result(command_id, result)
                        finally:
                            self._mark_finished(command_id)
            if not self._write_result(result_path, result):
                # Keep the command file. The in-memory journal makes the next
                # poll retry the write without invoking the action again.
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            handled += 1
        now = time.monotonic()
        if now - self._last_cleanup >= CLEANUP_INTERVAL_SECONDS:
            self._last_cleanup = now
            _cleanup(inbox)
            _cleanup(outbox)
        return handled

    @staticmethod
    def _result_is_current(result_path: Path, command_path: Path) -> bool:
        """Return True when a result was written for this command already."""
        try:
            return (
                result_path.stat().st_mtime_ns >= command_path.stat().st_mtime_ns
            )
        except OSError:
            return False

    @staticmethod
    def _write_result(result_path: Path, result: dict[str, Any]) -> bool:
        try:
            _atomic_write_json(result_path, result)
            return True
        except OSError as exc:
            log.warning("Could not write control result: %s", exc)
            return False

    def _journaled_result(self, command_id: str) -> dict[str, Any] | None:
        with self._journal_lock:
            return self._processed.get(command_id)

    def _mark_started(self, command_id: str) -> None:
        with self._journal_lock:
            self._in_progress[command_id] = time.monotonic()

    def _mark_finished(self, command_id: str) -> None:
        with self._journal_lock:
            self._in_progress.pop(command_id, None)

    def remember_result(self, command_id: str, result: dict[str, Any]) -> None:
        """Record a completed command so a timed-out caller can query it."""
        with self._journal_lock:
            self._processed[command_id] = result
            self._processed.move_to_end(command_id)
            while len(self._processed) > PROCESSED_KEEP:
                self._processed.popitem(last=False)

    def _command_status(self, query_id: str, target: str) -> dict[str, Any]:
        if not target:
            return _result(query_id, False, "Missing command id")
        with self._journal_lock:
            done = self._processed.get(target)
            in_flight = target in self._in_progress
        if done is not None:
            return _result(
                query_id,
                True,
                "Command processed",
                {"processed": True, "in_flight": False, "result": done},
            )
        if in_flight:
            return _result(
                query_id,
                True,
                "Command is still running",
                {"processed": False, "in_flight": True},
            )
        return _result(
            query_id,
            True,
            "Command was not processed",
            {"processed": False, "in_flight": False},
        )

    def _invoke(
        self, command_id: str, action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            response = self._handler(action, payload)
        except Exception as exc:
            log.exception("Control action %r failed", action)
            return _result(command_id, False, str(exc))
        if isinstance(response, dict):
            ok = bool(response.get("ok", True))
            message = str(response.get("message", "OK"))
            data = response.get("data")
            if data is None:
                data = {
                    key: value
                    for key, value in response.items()
                    if key not in ("ok", "message", "data")
                } or None
            return _result(command_id, ok, message, data)
        if isinstance(response, str):
            return _result(command_id, True, response)
        if response is None:
            return _result(command_id, True, "OK")
        return _result(command_id, True, "OK", response)
