from __future__ import annotations

import argparse
import ctypes
import os
import tkinter as tk
from ctypes import wintypes

from .ui import AutoCleanApp

MUTEX_NAME = "Local\\AutoClean.Windows.Singleton"
ACTIVATE_EVENT_NAME = "Local\\AutoClean.Windows.Activate"
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0


def _windows_api() -> object:
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
    kernel32.SetEvent.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _single_instance(kernel32: object | None = None) -> tuple[object | None, object | None]:
    if os.name != "nt":
        return object(), None
    kernel32 = kernel32 or _windows_api()
    activation_event = kernel32.CreateEventW(None, False, False, ACTIVATE_EVENT_NAME)
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not mutex or kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        if activation_event:
            kernel32.SetEvent(activation_event)
            kernel32.CloseHandle(activation_event)
        if mutex:
            kernel32.CloseHandle(mutex)
        return None, None
    return mutex, activation_event


def _watch_activation(root: tk.Tk, app: AutoCleanApp, activation_event: object | None) -> None:
    if activation_event is None or os.name != "nt" or app.exiting:
        return
    if _windows_api().WaitForSingleObject(activation_event, 0) == WAIT_OBJECT_0:
        app.show_window()
        app._log("检测到重复启动，已从系统托盘恢复窗口。")
    root.after(200, lambda: _watch_activation(root, app, activation_event))


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--skip-startup-cleanup", action="store_true")
    args, _ = parser.parse_known_args()
    mutex, activation_event = _single_instance()
    if mutex is None:
        return
    root = tk.Tk()
    app = AutoCleanApp(root, start_hidden=args.background, skip_startup_cleanup=args.skip_startup_cleanup)
    root.after(200, lambda: _watch_activation(root, app, activation_event))
    root.mainloop()
    if os.name == "nt":
        kernel32 = _windows_api()
        if activation_event:
            kernel32.CloseHandle(activation_event)
        if mutex:
            kernel32.CloseHandle(mutex)
