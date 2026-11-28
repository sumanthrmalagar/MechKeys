import sys


if __name__ == "__main__":
    # The Raw Input helper is spawned on every app start. Handle it before
    # importing the tray app so the worker does not load numpy, PortAudio,
    # pystray and Tk just to listen for keyboard events.
    if "--input-worker" in sys.argv[1:]:
        from .windows_input import run_input_worker, worker_authorized

        if not worker_authorized():
            if sys.stderr is not None:
                sys.stderr.write(
                    "MechKeys input worker is internal; refusing raw output.\n"
                )
            raise SystemExit(2)
        raise SystemExit(run_input_worker())

    from .app import cli

    raise SystemExit(cli())
