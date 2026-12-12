"""Cleanup task lifecycle and thread-safe messages; this module never imports Tk."""
from __future__ import annotations

from dataclasses import dataclass
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import Callable, Literal

from . import cleaners
from .boostnet_cleanup import clean_stalled_duplicates

TaskKind = Literal["scan", "clean", "boostnet"]


@dataclass(frozen=True)
class TaskMessage:
    kind: str
    action: str
    value: object


class CleanupTasks:
    """One scan/clean at a time, plus one independently cancellable BoostNet check.

    Start/drain/close belong to the application thread. Workers and tray callbacks
    only post plain Python messages, never invoke application or widget callbacks.
    Dependencies are captured when constructed, so isolated previews stay isolated
    even when a worker finishes after their patch context has been left.
    """

    def __init__(self, *, scan=None, clean=None, boostnet=None) -> None:
        self._scan = scan if scan is not None else cleaners.scan_cleaner
        self._clean = clean if clean is not None else cleaners.run_selected
        self._boostnet = boostnet if boostnet is not None else clean_stalled_duplicates
        self._messages: SimpleQueue[TaskMessage] = SimpleQueue()
        self._closed = Event()
        self.active: TaskKind | None = None
        self.boostnet_cancel: Event | None = None

    @property
    def busy(self) -> bool:
        return self.active is not None

    def _post(self, message: TaskMessage) -> None:
        if not self._closed.is_set():
            self._messages.put(message)

    def post_command(self, command: str) -> None:
        """Thread-safe entry point for the system tray."""
        self._post(TaskMessage("command", command, None))

    def start(self, kind: Literal["scan", "clean"], keys: list[str],
              roots: dict[str, str], *, hide_windows: bool = True) -> bool:
        if kind not in {"scan", "clean"}:
            raise ValueError(f"Unknown cleanup task: {kind}")
        if self._closed.is_set() or self.busy or not keys:
            return False
        # Snapshot before starting the thread. No worker reads Tk variables or
        # mutable UI selections/configuration, including when thread start lags.
        selected, cache_roots = list(keys), dict(roots)
        self.active = kind

        def work() -> object:
            if kind == "clean":
                return self._clean(
                    selected, lambda text: self._post(TaskMessage(kind, "progress", text)),
                    cache_roots, hide_windows=hide_windows,
                )
            return [self._scan(key, cache_roots) for key in selected]

        self._launch(kind, work)
        return True

    def start_boostnet(self, enabled: bool) -> bool:
        if self._closed.is_set() or not enabled or self.boostnet_cancel is not None:
            return False
        cancel = Event()
        self.boostnet_cancel = cancel
        self._launch("boostnet", lambda: self._boostnet(cancel))
        return True

    def cancel_boostnet(self) -> None:
        if self.boostnet_cancel is not None:
            self.boostnet_cancel.set()

    def _launch(self, kind: TaskKind, work: Callable[[], object]) -> None:
        def worker() -> None:
            if self._closed.is_set():
                return
            try:
                result = work()
            except Exception as exc:
                self._post(TaskMessage(kind, "error", f"{type(exc).__name__}: {exc}"))
            else:
                self._post(TaskMessage(kind, "done", result))

        try:
            Thread(target=worker, name=f"AutoClean-{kind}", daemon=True).start()
        except Exception as exc:
            self._post(TaskMessage(kind, "error", f"{type(exc).__name__}: {exc}"))

    def drain(self):
        """Yield ready messages on the caller's thread; release terminal slots."""
        while not self._closed.is_set():
            try:
                message = self._messages.get_nowait()
            except Empty:
                return
            if message.action in {"done", "error"}:
                if message.kind == "boostnet":
                    self.boostnet_cancel = None
                else:
                    self.active = None
            yield message

    def close(self) -> None:
        """Do not join workers on the UI thread or deliver their late results."""
        self._closed.set()
        self.cancel_boostnet()
        self.active = None
        while True:
            try:
                self._messages.get_nowait()
            except Empty:
                break
