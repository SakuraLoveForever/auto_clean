from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any


DEFAULT_CONFIG: dict[str, Any] = {
    "cleaners": {
        "user_temp": True,
        "windows_temp": False,
        "recycle_bin": False,
        "thumbnail_cache": False,
        "recent_items": False,
        "cleanmgr_99": True,
        "disable_hibernation": True,
        "rammap_working_sets": False,
        "rammap_system_working_sets": False,
        "rammap_modified_page_list": False,
        "rammap_standby_list": False,
        "rammap_priority0_standby": False,
        "wechat_cache": False,
        "qq_cache": False,
    },
    "app_cache": {"wechat_root": "", "qq_root": ""},
    "schedule": {
        "enabled": False,
        "mode": "daily",
        "interval_hours": 24,
        "daily_time": "03:00",
        "last_run": None,
    },
    "settings": {
        "start_with_windows": False,
        "start_minimized": False,
        "clean_on_startup": True,
        "hide_on_close": True,
        "hide_cleanup_windows": True,
        "boostnet_cleanup_enabled": False,
        "animations_enabled": True,
    },
}


def config_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "AutoClean"


def config_path() -> Path:
    return config_dir() / "config.json"


def _merge(default: dict[str, Any], value: Any) -> dict[str, Any]:
    result = deepcopy(default)
    if not isinstance(value, dict):
        return result
    for key, item in value.items():
        if key in result and isinstance(result[key], dict) and isinstance(item, dict):
            result[key] = _merge(result[key], item)
        elif key in result:
            result[key] = item
    return result


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    try:
        with target.open("r", encoding="utf-8") as stream:
            return _merge(DEFAULT_CONFIG, json.load(stream))
    except (OSError, json.JSONDecodeError):
        return deepcopy(DEFAULT_CONFIG)


def save_config(data: dict[str, Any], path: Path | None = None) -> None:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, target)
