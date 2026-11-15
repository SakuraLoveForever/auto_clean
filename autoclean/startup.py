from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

APP_NAME = "AutoClean"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APPROVED_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --background'

    executable = Path(sys.executable)
    pythonw = executable.with_name("pythonw.exe")
    if pythonw.exists():
        executable = pythonw
    entry = Path(__file__).resolve().parent.parent / "app.py"
    return f'"{executable}" "{entry}" --background'


def _is_startup_disabled_by_windows() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN_KEY) as key:
            approval, value_type = winreg.QueryValueEx(key, APP_NAME)
    except FileNotFoundError:
        return False

    # Windows leaves the Run command in place when the startup app is disabled.
    return value_type == winreg.REG_BINARY and isinstance(approval, bytes) and approval[:4] == b"\x03\x00\x00\x00"


def is_startup_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, APP_NAME)
        return bool(value) and not _is_startup_disabled_by_windows()
    except OSError:
        return False


def set_startup(enabled: bool) -> None:
    if os.name != "nt":
        raise OSError("开机自启动仅支持 Windows")
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass

    if enabled and _is_startup_disabled_by_windows():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_NAME)
        except FileNotFoundError:
            pass


def launch_cleanmgr_settings() -> None:
    command = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cleanmgr.exe"), "/sageset:99"]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(command, creationflags=creationflags)
