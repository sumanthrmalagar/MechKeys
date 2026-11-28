"""Shared helpers: paths, logging, dialogs and single-instance handling."""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import stat
import subprocess
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "MechKeys"
_MUTEX_NAME = "Local\\MechKeys_7B0E4C2A_SingleInstance"
_mutex_handle: int | None = None
_lock_fd: int | None = None

IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")


class _PrivateRotatingFileHandler(RotatingFileHandler):
    """Rotating log handler that creates new files owner-only on POSIX."""

    def _open(self):
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self.baseFilename, flags, 0o600)
        return os.fdopen(fd, "a", encoding=self.encoding, errors=self.errors)


def base_dir() -> Path:
    """Directory that contains the app (source, one-folder or one-file build)."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # One-file builds embed the packs in _MEIPASS. Prefer that directory
        # over a stale sounds/ folder left next to the exe by an older onedir
        # install; otherwise an upgrade could keep playing retired packs.
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle and (Path(bundle) / "sounds").is_dir():
            return Path(bundle)
        # One-folder builds keep the packs next to the exe.
        return exe_dir
    return Path(__file__).resolve().parent.parent


def _xdg_dir(env_name: str, fallback: str) -> Path:
    value = os.environ.get(env_name)
    if value:
        return Path(value).expanduser()
    return Path.home() / fallback


def portable_dir() -> Path | None:
    """Return the portable data root when portable mode is enabled.

    Portable mode is opt-in and needs no config file:
    - set ``MECHKEYS_PORTABLE=1`` to use ``<app folder>/data``; or set it to a
      folder path to use that folder; or
    - place an empty ``portable.txt`` next to the executable / ``main.py``.
    """
    app_folder = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else base_dir()
    )
    value = os.environ.get("MECHKEYS_PORTABLE", "").strip()
    if value:
        if value.casefold() in {"0", "false", "no", "off"}:
            return None
        if value.casefold() in {"1", "true", "yes", "on"}:
            return app_folder / "data"
        return Path(value).expanduser().resolve()
    if (app_folder / "portable.txt").is_file():
        return app_folder / "data"
    return None


def appdata_dir(create: bool = False) -> Path:
    """Per-user config directory (Windows APPDATA, Linux XDG_CONFIG_HOME)."""
    portable = portable_dir()
    if portable is not None:
        path = portable
    elif IS_WINDOWS:
        root = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        path = root / APP_NAME
    else:
        path = _xdg_dir("XDG_CONFIG_HOME", ".config") / APP_NAME
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir(create: bool = False) -> Path:
    """Per-user data directory for packs and icons."""
    portable = portable_dir()
    if portable is not None:
        path = portable
    elif IS_WINDOWS:
        path = appdata_dir(create=False)
    else:
        path = _xdg_dir("XDG_DATA_HOME", ".local/share") / APP_NAME
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def local_appdata_dir(create: bool = False) -> Path:
    """Per-user state/log directory (Windows LOCALAPPDATA, Linux XDG_STATE_HOME)."""
    portable = portable_dir()
    if portable is not None:
        path = portable
    elif IS_WINDOWS:
        root = Path(
            os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")
        )
        path = root / APP_NAME
    else:
        path = _xdg_dir("XDG_STATE_HOME", ".local/state") / APP_NAME
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def log_file_path() -> Path:
    return local_appdata_dir(create=True) / "logs" / "mechkeys.log"


def setup_logging(debug: bool = False) -> Path:
    """Configure file logging (and console logging when one exists).

    Raises ``OSError`` when the log location cannot be created or opened. The
    CLI wraps this call so a read-only or full profile produces a visible
    message instead of a silent exit.
    """
    path = log_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)

    # Avoid duplicate handlers when cli() is called more than once in tests.
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    # Older builds logged physical key names at debug level and wrote them to
    # opt-in trace files.  Remove that legacy data before opening a new log.
    # Failures are non-fatal: a locked/read-only log must not block startup.
    try:
        from .privacy import purge_legacy_trace_files, scrub_log_files

        scrub_log_files(path)
        purge_legacy_trace_files(path.parent)
    except Exception:
        logging.getLogger(__name__).debug(
            "Could not scrub legacy logs", exc_info=True
        )

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = _PrivateRotatingFileHandler(
        path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)

    logging.captureWarnings(True)
    return path


def install_exception_hooks() -> None:
    """Log uncaught main-thread and worker-thread exceptions.

    ``pythonw.exe`` and the VBS launcher have no stderr, so the default
    ``threading.excepthook`` output is invisible. Routing both hooks through
    the logging module puts the traceback in ``mechkeys.log`` and keeps the
    watcher/worker failures diagnosable.
    """
    previous_hook = sys.excepthook
    previous_thread_hook = getattr(threading, "excepthook", None)

    def handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc_value, exc_tb)
            return
        logging.getLogger(__name__).critical(
            "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
        )

    def handle_thread_exception(args) -> None:
        if issubclass(args.exc_type, SystemExit):
            if previous_thread_hook is not None:
                previous_thread_hook(args)
            return
        logging.getLogger(__name__).error(
            "Uncaught exception in thread %s",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    if sys.excepthook is not handle_exception:
        sys.excepthook = handle_exception
    if previous_thread_hook is not None:
        threading.excepthook = handle_thread_exception


def instance_running() -> bool:
    """Return True when another MechKeys process owns the single-instance lock.

    Unlike :func:`acquire_single_instance`, this probe never takes ownership, so
    the CLI can ask "is the tray app alive?" without preventing the current
    process from starting one later.
    """
    if not IS_WINDOWS:
        import fcntl

        try:
            path = _linux_lock_path()
        except OSError:
            return False
        fd = _open_linux_lock(path, create=False)
        if fd is None:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            return False
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        return False
    try:
        return ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    finally:
        kernel32.CloseHandle(handle)


def _tk_dialog(kind: str, text: str, title: str) -> bool:
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            if kind == "error":
                messagebox.showerror(title, text, parent=root)
                return False
            if kind == "question":
                return bool(messagebox.askyesno(title, text, parent=root))
            messagebox.showinfo(title, text, parent=root)
            return False
        finally:
            root.destroy()
    except Exception:
        logging.getLogger(__name__).exception("Could not show dialog: %s", text)
        return False


def _zenity(kind: str, text: str, title: str) -> bool | None:
    if not shutil.which("zenity"):
        return None
    args = ["zenity", f"--{kind}", f"--title={title}", f"--text={text}"]
    if kind == "question":
        args.extend(["--ok-label=Yes", "--cancel-label=No"])
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if kind == "question":
            return result.returncode == 0
        return None if result.returncode != 0 else False
    except Exception:
        return None


def show_message(text: str, title: str = APP_NAME, error: bool = False) -> None:
    """Show a native message box (safe to call from any thread)."""
    kind = "error" if error else "info"
    if IS_LINUX:
        if _zenity(kind, str(text), str(title)) is None:
            _tk_dialog(kind, str(text), str(title))
        return
    if not IS_WINDOWS:
        _tk_dialog(kind, str(text), str(title))
        return

    flags = 0x00000040 | 0x00010000  # MB_ICONINFORMATION | MB_SETFOREGROUND
    if error:
        flags = 0x00000010 | 0x00010000  # MB_ICONERROR | MB_SETFOREGROUND
    try:
        ctypes.windll.user32.MessageBoxW(None, str(text), str(title), flags)
    except Exception:
        logging.getLogger(__name__).exception("Could not show message box: %s", text)


def ask_yes_no(text: str, title: str = APP_NAME) -> bool:
    """Show a native Yes/No message box. Returns True for Yes."""
    if IS_LINUX:
        answer = _zenity("question", str(text), str(title))
        if answer is not None:
            return answer
        return _tk_dialog("question", str(text), str(title))
    if not IS_WINDOWS:
        return _tk_dialog("question", str(text), str(title))

    flags = 0x00000004 | 0x00000020 | 0x00010000  # YESNO | QUESTION | SETFOREGROUND
    try:
        return ctypes.windll.user32.MessageBoxW(None, str(text), str(title), flags) == 6
    except Exception:
        logging.getLogger(__name__).exception(
            "Could not show confirmation box: %s", text
        )
        return False


def _linux_lock_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / f"{APP_NAME.lower()}-{os.getuid()}.lock"
    # A shared /tmp path is vulnerable to a pre-created symlink.  The per-user
    # state directory has the same single-instance semantics and is private.
    return local_appdata_dir(create=True) / f"{APP_NAME.lower()}-{os.getuid()}.lock"


def _open_linux_lock(path: Path, create: bool) -> int | None:
    """Open the single-instance lock without following symlinks."""
    flags = os.O_RDWR | (os.O_CREAT if create else 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    return fd


def acquire_single_instance() -> bool:
    """Return True if this is the only running instance."""
    global _mutex_handle, _lock_fd

    if not IS_WINDOWS:
        import fcntl

        if _lock_fd is not None:
            return True
        try:
            path = _linux_lock_path()
        except OSError:
            return True
        fd = _open_linux_lock(path, create=True)
        if fd is None:
            # Do not block startup just because the lock location is unusable
            # or has been replaced by a symlink.
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        try:
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode("ascii"))
        except OSError:
            pass
        _lock_fd = fd
        return True

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    if _mutex_handle is not None:
        return True
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        # If the mutex cannot be created, don't prevent the app from running.
        return True

    ERROR_ALREADY_EXISTS = 183
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False

    _mutex_handle = handle
    return True


def enable_dpi_awareness() -> None:
    """Opt into per-monitor DPI awareness before creating any Tk window."""
    if not IS_WINDOWS:
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        logging.getLogger(__name__).debug(
            "Could not enable DPI awareness", exc_info=True
        )


def open_path(path: Path) -> None:
    """Open a file/folder with the user's default application."""
    if IS_WINDOWS:
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    candidates = ["xdg-open"]
    if shutil.which("gio"):
        candidates.append("gio")
    for command in candidates:
        try:
            if command == "gio":
                subprocess.Popen(
                    [command, "open", str(path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                subprocess.Popen(
                    [command, str(path)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return
        except OSError:
            continue
    raise OSError(f"Could not open {path}")
