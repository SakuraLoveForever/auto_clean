from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


def parse_time(value: str) -> tuple[int, int]:
    try:
        hour_text, minute_text = value.strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (ValueError, AttributeError):
        raise ValueError("时间必须是 HH:MM 格式") from None
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("时间必须在 00:00 到 23:59 之间")
    return hour, minute


def _last_run(schedule: dict[str, Any]) -> datetime | None:
    value = schedule.get("last_run")
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def next_run(schedule: dict[str, Any], now: datetime | None = None) -> datetime | None:
    if not schedule.get("enabled"):
        return None
    now = now or datetime.now()
    if is_due(schedule, now):
        return now
    last = _last_run(schedule)
    if schedule.get("mode") == "interval":
        hours = max(1, min(168, int(schedule.get("interval_hours", 24))))
        return (last + timedelta(hours=hours)) if last else now

    hour, minute = parse_time(str(schedule.get("daily_time", "03:00")))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def is_due(schedule: dict[str, Any], now: datetime | None = None) -> bool:
    if not schedule.get("enabled"):
        return False
    now = now or datetime.now()
    last = _last_run(schedule)
    if schedule.get("mode") == "interval":
        hours = max(1, min(168, int(schedule.get("interval_hours", 24))))
        return last is None or now >= last + timedelta(hours=hours)

    hour, minute = parse_time(str(schedule.get("daily_time", "03:00")))
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return now >= scheduled and (last is None or last.date() < now.date())
