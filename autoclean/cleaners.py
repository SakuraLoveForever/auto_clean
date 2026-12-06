from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class CleanerDefinition:
    key: str
    name: str
    description: str
    kind: str = "files"
    warning: str = ""


@dataclass
class CleanResult:
    name: str
    files: int = 0
    bytes_freed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    unprocessed: list[str] = field(default_factory=list)
    message: str = ""


MAX_UNPROCESSED_DETAILS = 100


def _record_unprocessed(result: CleanResult, path: Path, reason: str) -> None:
    """Keep useful per-item context without allowing the UI log to grow forever."""
    result.skipped += 1
    if len(result.unprocessed) < MAX_UNPROCESSED_DETAILS:
        result.unprocessed.append(f"{path}：{reason}")


CLEANERS = [
    CleanerDefinition("user_temp", "%TEMP% 临时文件", "当前用户的应用临时文件；全部删除，不保留最近内容"),
    CleanerDefinition("windows_temp", "Windows 临时文件", r"清理 %SystemRoot%\Temp，部分文件需要管理员权限", warning="可能出现无权限项目"),
    CleanerDefinition("recycle_bin", "回收站", "清空所有驱动器的回收站", kind="system", warning="清空后无法从回收站恢复"),
    CleanerDefinition("thumbnail_cache", "缩略图缓存", "删除资源管理器缩略图缓存，系统会按需重建"),
    CleanerDefinition("recent_items", "快速访问最近记录", "清理资源管理器快速访问中的最近文件和常用项目，不删除原文件或固定项目"),
    CleanerDefinition("cleanmgr_99", "清理 C 盘", "使用 Windows 磁盘清理功能释放 C 盘空间；首次使用前需配置清理项目", kind="command"),
    CleanerDefinition("disable_hibernation", "关闭 Windows 休眠", "执行 powercfg /h off，关闭休眠并释放休眠文件占用", kind="command", warning="需要管理员权限；同时停用快速启动和混合睡眠"),
    CleanerDefinition("wechat_cache", "微信缓存", "清理微信 3.x/4.x 的网页、插件、缩略及临时缓存；不删除聊天记录和接收文件", kind="app_cache", warning="建议先退出微信"),
    CleanerDefinition("qq_cache", "QQ 缓存", "清理 QQ NT/经典版临时、网页和天气背景缓存；不删除聊天记录和接收文件", kind="app_cache", warning="建议先退出 QQ"),
    CleanerDefinition("rammap_working_sets", "清空工作集 (-Ew)", "Empty Working Sets：释放所有进程的工作集", kind="rammap", warning="可能使正在运行的程序短暂变慢"),
    CleanerDefinition("rammap_system_working_sets", "清空系统工作集 (-Es)", "Empty System Working Sets：释放系统工作集", kind="rammap"),
    CleanerDefinition("rammap_modified_page_list", "清空已修改页面列表 (-Em)", "Empty Modified Page List：将已修改页面写入磁盘后释放", kind="rammap", warning="可能产生较高磁盘活动"),
    CleanerDefinition("rammap_standby_list", "清空待机列表 (-Et)", "Empty Standby List：清空全部待机内存", kind="rammap"),
    CleanerDefinition("rammap_priority0_standby", "清空优先级 0 待机列表 (-E0)", "Empty Priority 0 Standby List：仅清空优先级 0 的待机内存", kind="rammap"),
]

RAMMAP_FLAGS = {
    "rammap_working_sets": "-Ew",
    "rammap_system_working_sets": "-Es",
    "rammap_modified_page_list": "-Em",
    "rammap_standby_list": "-Et",
    "rammap_priority0_standby": "-E0",
}
RAMMAP_MISSING_MESSAGE = "未在 AutoClean 的 tools 目录找到 RAMMap"

APP_CACHE_KEYS = {"wechat_cache", "qq_cache"}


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


def detect_running_app_root(key: str) -> tuple[Path | None, str]:
    if key == "wechat_cache":
        process_names = {"WeChat.exe", "Weixin.exe", "WeixinAppEx.exe"}
        folder_names = ("xwechat_files", "WeChat Files", "xwechat")
        app_name = "微信"
    else:
        process_names = {"QQ.exe"}
        folder_names = ("Tencent Files", "nt_qq", "QQNT", "QQ")
        app_name = "QQ"
    executables = running_process_paths(process_names)
    if not executables:
        return None, f"未检测到正在运行的{app_name}，请先打开{app_name}后重试"

    user_home = Path(os.environ.get("USERPROFILE", Path.home()))
    roaming = Path(os.environ.get("APPDATA", user_home / "AppData" / "Roaming"))
    standard = []
    if key == "wechat_cache":
        standard = [user_home / "Documents" / "xwechat_files", user_home / "Documents" / "WeChat Files", roaming / "Tencent" / "xwechat"]
    else:
        standard = [user_home / "Documents" / "Tencent Files", user_home / "Documents" / "Tencent Files" / "nt_qq", roaming / "Tencent" / "QQNT"]

    candidates: list[Path] = list(standard)
    for executable in executables:
        base = executable.parent
        nearby = [base]
        for _ in range(3):
            nearby.append(nearby[-1].parent)
        for folder in nearby:
            candidates.append(folder)
            candidates.extend(folder / name for name in folder_names)
            if folder.parent != folder:
                candidates.extend(folder.parent / name for name in folder_names)
            try:
                candidates.extend(child for child in folder.iterdir() if child.is_dir() and child.name.lower() in {name.lower() for name in folder_names})
            except OSError:
                pass

    seen: set[str] = set()
    for candidate in candidates:
        normalized = os.path.normcase(str(candidate))
        if normalized in seen:
            continue
        seen.add(normalized)
        valid = validate_app_cache_root(key, str(candidate))
        if valid:
            return valid, f"已通过 {executables[0].name} 进程找到目录"
    return None, f"已检测到{app_name}进程，但附近未找到可识别的数据目录，请手动选择"


def find_rammap() -> Path | None:
    app_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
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


def format_bytes(size: int) -> str:
    value = float(max(size, 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _is_reparse_point(path: Path) -> bool:
    try:
        attrs = path.lstat().st_file_attributes
        return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (AttributeError, OSError):
        return path.is_symlink()


def _is_safe_cleanup_root(root: Path) -> bool:
    """Reject broad roots if a Windows environment variable is misconfigured."""
    try:
        resolved = root.resolve(strict=False)
        forbidden = {
            Path(resolved.anchor).resolve(strict=False),
            Path.home().resolve(strict=False),
            Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(strict=False),
            Path(os.environ.get("LOCALAPPDATA", Path.home())).resolve(strict=False),
            Path(os.environ.get("APPDATA", Path.home())).resolve(strict=False),
        }
        return len(resolved.parts) >= 3 and resolved not in forbidden
    except OSError:
        return False


def _path_stats(root: Path, min_age_seconds: int = 0) -> tuple[int, int, int]:
    files = total = skipped = 0
    if not _is_safe_cleanup_root(root) or not root.exists() or _is_reparse_point(root):
        return files, total, skipped
    cutoff = time.time() - min_age_seconds
    try:
        iterator = os.scandir(root)
    except OSError:
        return files, total, skipped + 1
    with iterator:
        for item in iterator:
            path = Path(item.path)
            try:
                if item.is_symlink() or _is_reparse_point(path):
                    skipped += 1
                elif item.is_dir(follow_symlinks=False):
                    f, b, s = _path_stats(path, min_age_seconds)
                    files += f
                    total += b
                    skipped += s
                elif item.is_file(follow_symlinks=False):
                    info = item.stat(follow_symlinks=False)
                    if min_age_seconds and info.st_mtime > cutoff:
                        skipped += 1
                    else:
                        files += 1
                        total += info.st_size
            except OSError:
                skipped += 1
    return files, total, skipped


def _remove_tree_contents(root: Path, name: str, min_age_seconds: int = 0) -> CleanResult:
    result = CleanResult(name=name)
    if not _is_safe_cleanup_root(root):
        result.errors.append(f"安全保护已拒绝清理范围过大的路径：{root}")
        return result
    if not root.exists():
        result.message = "目录不存在，已跳过"
        return result
    cutoff = time.time() - min_age_seconds
    try:
        entries = list(os.scandir(root))
    except OSError as exc:
        result.errors.append(str(exc))
        return result

    def remove(path: Path) -> None:
        try:
            if path.is_symlink() or _is_reparse_point(path):
                _record_unprocessed(result, path, "符号链接或联接点，为避免越界删除已跳过")
                return
            if path.is_dir():
                for child in list(path.iterdir()):
                    remove(child)
                try:
                    path.rmdir()
                except OSError as exc:
                    _record_unprocessed(result, path, f"目录仍包含未删除内容或无法移除（{exc}）")
                return
            info = path.stat()
            if min_age_seconds and info.st_mtime > cutoff:
                _record_unprocessed(result, path, f"最近 {min_age_seconds // 60} 分钟内创建或修改，按保护规则保留")
                return
            size = info.st_size
            try:
                path.chmod(stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            path.unlink()
            result.files += 1
            result.bytes_freed += size
        except OSError as exc:
            _record_unprocessed(result, path, str(exc))
            if len(result.errors) < 8:
                result.errors.append(f"{path.name}: {exc}")

    for entry in entries:
        remove(Path(entry.path))
    return result


def _paths() -> dict[str, tuple[Path, int]]:
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    roaming = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    return {
        "user_temp": (Path(os.environ.get("TEMP", local / "Temp")), 0),
        "windows_temp": (windows / "Temp", 600),
        "thumbnail_cache": (local / "Microsoft" / "Windows" / "Explorer", 0),
        "recent_items": (roaming / "Microsoft" / "Windows" / "Recent", 0),
    }


def validate_app_cache_root(key: str, value: str) -> Path | None:
    if not value:
        return None
    try:
        root = Path(value).expanduser().resolve(strict=True)
    except OSError:
        return None
    if not root.is_dir() or not _is_safe_cleanup_root(root):
        return None
    name = root.name.lower()
    if key == "wechat_cache":
        known_names = {"xwechat_files", "wechat files", "xwechat"}
        markers = (root / "all_users", root / "radium", root / "xwechat_files", root / "WeChat Files")
    else:
        known_names = {"tencent files", "nt_qq", "qqnt", "qq"}
        markers = (root / "global" / "nt_data", root / "STemp", root / "nt_qq", root / "Tencent Files" / "nt_qq")
    if name in known_names or any(marker.exists() for marker in markers):
        return root
    return None


def _app_cache_paths(key: str, custom_root: str = "") -> list[Path]:
    roaming = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    documents = Path(os.environ.get("USERPROFILE", Path.home())) / "Documents"
    candidates: list[Path] = []
    cache_names = {"cache", "code cache", "gpucache", "dawngraphitecache", "dawnwebgpucache"}

    if key == "wechat_cache":
        xwechat = roaming / "Tencent" / "xwechat"
        candidates.append(xwechat / "radium" / "cache")
        profiles = xwechat / "radium" / "web" / "profiles"
        plugins = xwechat / "xplugin" / "plugins"
        for base in (profiles, plugins):
            if base.exists():
                try:
                    candidates.extend(path for path in base.rglob("*") if path.is_dir() and path.name.lower() in cache_names)
                except OSError:
                    pass
        for base in (roaming / "Tencent" / "WeChat", local / "Tencent" / "WeChat"):
            if base.exists():
                try:
                    candidates.extend(path for path in base.rglob("*") if path.is_dir() and path.name.lower() in cache_names)
                except OSError:
                    pass
        for account in (documents / "xwechat_files").glob("*"):
            if account.is_dir() and account.name.lower() not in {"all_users", "backup"}:
                candidates.extend((account / "cache", account / "temp"))
        for account in (documents / "WeChat Files").glob("*"):
            if account.is_dir() and account.name.lower() not in {"all users", "all_users"}:
                candidates.extend((account / "FileStorage" / "Cache", account / "Temp"))
        custom = validate_app_cache_root(key, custom_root)
        if custom:
            custom_xwechat = custom / "xwechat_files" if (custom / "xwechat_files").is_dir() else custom
            custom_legacy = custom / "WeChat Files" if (custom / "WeChat Files").is_dir() else custom
            if custom.name.lower() == "xwechat":
                candidates.append(custom / "radium" / "cache")
                for base in (custom / "radium" / "web" / "profiles", custom / "xplugin" / "plugins"):
                    if base.exists():
                        try:
                            candidates.extend(path for path in base.rglob("*") if path.is_dir() and path.name.lower() in cache_names)
                        except OSError:
                            pass
            for account in custom_xwechat.glob("*"):
                if account.is_dir() and account.name.lower() not in {"all_users", "backup"}:
                    candidates.extend((account / "cache", account / "temp"))
            for account in custom_legacy.glob("*"):
                if account.is_dir() and account.name.lower() not in {"all users", "all_users"}:
                    candidates.extend((account / "FileStorage" / "Cache", account / "Temp"))
    elif key == "qq_cache":
        qqnt = roaming / "Tencent" / "QQNT"
        candidates.extend((
            qqnt / "STemp",
            documents / "Tencent Files" / "nt_qq" / "global" / "nt_temp",
            documents / "Tencent Files" / "nt_qq" / "global" / "nt_data" / "WeatherBgCache",
            documents / "Tencent Files" / "nt_qq" / "global" / "nt_data" / "Log" / "log-cache",
            roaming / "Tencent" / "QQ" / "Temp",
        ))
        for base in (qqnt, local / "Tencent" / "QQ", roaming / "Tencent" / "QQ"):
            if base.exists():
                try:
                    candidates.extend(path for path in base.rglob("*") if path.is_dir() and path.name.lower() in cache_names)
                except OSError:
                    pass
        custom = validate_app_cache_root(key, custom_root)
        if custom:
            custom_nt = custom / "nt_qq" if (custom / "nt_qq").is_dir() else custom
            candidates.extend((
                custom_nt / "global" / "nt_temp",
                custom_nt / "global" / "nt_data" / "WeatherBgCache",
                custom_nt / "global" / "nt_data" / "Log" / "log-cache",
                custom / "STemp",
                custom / "Temp",
            ))
            try:
                candidates.extend(path for path in custom.rglob("*") if path.is_dir() and path.name.lower() in cache_names)
            except OSError:
                pass

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        try:
            normalized = os.path.normcase(str(path.resolve(strict=False)))
        except OSError:
            continue
        if normalized not in seen and path.exists() and _is_safe_cleanup_root(path):
            seen.add(normalized)
            unique.append(path)
    return unique


def _scan_app_cache(key: str, name: str, custom_root: str = "") -> CleanResult:
    result = CleanResult(name=name)
    paths = _app_cache_paths(key, custom_root)
    if not paths:
        result.message = "未检测到缓存目录"
        return result
    for path in paths:
        files, size, skipped = _path_stats(path)
        result.files += files
        result.bytes_freed += size
        result.skipped += skipped
    result.message = f"{len(paths)} 个目录，{result.files} 个文件，约 {format_bytes(result.bytes_freed)}"
    return result


def _clean_app_cache(key: str, name: str, custom_root: str = "") -> CleanResult:
    result = CleanResult(name=name)
    paths = _app_cache_paths(key, custom_root)
    if not paths:
        result.message = "未检测到缓存目录"
        return result
    for path in paths:
        item = _remove_tree_contents(path, name)
        result.files += item.files
        result.bytes_freed += item.bytes_freed
        result.skipped += item.skipped
        result.errors.extend(f"{path.name}: {error}" for error in item.errors)
        result.unprocessed.extend(item.unprocessed[:max(0, MAX_UNPROCESSED_DETAILS - len(result.unprocessed))])
    result.message = f"已处理 {len(paths)} 个目录，删除 {result.files} 个文件，释放 {format_bytes(result.bytes_freed)}"
    return result


def _matching_cache_stats(root: Path) -> tuple[int, int, int]:
    files = total = skipped = 0
    if not root.exists():
        return files, total, skipped
    for path in root.glob("thumbcache_*.db"):
        try:
            if path.is_file():
                files += 1
                total += path.stat().st_size
        except OSError:
            skipped += 1
    return files, total, skipped


def scan_cleaner(key: str, app_cache_roots: dict[str, str] | None = None) -> CleanResult:
    definition = next(item for item in CLEANERS if item.key == key)
    result = CleanResult(name=definition.name)
    if key in APP_CACHE_KEYS:
        root = (app_cache_roots or {}).get(key, "")
        return _scan_app_cache(key, definition.name, root)
    if key in {"recycle_bin", "cleanmgr_99", "disable_hibernation"} or key in RAMMAP_FLAGS:
        result.message = "系统项无法预估大小"
        return result
    root, age = _paths()[key]
    if key == "thumbnail_cache":
        result.files, result.bytes_freed, result.skipped = _matching_cache_stats(root)
    else:
        result.files, result.bytes_freed, result.skipped = _path_stats(root, age)
    return result


def _clean_thumbnail_cache() -> CleanResult:
    root, _ = _paths()["thumbnail_cache"]
    result = CleanResult(name="缩略图缓存")
    if not root.exists():
        return result
    for path in root.glob("thumbcache_*.db"):
        try:
            size = path.stat().st_size
            path.unlink()
            result.files += 1
            result.bytes_freed += size
        except OSError as exc:
            _record_unprocessed(result, path, str(exc))
            if len(result.errors) < 8:
                result.errors.append(f"{path.name}: {exc}")
    return result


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
    definition = next(item for item in CLEANERS if item.key == key)
    result = CleanResult(name=definition.name)
    executable = find_rammap()
    if executable is None:
        result.errors.append(RAMMAP_MISSING_MESSAGE)
        return result
    if not is_admin():
        result.errors.append("RAMMap 命令需要管理员权限，请以管理员身份运行 AutoClean")
        return result
    try:
        command = [str(executable), RAMMAP_FLAGS[key]]
        completed = (
            _run_on_hidden_desktop(command, timeout=120) if hide_windows
            else subprocess.run(command, check=False, timeout=120)
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result.errors.append(str(exc))
    else:
        if completed.returncode:
            result.errors.append(f"RAMMap 退出代码 {completed.returncode}")
        else:
            result.message = f"RAMMap {RAMMAP_FLAGS[key]} 已完成"
    return result


def clean_cleaner(
    key: str, app_cache_roots: dict[str, str] | None = None,
    *, hide_windows: bool = True,
) -> CleanResult:
    if key in RAMMAP_FLAGS:
        return _run_rammap(key, hide_windows)
    if key in APP_CACHE_KEYS:
        definition = next(item for item in CLEANERS if item.key == key)
        root = (app_cache_roots or {}).get(key, "")
        return _clean_app_cache(key, definition.name, root)
    if key == "recycle_bin":
        return _empty_recycle_bin()
    if key == "cleanmgr_99":
        return _run_cleanmgr(hide_windows)
    if key == "disable_hibernation":
        return _disable_hibernation(hide_windows)
    if key == "thumbnail_cache":
        return _clean_thumbnail_cache()
    if key == "recent_items":
        return _clean_recent_items()
    definition = next(item for item in CLEANERS if item.key == key)
    root, age = _paths()[key]
    return _remove_tree_contents(root, definition.name, age)


def run_selected(
    keys: list[str],
    progress: Callable[[str], None] | None = None,
    app_cache_roots: dict[str, str] | None = None,
    *, hide_windows: bool = True,
) -> list[CleanResult]:
    results: list[CleanResult] = []
    for key in keys:
        definition = next(item for item in CLEANERS if item.key == key)
        if progress:
            progress(f"正在清理：{definition.name}")
        results.append(clean_cleaner(key, app_cache_roots, hide_windows=hide_windows))
    return results
