from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class CleanerDefinition:
    key: str
    name: str
    description: str
    kind: str = "files"
    warning: str = ""
    default_selected: bool = False


@dataclass
class CleanResult:
    name: str
    files: int = 0
    bytes_freed: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    unprocessed: list[str] = field(default_factory=list)
    message: str = ""
    cancelled: bool = False


MAX_UNPROCESSED_DETAILS = 100


def _record_unprocessed(result: CleanResult, path: Path, reason: str) -> None:
    """Keep useful per-item context without allowing the UI log to grow forever."""
    result.skipped += 1
    if len(result.unprocessed) < MAX_UNPROCESSED_DETAILS:
        result.unprocessed.append(f"{path}：{reason}")


CLEANERS = [
    CleanerDefinition("user_temp", "%TEMP% 临时文件", "当前用户的应用临时文件；全部删除，不保留最近内容", default_selected=True),
    CleanerDefinition("windows_temp", "Windows 临时文件", r"清理 %SystemRoot%\Temp，部分文件需要管理员权限", warning="可能出现无权限项目"),
    CleanerDefinition("recycle_bin", "回收站", "清空所有驱动器的回收站", kind="system", warning="清空后无法从回收站恢复"),
    CleanerDefinition("thumbnail_cache", "缩略图缓存", "删除资源管理器缩略图缓存，系统会按需重建"),
    CleanerDefinition("recent_items", "快速访问最近记录", "清理资源管理器快速访问中的最近文件和常用项目，不删除原文件或固定项目"),
    CleanerDefinition("cleanmgr_99", "清理 C 盘", "使用 Windows 磁盘清理功能释放 C 盘空间；首次使用前需配置清理项目", kind="command", default_selected=True),
    CleanerDefinition("disable_hibernation", "关闭 Windows 休眠", "执行 powercfg /h off，关闭休眠并释放休眠文件占用", kind="command", warning="需要管理员权限；同时停用快速启动和混合睡眠", default_selected=True),
    CleanerDefinition("wechat_cache", "微信缓存", "清理微信 3.x/4.x 的网页、插件、缩略及临时缓存；不删除聊天记录和接收文件", kind="app_cache", warning="建议先退出微信"),
    CleanerDefinition("qq_cache", "QQ 缓存", "清理 QQ NT/经典版临时、网页和天气背景缓存；不删除聊天记录和接收文件", kind="app_cache", warning="建议先退出 QQ"),
    CleanerDefinition("rammap_working_sets", "清空工作集 (-Ew)", "Empty Working Sets：释放所有进程的工作集", kind="rammap", warning="可能使正在运行的程序短暂变慢"),
    CleanerDefinition("rammap_system_working_sets", "清空系统工作集 (-Es)", "Empty System Working Sets：释放系统工作集", kind="rammap"),
    CleanerDefinition("rammap_modified_page_list", "清空已修改页面列表 (-Em)", "Empty Modified Page List：将已修改页面写入磁盘后释放", kind="rammap", warning="可能产生较高磁盘活动"),
    CleanerDefinition("rammap_standby_list", "清空待机列表 (-Et)", "Empty Standby List：清空全部待机内存", kind="rammap"),
    CleanerDefinition("rammap_priority0_standby", "清空优先级 0 待机列表 (-E0)", "Empty Priority 0 Standby List：仅清空优先级 0 的待机内存", kind="rammap"),
]

CLEANERS_BY_KEY = {item.key: item for item in CLEANERS}
DEFAULT_CLEANER_SELECTION = {
    item.key: item.default_selected
    for item in CLEANERS
}

RAMMAP_FLAGS = {
    "rammap_working_sets": "-Ew",
    "rammap_system_working_sets": "-Es",
    "rammap_modified_page_list": "-Em",
    "rammap_standby_list": "-Et",
    "rammap_priority0_standby": "-E0",
}
RAMMAP_MISSING_MESSAGE = "未在 AutoClean 的 tools 目录找到 RAMMap"

APP_CACHE_KEYS = {item.key for item in CLEANERS if item.kind == "app_cache"}



def format_bytes(size: int) -> str:
    value = float(max(size, 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"
