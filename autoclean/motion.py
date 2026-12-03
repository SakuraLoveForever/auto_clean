"""Small, keyed Tk animations. Business timers remain owned by the application."""
from __future__ import annotations

import ctypes
import sys
from time import monotonic
from typing import Callable


def system_animations_enabled() -> bool:
    """Read Windows' client-area motion preference; other platforms use motion."""
    if sys.platform != 'win32':
        return True
    enabled = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def blend(start: str, end: str, progress: float) -> str:
    return '#' + ''.join(f'{round(int(start[i:i + 2], 16) + (int(end[i:i + 2], 16) - int(start[i:i + 2], 16)) * progress):02x}' for i in (1, 3, 5))


class Motion:
    def __init__(self, root, enabled: bool = True) -> None:
        self.root = root
        self.enabled = enabled
        self.visible = True
        self.closed = False
        self.jobs: dict[str, tuple[object, Callable[[float], None]]] = {}

    @property
    def active(self) -> bool:
        return self.enabled and self.visible and not self.closed

    def cancel(self, key: str) -> None:
        job = self.jobs.pop(key, None)
        if job is not None:
            self.root.after_cancel(job[0])

    def animate(self, key: str, duration: int, update: Callable[[float], None], *, repeat: bool = False) -> None:
        self.cancel(key)
        if not self.active:
            if not self.closed:
                update(1)
            return
        started = monotonic()

        def frame() -> None:
            self.jobs.pop(key, None)
            elapsed = (monotonic() - started) * 1000 / duration
            fraction = elapsed % 1 if repeat else min(1, elapsed)
            update(fraction if repeat else 1 - (1 - fraction) ** 3)
            if repeat or fraction < 1:
                # A 10 ms request measured ~16 ms on Windows without changing system timers.
                self.jobs[key] = (self.root.after(10, frame), update)

        frame()

    def finish(self) -> None:
        for key in list(self.jobs):
            update = self.jobs[key][1]
            self.cancel(key)
            update(1)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.finish()

    def set_visible(self, visible: bool) -> None:
        self.visible = visible
        if not visible:
            self.finish()

    def close(self) -> None:
        self.closed = True
        for key in list(self.jobs):
            self.cancel(key)
