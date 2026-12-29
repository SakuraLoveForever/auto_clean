"""Request Windows elevation for the bundled, Microsoft-signed RAMMap only."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess

from .catalog import RAMMAP_FLAGS


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _verify_rammap(executable: Path, kernel32: object) -> None:
    system_directory = ctypes.create_unicode_buffer(32768)
    kernel32.GetSystemDirectoryW.argtypes = (wintypes.LPWSTR, wintypes.UINT)
    kernel32.GetSystemDirectoryW.restype = wintypes.UINT
    size = kernel32.GetSystemDirectoryW(system_directory, len(system_directory))
    if not size or size >= len(system_directory):
        raise ctypes.WinError(ctypes.get_last_error())
    powershell = Path(system_directory.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    # The command is fixed. The file path is data in a child-only environment.
    script = r"""$ErrorActionPreference = 'Stop'
$path = $env:AUTOCLEAN_RAMMAP_VERIFY
$signature = Get-AuthenticodeSignature -LiteralPath $path
$version = (Get-Item -LiteralPath $path).VersionInfo
if ($signature.Status -ne 'Valid' -or
    $signature.SignerCertificate.Subject -notmatch '(^|,\s*)CN=Microsoft Corporation(,|$)' -or
    $version.ProductName -notmatch '^RamMap(?:64)?$' -or
    $version.OriginalFilename -notmatch '^RamMap(?:64)?(?:\.exe)?$') { exit 1 }
exit 0
"""
    environment = dict(
        os.environ, AUTOCLEAN_RAMMAP_VERIFY=str(executable),
        PSMODULEPATH=str(powershell.parent / "Modules"),
    )
    completed = subprocess.run(
        [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        env=environment, creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=30,
    )
    if completed.returncode:
        raise OSError("RAMMap 的 Microsoft 签名或程序身份校验失败，未请求管理员权限")


def run_elevated_rammap(executable: Path, flag: str, hide_windows: bool) -> subprocess.CompletedProcess:
    if os.name != "nt" or executable.name.lower() not in {"rammap.exe", "rammap64.exe"}:
        raise OSError("仅支持提升本地 RAMMap 程序")
    if flag not in RAMMAP_FLAGS.values():
        raise ValueError("不支持的 RAMMap 参数")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateProcess.restype = wintypes.BOOL
    shell32.ShellExecuteExW.argtypes = (ctypes.POINTER(SHELLEXECUTEINFOW),)
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    ole32.CoInitializeEx.restype = wintypes.LONG
    ole32.CoUninitialize.argtypes = ()
    ole32.CoUninitialize.restype = None

    # Share reads only, so verification and launch cannot race with replacement.
    locked_file = kernel32.CreateFileW(str(executable), 0x80000000, 1, None, 3, 0, None)
    if locked_file == wintypes.HANDLE(-1).value or locked_file is None:
        raise ctypes.WinError(ctypes.get_last_error())
    initialized = False
    process = None
    try:
        _verify_rammap(executable, kernel32)
        status = ole32.CoInitializeEx(None, 0x2 | 0x4)
        if status not in (0, 1, -2147417850):  # RPC_E_CHANGED_MODE preserves the existing apartment.
            raise OSError(f"Windows COM 初始化失败：{status}")
        initialized = status in (0, 1)
        info = SHELLEXECUTEINFOW(
            cbSize=ctypes.sizeof(SHELLEXECUTEINFOW),
            fMask=0x40 | 0x100 | 0x400,  # NOCLOSEPROCESS, NOASYNC, FLAG_NO_UI
            lpVerb="runas", lpFile=str(executable), lpParameters=flag,
            lpDirectory=str(executable.parent), nShow=0 if hide_windows else 1,
        )
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        process = info.hProcess
        if not process:
            raise OSError("RAMMap 已启动，但 Windows 未返回可验证的进程句柄")
        status = kernel32.WaitForSingleObject(process, 120_000)
        if status == 0x102:
            if not kernel32.TerminateProcess(process, 1):
                raise OSError("RAMMap 超时，Windows 未允许终止提权进程，请检查仍在运行的 RAMMap")
            kernel32.WaitForSingleObject(process, 5_000)
            raise subprocess.TimeoutExpired([str(executable), flag], 120)
        if status != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return subprocess.CompletedProcess([str(executable), flag], exit_code.value)
    finally:
        if process:
            kernel32.CloseHandle(process)
        if initialized:
            ole32.CoUninitialize()
        kernel32.CloseHandle(locked_file)
