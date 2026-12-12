"""Pure rendering of operation summaries and detailed log lines."""
from __future__ import annotations

from dataclasses import dataclass

from .boostnet_cleanup import CleanupResult
from .cleaners import CleanResult, format_bytes


@dataclass(frozen=True)
class OperationReport:
    status: str
    lines: tuple[str, ...]


def scan_report(results: list[CleanResult]) -> OperationReport:
    files, size = sum(x.files for x in results), sum(x.bytes_freed for x in results)
    lines = tuple(f"扫描 {item.name}：{item.message or f'{item.files} 个文件，约 {format_bytes(item.bytes_freed)}'}" for item in results)
    return OperationReport(f"扫描完成：{files} 个文件，约 {format_bytes(size)}", lines)


def clean_report(results: list[CleanResult]) -> OperationReport:
    files, size = sum(x.files for x in results), sum(x.bytes_freed for x in results)
    unprocessed = sum(x.skipped if x.skipped else len(x.errors) for x in results)
    lines = []
    for item in results:
        detail = item.message or f"删除 {item.files} 个文件，释放 {format_bytes(item.bytes_freed)}"
        if item.skipped:
            detail += f"，跳过 {item.skipped} 项"
        if item.errors:
            detail += f"，{len(item.errors)} 个错误"
        lines.append(f"{item.name}：{detail}")
        if item.unprocessed:
            lines.append("  未能处理的项目：")
            lines.extend(f"    └ {description}" for description in item.unprocessed)
            omitted = item.skipped - len(item.unprocessed)
            if omitted > 0:
                lines.append(f"    └ 另有 {omitted} 项未展开（详细记录上限为 {len(item.unprocessed)} 项）")
        elif item.errors:
            lines.extend(f"  └ 未能处理：{error}" for error in item.errors)
    status = f"清理完成：删除 {files} 个文件，释放 {format_bytes(size)}"
    if unprocessed:
        status += f"，{unprocessed} 个项目未能处理（原因见日志）"
    return OperationReport(status, tuple(lines) + (status,))


def boostnet_lines(result: CleanupResult) -> tuple[str, ...]:
    return tuple(f"已结束 BoostNet 异常副本 PID {pid}。" for pid in result.stopped) + tuple(
        f"BoostNet 异常副本清理：{error}" for error in result.errors
    )
