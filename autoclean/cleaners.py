"""Public cleanup API; implementations live in the cleaning package."""
from __future__ import annotations

from typing import Callable

from .cleaning import app_cache, files, windows
from .cleaning.catalog import (
    APP_CACHE_KEYS, CLEANERS, CLEANERS_BY_KEY, MAX_UNPROCESSED_DETAILS,
    RAMMAP_FLAGS, RAMMAP_MISSING_MESSAGE, CleanerDefinition, CleanResult,
    format_bytes,
)
from .cleaning.app_cache import detect_running_app_root, validate_app_cache_root
from .cleaning.windows import find_rammap, is_admin, running_process_paths


def scan_cleaner(key: str, app_cache_roots: dict[str, str] | None = None) -> CleanResult:
    definition = CLEANERS_BY_KEY[key]
    result = CleanResult(name=definition.name)
    if definition.kind == "app_cache":
        root = (app_cache_roots or {}).get(key, "")
        return app_cache._scan_app_cache(key, definition.name, root)
    if definition.kind in {"system", "command", "rammap"}:
        result.message = "系统项无法预估大小"
        return result
    root, age = files._paths()[key]
    if key == "thumbnail_cache":
        result.files, result.bytes_freed, result.skipped = files._matching_cache_stats(root)
    else:
        result.files, result.bytes_freed, result.skipped = files._path_stats(root, age)
    return result


def clean_cleaner(
    key: str, app_cache_roots: dict[str, str] | None = None,
    *, hide_windows: bool = True,
) -> CleanResult:
    definition = CLEANERS_BY_KEY[key]
    if definition.kind == "rammap":
        return windows._run_rammap(key, hide_windows)
    if definition.kind == "app_cache":
        root = (app_cache_roots or {}).get(key, "")
        return app_cache._clean_app_cache(key, definition.name, root)
    if key == "recycle_bin":
        return windows._empty_recycle_bin()
    if key == "cleanmgr_99":
        return windows._run_cleanmgr(hide_windows)
    if key == "disable_hibernation":
        return windows._disable_hibernation(hide_windows)
    if key == "thumbnail_cache":
        return files._clean_thumbnail_cache()
    if key == "recent_items":
        return windows._clean_recent_items()
    root, age = files._paths()[key]
    return files._remove_tree_contents(root, definition.name, age)


def run_selected(
    keys: list[str],
    progress: Callable[[str], None] | None = None,
    app_cache_roots: dict[str, str] | None = None,
    *, hide_windows: bool = True,
) -> list[CleanResult]:
    # Validate the entire selection before executing any destructive action.
    definitions = [CLEANERS_BY_KEY[key] for key in keys]
    results: list[CleanResult] = []
    rammap_cancelled = False
    for definition in definitions:
        if progress:
            progress(f"正在清理：{definition.name}")
        if definition.kind == "rammap" and rammap_cancelled:
            result = CleanResult(
                name=definition.name, cancelled=True,
                errors=["已取消 RAMMap 管理员授权，本次已跳过"],
            )
        else:
            result = clean_cleaner(definition.key, app_cache_roots, hide_windows=hide_windows)
        if definition.kind == "rammap" and result.cancelled:
            rammap_cancelled = True
        results.append(result)
    return results
