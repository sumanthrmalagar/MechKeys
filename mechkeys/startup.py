"""Create/remove the Windows startup and Linux XDG autostart entries."""

from __future__ import annotations

import base64
import logging
import os
import subprocess
import sys
from pathlib import Path

from .utils import APP_NAME, IS_LINUX, base_dir

log = logging.getLogger(__name__)


def _windows_startup_folder() -> Path:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def _windows_programs_folder() -> Path:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def _linux_config_home() -> Path:
    value = os.environ.get("XDG_CONFIG_HOME")
    return Path(value).expanduser() if value else Path.home() / ".config"


def _linux_data_home() -> Path:
    value = os.environ.get("XDG_DATA_HOME")
    return Path(value).expanduser() if value else Path.home() / ".local" / "share"


def startup_shortcut_path() -> Path:
    if IS_LINUX:
        return _linux_config_home() / "autostart" / f"{APP_NAME.lower()}.desktop"
    return _windows_startup_folder() / f"{APP_NAME}.lnk"


def start_menu_shortcut_path() -> Path:
    if IS_LINUX:
        return _linux_data_home() / "applications" / f"{APP_NAME.lower()}.desktop"
    return _windows_programs_folder() / f"{APP_NAME}.lnk"


def is_startup_enabled() -> bool:
    return startup_shortcut_path().exists()


def _launch_target() -> tuple[Path, str]:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve(), ""
    # Do not resolve a virtualenv symlink: on Linux it points at the system
    # interpreter, which does not have the app's dependencies on sys.path.
    executable = Path(sys.executable).absolute()
    pythonw = executable.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else executable
    return launcher, f'"{base_dir() / "main.py"}"'


def _desktop_exec(path: Path, args: str = "") -> str:
    def quote(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'

    command = quote(str(path))
    if args:
        command += " " + args.replace('"', '\\"').replace("%", "%%")
    return command


def _write_desktop(
    path: Path, icon_path: Path | None, *, autostart: bool
) -> Path:
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve()
        exec_line = _desktop_exec(executable)
    else:
        # Keep the virtualenv path instead of following its symlink to the
        # system interpreter.
        executable = Path(sys.executable).absolute()
        script = base_dir() / "main.py"
        exec_line = _desktop_exec(executable) + " " + _desktop_exec(script)

    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        f"Name={APP_NAME}",
        "Comment=System-wide mechanical keyboard sounds",
        f"Exec={exec_line}",
        "Terminal=false",
        "Categories=Utility;",
        "StartupNotify=false",
    ]
    if icon_path and Path(icon_path).exists():
        icon_text = str(icon_path).replace("\n", "").replace("\r", "")
        lines.append(f"Icon={icon_text}")
    if autostart:
        lines.append("X-GNOME-Autostart-enabled=true")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        path.chmod(0o644)
    except OSError:
        pass
    log.info("Created desktop entry %s", path)
    return path


def _ps_quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _shortcut_working_dir() -> Path:
    """A directory that still exists after a one-file build exits."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return base_dir()


def _run_powershell(script: str) -> None:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    powershell = (
        Path(system_root)
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    executable = str(powershell) if powershell.is_file() else "powershell"
    result = subprocess.run(
        [
            executable,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        creationflags=creation_flags,
    )
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "PowerShell failed").strip()
        raise RuntimeError(message)


def _create_shortcut(link_path: Path, icon_path: Path | None) -> Path:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    target, arguments = _launch_target()

    lines = [
        "$ws = New-Object -ComObject WScript.Shell",
        f"$sc = $ws.CreateShortcut({_ps_quote(link_path)})",
        f"$sc.TargetPath = {_ps_quote(target)}",
    ]
    if arguments:
        lines.append(f"$sc.Arguments = {_ps_quote(arguments)}")
    lines.extend(
        [
            f"$sc.WorkingDirectory = {_ps_quote(_shortcut_working_dir())}",
            f"$sc.Description = {_ps_quote('MechKeys - system-wide mechanical keyboard sounds')}",
        ]
    )
    if icon_path and icon_path.exists():
        lines.append(f"$sc.IconLocation = {_ps_quote(icon_path)}")
    lines.extend(
        [
            "$sc.Save()",
            f"if (-not (Test-Path -LiteralPath {_ps_quote(link_path)})) {{ throw 'Shortcut was not created' }}",
        ]
    )
    _run_powershell("\n".join(lines))
    log.info("Created shortcut %s -> %s %s", link_path, target, arguments)
    return link_path


def enable_startup(icon_path: Path | None = None) -> Path:
    if IS_LINUX:
        return _write_desktop(startup_shortcut_path(), icon_path, autostart=True)
    return _create_shortcut(startup_shortcut_path(), icon_path)


def disable_startup() -> None:
    path = startup_shortcut_path()
    try:
        path.unlink(missing_ok=True)
        log.info("Removed startup entry %s", path)
    except OSError as exc:
        raise RuntimeError(f"Could not remove {path}: {exc}") from exc


def create_start_menu_shortcut(icon_path: Path | None = None) -> Path:
    if IS_LINUX:
        return _write_desktop(start_menu_shortcut_path(), icon_path, autostart=False)
    return _create_shortcut(start_menu_shortcut_path(), icon_path)


def remove_start_menu_shortcut() -> None:
    try:
        start_menu_shortcut_path().unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Could not remove application shortcut: {exc}") from exc
