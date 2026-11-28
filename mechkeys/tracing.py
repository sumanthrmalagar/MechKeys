"""Opt-in latency tracing for the input -> router -> audio queue path.

Tracing is off by default and costs one boolean check when disabled. When it
is enabled, hot paths only push small records onto a queue; a dedicated writer
thread owns formatting and file I/O.

The trace records opaque event identifiers and hop timings only.  It never
writes physical key names or typed characters.  The log is local and opt-in.
"""

from __future__ import annotations

import itertools
import logging
import os
import queue
import re
import tempfile
import threading
import time as _time
from pathlib import Path
from typing import Callable, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

SLOW_HOP_MS = 50.0
# A stalled writer (disk busy, antivirus) must not let the queue grow with
# every key press. Tracing is diagnostic, so dropping records is acceptable.
TRACE_QUEUE_MAX = 4096

_enabled = False
_lock = threading.Lock()
_queue: queue.Queue[tuple[str, str, float, float]] | None = None
_writer: threading.Thread | None = None
_origin = _time.perf_counter()
_stop = threading.Event()
_trace_path: Path | None = None
_dropped = 0
_event_ids = itertools.count(1)
_event_ids_lock = threading.Lock()
# A disabled writer may still be draining after its join timeout. A unique
# file per enable keeps those late records out of the next trace session.
_trace_serial = itertools.count(1)
_EVENT_TOKEN = re.compile(r"^e[0-9]{1,12}$")


def _safe_token(token: str | None) -> str:
    """Only opaque event IDs may reach a trace file or log record."""
    if isinstance(token, str) and _EVENT_TOKEN.fullmatch(token):
        return token
    return "-"


def new_event_id() -> str:
    """Return an opaque, monotonically increasing event identifier.

    This identifier correlates the hops of one input event without revealing
    which key produced it.
    """
    with _event_ids_lock:
        return f"e{next(_event_ids)}"


def trace_path() -> Path | None:
    """The current trace file, or None when tracing is off."""
    return _trace_path


def enabled() -> bool:
    return _enabled


def dropped() -> int:
    """Records discarded because the trace writer could not keep up."""
    return _dropped


def _trace_directory() -> Path:
    """Prefer the per-user state directory; fall back to the temp directory."""
    try:
        from .utils import local_appdata_dir

        folder = local_appdata_dir(create=True) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        return folder
    except OSError:
        return Path(tempfile.gettempdir())


def _open_trace_file(path: Path):
    """Create the trace file with owner-only permissions when supported."""
    if hasattr(os, "open"):
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(path, flags, 0o600)
        return os.fdopen(fd, "w", encoding="utf-8", buffering=1)
    return path.open("w", encoding="utf-8", buffering=1)


def _writer_loop(records: queue.Queue) -> None:
    pending: dict[str, dict[str, float]] = {}
    path = _trace_path
    handle = None
    if path is not None:
        try:
            handle = _open_trace_file(path)
            handle.write("# millis\tpoint\tevent\tduration_ms\n")
        except OSError:
            handle = None
    while True:
        try:
            point, token, at_ms, dur_ms = records.get(timeout=0.5)
        except queue.Empty:
            if _stop.is_set():
                break
            continue
        if point == "__stop__":
            break
        if handle is not None:
            try:
                handle.write(f"{at_ms:.3f}\t{point}\t{token or '-'}\t{dur_ms:.3f}\n")
            except OSError:
                handle = None

        entry = pending.setdefault(
            token,
            {"worker": 0.0, "router": 0.0, "queued": 0.0, "queued_at": 0.0},
        )
        if point == "worker_recv":
            entry["worker"] = at_ms
        elif point == "router":
            entry["router"] = at_ms
        elif point == "queued":
            entry["queued"] = at_ms
            entry["queued_at"] = dur_ms
            start = entry["worker"] or entry["router"] or at_ms
            total = at_ms - start
            hops = []
            if entry["worker"]:
                hops.append(f"worker->router={entry['router'] - entry['worker']:.1f}ms")
            if entry["router"]:
                hops.append(f"router->queue={at_ms - entry['router']:.1f}ms")
            hops.append(f"audio_play={dur_ms:.1f}ms")
            line = (
                f"TRACE event={token or '-'} total={total:.1f}ms  "
                + "  ".join(hops)
            )
            if total >= SLOW_HOP_MS:
                line += "  <== SLOW"
            log.info("%s", line)
            pending.pop(token, None)
        if len(pending) > 128:
            for old_key in list(pending)[:64]:
                pending.pop(old_key, None)
    if handle is not None:
        try:
            handle.close()
        except OSError:
            pass


def set_enabled(value: bool) -> None:
    """Turn tracing on/off. Safe to call from the tray, config watcher or CLI."""
    global _enabled, _queue, _writer, _trace_path, _stop, _dropped
    value = bool(value)
    with _lock:
        if value == _enabled:
            return
        if value:
            _stop.clear()
            _dropped = 0
            # Always use a fresh queue. A previous writer may not have consumed
            # its __stop__ sentinel before the join timed out; reusing the queue
            # would make the new writer stop immediately.
            _queue = queue.Queue(maxsize=TRACE_QUEUE_MAX)
            _trace_path = (
                _trace_directory()
                / f"mechkeys-trace-{os.getpid()}-{next(_trace_serial)}.log"
            )
            _writer = threading.Thread(
                target=_writer_loop,
                args=(_queue,),
                name="MechKeysTraceWriter",
                daemon=True,
            )
            _writer.start()
            _enabled = True
            log.info("Latency tracing enabled: %s", _trace_path)
        else:
            _enabled = False
            _stop.set()
            if _queue is not None:
                try:
                    _queue.put_nowait(("__stop__", "", 0.0, 0.0))
                except Exception:
                    # A full queue still stops: the writer drains it and then
                    # exits on the _stop flag.
                    pass
            writer = _writer
            _writer = None
            if writer is not None and writer is not threading.current_thread():
                try:
                    writer.join(timeout=0.5)
                except Exception:
                    pass
            # Keep the last path so the Health panel can still open the file
            # after tracing is switched off.


def record(point: str, token: str | None, dur_ms: float = 0.0) -> None:
    """Record one instant or duration. No-op when tracing is off.

    ``token`` must be an opaque event identifier (see :func:`new_event_id`)
    or ``None`` -- never a physical key name or typed character.
    """
    global _dropped
    if not _enabled:
        return
    sink = _queue
    if sink is None:
        return
    at_ms = (_time.perf_counter() - _origin) * 1000.0
    try:
        sink.put_nowait((point, _safe_token(token), at_ms, float(dur_ms)))
    except queue.Full:
        _dropped += 1
    except Exception:
        pass


def time(point: str, token: str | None, func: Callable[[], T]) -> T:
    """Run ``func`` and record its duration when tracing is enabled."""
    if not _enabled:
        return func()
    started = _time.perf_counter()
    result = func()
    record(point, token, (_time.perf_counter() - started) * 1000.0)
    return result


def init_from_environment() -> None:
    set_enabled(os.environ.get("MECHKEYS_TRACE", "").strip() == "1")


def shutdown() -> None:
    set_enabled(False)
