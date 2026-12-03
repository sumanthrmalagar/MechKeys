"""MechKeys launcher (source checkout)."""

from __future__ import annotations

import glob
import os
import sys

if sys.platform.startswith("linux"):
    # PyInstaller does not bundle PyGObject; let the app use the
    # distribution's python3-gi so pystray can use the AppIndicator backend.
    for _base in ("/usr/lib", "/usr/local/lib"):
        for _path in glob.glob(os.path.join(_base, "python3*", "dist-packages")):
            if _path not in sys.path:
                sys.path.append(_path)

if (
    getattr(sys, "frozen", False)
    and sys.platform.startswith("win")
    and sys.stdout is None
    and "--input-worker" not in sys.argv[1:]
):
    # GUI-subsystem builds have no console; borrow the parent one for CLI flags.
    # The Raw Input worker must keep its stdout pipe, so it is excluded here.
    import atexit
    import ctypes

    if ctypes.windll.kernel32.AttachConsole(-1):
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)

        def _detach_console_streams() -> None:
            # Detach instead of closing: closing a console handle during
            # shutdown can raise OSError when the parent already went away.
            for stream in (sys.stdout, sys.stderr):
                try:
                    stream.detach()
                except Exception:
                    pass

        atexit.register(_detach_console_streams)

if "--input-worker" in sys.argv[1:]:
    # Keep the worker lightweight: it only needs the input stack, not the tray,
    # PortAudio or the pack library. The raw-key stdout protocol requires
    # MECHKEYS_INPUT_WORKER=1 so a normal `--input-worker` launch refuses to
    # print keys by accident. This is an accident guard, not a security
    # boundary: any process in the same user account can set the variable and
    # read the stream (see SECURITY.md, "Scope").
    from mechkeys.windows_input import run_input_worker, worker_authorized

    if not worker_authorized():
        if sys.stderr is not None:
            sys.stderr.write("MechKeys input worker is internal; refusing raw output.\n")
        sys.exit(2)
    sys.exit(run_input_worker())

from mechkeys.app import cli

if __name__ == "__main__":
    sys.exit(cli())
