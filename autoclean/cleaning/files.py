from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from .catalog import CleanResult, _record_unprocessed


def _is_reparse_point(path: Path) -> bool:
    try:
        attrs = path.lstat().st_file_attributes
        return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except (AttributeError, OSError):
        return path.is_symlink()


def _cleanup_root_error(root: Path) -> str | None:
    """Reject broad roots if a Windows environment variable is misconfigured."""
    try:
        # Check the original path before resolve() can erase a junction or symlink.
        absolute = root.absolute()
        if any(_is_reparse_point(path) for path in (absolute, *absolute.parents)):
            return f"安全保护已跳过符号链接或联接点路径：{root}"
        resolved = root.resolve(strict=False)
        forbidden = {
            Path(resolved.anchor).resolve(strict=False),
            Path.home().resolve(strict=False),
            Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve(strict=False),
            Path(os.environ.get("LOCALAPPDATA", Path.home())).resolve(strict=False),
            Path(os.environ.get("APPDATA", Path.home())).resolve(strict=False),
        }
        if len(resolved.parts) < 3 or resolved in forbidden:
            return f"安全保护已拒绝清理范围过大的路径：{root}"
    except OSError:
        return f"安全保护无法确认清理路径：{root}"
    return None


def _is_safe_cleanup_root(root: Path) -> bool:
    return _cleanup_root_error(root) is None


def _path_stats(root: Path, min_age_seconds: int = 0) -> tuple[int, int, int]:
    if not _is_safe_cleanup_root(root) or not root.exists():
        return 0, 0, 0
    cutoff = time.time() - min_age_seconds

    def scan(directory: Path) -> tuple[int, int, int]:
        files = total = skipped = 0
        try:
            iterator = os.scandir(directory)
        except OSError:
            return 0, 0, 1
        with iterator:
            for item in iterator:
                path = Path(item.path)
                try:
                    if item.is_symlink() or _is_reparse_point(path):
                        skipped += 1
                    elif item.is_dir(follow_symlinks=False):
                        f, b, s = scan(path)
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

    return scan(root)


def _remove_tree_contents(root: Path, name: str, min_age_seconds: int = 0) -> CleanResult:
    result = CleanResult(name=name)
    root_error = _cleanup_root_error(root)
    if root_error:
        result.errors.append(root_error)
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


def _matching_cache_stats(root: Path) -> tuple[int, int, int]:
    files = total = skipped = 0
    if not _is_safe_cleanup_root(root) or not root.exists():
        return files, total, skipped
    for path in root.glob("thumbcache_*.db"):
        try:
            if _is_reparse_point(path):
                skipped += 1
            elif path.is_file():
                files += 1
                total += path.stat().st_size
        except OSError:
            skipped += 1
    return files, total, skipped


def _clean_thumbnail_cache() -> CleanResult:
    root, _ = _paths()["thumbnail_cache"]
    result = CleanResult(name="缩略图缓存")
    root_error = _cleanup_root_error(root)
    if root_error:
        result.errors.append(root_error)
        return result
    if not root.exists():
        return result
    for path in root.glob("thumbcache_*.db"):
        try:
            if _is_reparse_point(path):
                _record_unprocessed(result, path, "符号链接或联接点，为避免越界删除已跳过")
                continue
            size = path.stat().st_size
            path.unlink()
            result.files += 1
            result.bytes_freed += size
        except OSError as exc:
            _record_unprocessed(result, path, str(exc))
            if len(result.errors) < 8:
                result.errors.append(f"{path.name}: {exc}")
    return result
