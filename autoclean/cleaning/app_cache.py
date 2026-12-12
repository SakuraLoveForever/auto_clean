from __future__ import annotations

import os
from pathlib import Path
from collections.abc import Iterator

from .catalog import CleanResult, MAX_UNPROCESSED_DETAILS, format_bytes
from .files import _is_reparse_point, _is_safe_cleanup_root, _path_stats, _remove_tree_contents
from .windows import running_process_paths


def _directories(root: Path, *, recursive: bool = False) -> Iterator[Path]:
    """Discover directories without entering a link, including linked ancestors."""
    if not _is_safe_cleanup_root(root):
        return

    def walk(directory: Path) -> Iterator[Path]:
        try:
            with os.scandir(directory) as entries:
                children = [Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False)]
        except OSError:
            return
        for child in children:
            if _is_reparse_point(child):
                continue
            yield child
            if recursive:
                yield from walk(child)

    yield from walk(root)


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
                candidates.extend(child for child in _directories(folder) if child.name.lower() in {name.lower() for name in folder_names})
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


def validate_app_cache_root(key: str, value: str) -> Path | None:
    if not value:
        return None
    try:
        root = Path(value).expanduser()
        if not _is_safe_cleanup_root(root):
            return None
        root = root.resolve(strict=True)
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
                    candidates.extend(path for path in _directories(base, recursive=True) if path.name.lower() in cache_names)
                except OSError:
                    pass
        for base in (roaming / "Tencent" / "WeChat", local / "Tencent" / "WeChat"):
            if base.exists():
                try:
                    candidates.extend(path for path in _directories(base, recursive=True) if path.name.lower() in cache_names)
                except OSError:
                    pass
        for account in _directories(documents / "xwechat_files"):
            if account.is_dir() and account.name.lower() not in {"all_users", "backup"}:
                candidates.extend((account / "cache", account / "temp"))
        for account in _directories(documents / "WeChat Files"):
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
                            candidates.extend(path for path in _directories(base, recursive=True) if path.name.lower() in cache_names)
                        except OSError:
                            pass
            for account in _directories(custom_xwechat):
                if account.is_dir() and account.name.lower() not in {"all_users", "backup"}:
                    candidates.extend((account / "cache", account / "temp"))
            for account in _directories(custom_legacy):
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
                    candidates.extend(path for path in _directories(base, recursive=True) if path.name.lower() in cache_names)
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
                candidates.extend(path for path in _directories(custom, recursive=True) if path.name.lower() in cache_names)
            except OSError:
                pass

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        if not _is_safe_cleanup_root(path) or not path.is_dir():
            continue
        try:
            normalized = os.path.normcase(str(path.resolve(strict=False)))
        except OSError:
            continue
        if normalized not in seen:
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
