from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .config import config_dir


def log_path() -> Path:
    return config_dir() / "AutoClean.log"


def append_log(text: str, path: Path | None = None, now: datetime | None = None) -> str:
    """Append one timestamped UI log line and return the rendered line."""
    line = f"[{now or datetime.now():%Y-%m-%d %H:%M:%S}] {text}"
    target = path or log_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    return line


def ensure_log_file(path: Path | None = None) -> Path:
    target = path or log_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.touch(exist_ok=True)
    return target
