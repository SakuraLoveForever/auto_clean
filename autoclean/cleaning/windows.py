from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import time
from pathlib import Path

from .catalog import CLEANERS_BY_KEY, RAMMAP_FLAGS, RAMMAP_MISSING_MESSAGE, CleanResult
from .files import _paths, _path_stats
from .rammap_elevation import run_elevated_rammap


def _hidden_process_options() -> dict[str, object]:
    """Start cleanup tools without showing or activating their windows."""
    options: dict[str, object] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        options["startupinfo"] = startupinfo
    return options


def _run_on_hidden_desktop(
    command: list[str], user32: object | None = None, *, timeout: float | None = None,
) -> subprocess.CompletedProcess:
    """Keep GUI cleanup tools off the user's interactive desktop."""
    if os.name != "nt":
        return subprocess.run(command, **_hidden_process_options(), check=False, timeout=timeout)

    # subprocess.STARTUPINFO ignores lpDesktop; pass the native structure instead.
    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
            ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    user32 = user32 or ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.CreateDesktopW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    )
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    user32.CloseDesktop.restype = wintypes.BOOL
    kernel32.CreateProcessW.argtypes = (
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION),
    )
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    desktop_name = f"AutoClean-{os.getpid()}-{time.time_ns()}"
    desktop = user32.CreateDesktopW(desktop_name, None, None, 0, 0x10000000, None)
    if not desktop:
        raise OSError(kernel32.GetLastError(), "无法创建隐藏清理桌面")
    try:
        startupinfo = STARTUPINFOW(
            cb=ctypes.sizeof(STARTUPINFOW), lpDesktop=desktop_name,
            dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=subprocess.SW_HIDE,
        )
        process = PROCESS_INFORMATION()
        command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
        if not kernel32.CreateProcessW(
            None, command_line, None, None, False, subprocess.CREATE_NO_WINDOW,
            None, None, ctypes.byref(startupinfo), ctypes.byref(process),
        ):
            raise ctypes.WinError(kernel32.GetLastError())
        try:
            milliseconds = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
            status = kernel32.WaitForSingleObject(process.hProcess, milliseconds)
            if status == 0x00000102:  # WAIT_TIMEOUT
                if not kernel32.TerminateProcess(process.hProcess, 1):
                    raise ctypes.WinError(kernel32.GetLastError())
                kernel32.WaitForSingleObject(process.hProcess, 0xFFFFFFFF)
                raise subprocess.TimeoutExpired(command, timeout)
            if status != 0:  # WAIT_OBJECT_0
                raise ctypes.WinError(kernel32.GetLastError())
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(process.hProcess, ctypes.byref(exit_code)):
                raise ctypes.WinError(kernel32.GetLastError())
            return subprocess.CompletedProcess(command, exit_code.value)
        finally:
            kernel32.CloseHandle(process.hThread)
            kernel32.CloseHandle(process.hProcess)
    finally:
        user32.CloseDesktop(desktop)


def running_process_paths(names: set[str]) -> list[Path]:
    if os.name != "nt":
        return []
    wanted = {name.lower() for name in names}

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return []
    found: list[Path] = []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        success = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while success:
            if entry.szExeFile.lower() in wanted:
                process = kernel32.OpenProcess(0x1000, False, entry.th32ProcessID)
                if process:
                    try:
                        size = wintypes.DWORD(32768)
                        buffer = ctypes.create_unicode_buffer(size.value)
                        if kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                            found.append(Path(buffer.value))
                    finally:
                        kernel32.CloseHandle(process)
            success = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def find_rammap() -> Path | None:
    app_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2]
    for name in ("RAMMap.exe", "RAMMap64.exe"):
        candidate = app_dir / "tools" / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


def _clean_recent_items() -> CleanResult:
    result = CleanResult(name="快速访问最近记录")
    root, _ = _paths()["recent_items"]
    before_files, before_bytes, _ = _path_stats(root)
    if os.name != "nt":
        result.errors.append("仅支持 Windows")
        return result
    try:
        shell32 = ctypes.windll.shell32
        shell32.SHAddToRecentDocs.argtypes = (wintypes.UINT, ctypes.c_void_p)
        shell32.SHAddToRecentDocs.restype = None
        # pv=NULL clears Shell usage data, including Explorer Recent/Frequent lists.
        shell32.SHAddToRecentDocs(0x00000001, None)  # SHARD_PIDL

        shell32.SHChangeNotify.argtypes = (wintypes.LONG, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p)
        shell32.SHChangeNotify.restype = None
        path_buffer = ctypes.create_unicode_buffer(str(root))
        shell32.SHChangeNotify(
            0x00001000,  # SHCNE_UPDATEDIR
            0x0005,  # SHCNF_PATHW
            ctypes.cast(path_buffer, ctypes.c_void_p),
            None,
        )
    except (AttributeError, OSError) as exc:
        result.errors.append(f"无法调用 Windows 快速访问清理接口：{exc}")
        return result

    after_files, after_bytes, _ = _path_stats(root)
    result.files = max(before_files - after_files, 0)
    result.bytes_freed = max(before_bytes - after_bytes, 0)
    result.message = "已清除快速访问中的最近文件和常用项目，固定项目已保留"
    return result


def _empty_recycle_bin() -> CleanResult:
    result = CleanResult(name="回收站")
    if os.name != "nt":
        result.errors.append("仅支持 Windows")
        return result
    flags = 0x00000001 | 0x00000002 | 0x00000004
    status = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, flags)
    if status not in (0, -2147418113):
        result.errors.append(f"系统返回错误代码 {status}")
    else:
        result.message = "回收站已处理"
    return result


def _run_cleanmgr(hide_windows: bool = True) -> CleanResult:
    result = CleanResult(name="清理 C 盘")
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cleanmgr.exe"
    if not executable.exists():
        result.errors.append("未找到 Windows 磁盘清理程序")
        return result
    try:
        command = [str(executable), "/sagerun:99"]
        completed = _run_on_hidden_desktop(command) if hide_windows else subprocess.run(command, check=False)
    except OSError as exc:
        result.errors.append(str(exc))
        return result
    if completed.returncode:
        result.errors.append(f"Windows 磁盘清理退出代码 {completed.returncode}")
    else:
        result.message = "C 盘清理已完成"
    return result


def _disable_hibernation(hide_windows: bool = True) -> CleanResult:
    result = CleanResult(name="关闭 Windows 休眠")
    if not is_admin():
        result.errors.append("关闭 Windows 休眠需要管理员权限，请以管理员身份运行 AutoClean")
        return result
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "powercfg.exe"
    command = [str(executable), "/h", "off"]
    try:
        completed = (
            _run_on_hidden_desktop(command, timeout=120) if hide_windows
            else subprocess.run(command, check=False, timeout=120)
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result.errors.append(str(exc))
    else:
        if completed.returncode:
            result.errors.append(f"powercfg 退出代码 {completed.returncode}")
        else:
            result.message = "Windows 休眠已关闭，快速启动和混合睡眠已停用"
    return result


def _run_rammap(key: str, hide_windows: bool = True) -> CleanResult:
    definition = CLEANERS_BY_KEY[key]
    result = CleanResult(name=definition.name)
    executable = find_rammap()
    if executable is None:
        result.errors.append(RAMMAP_MISSING_MESSAGE)
        return result
    elevated = not is_admin()
    try:
        command = [str(executable), RAMMAP_FLAGS[key]]
        if elevated:
            completed = run_elevated_rammap(executable, RAMMAP_FLAGS[key], hide_windows)
        else:
            completed = (
                _run_on_hidden_desktop(command, timeout=120) if hide_windows
                else subprocess.run(command, check=False, timeout=120)
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        if getattr(exc, "winerror", None) == 1223:
            result.cancelled = True
            result.errors.append("已取消 RAMMap 管理员授权，本次其余 RAMMap 项目已跳过")
        else:
            result.errors.append(str(exc))
    else:
        if completed.returncode:
            result.errors.append(f"RAMMap 退出代码 {completed.returncode}")
        else:
            result.message = f"RAMMap {RAMMAP_FLAGS[key]} 已完成"
    return result
