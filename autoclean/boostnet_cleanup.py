"""Clean BoostNet copies whose exit status is set but whose thread is still spinning."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from contextlib import contextmanager
from dataclasses import dataclass
import ntpath
import os
from threading import Event


IMAGE_NAME = "boostnet.exe"
STILL_ACTIVE = 259
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
WAIT_FAILED = 0xFFFFFFFF
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
TH32CS_SNAPPROCESS = 0x00000002
ERROR_INVALID_PARAMETER = 87
ERROR_NO_MORE_FILES = 18
SAMPLE_SECONDS = 2.0
MIN_USER_CPU_TICKS = 8_000_000  # 0.8 seconds in GetProcessTimes' 100 ns units.


@dataclass(frozen=True)
class CleanupResult:
    stopped: tuple[int, ...] = ()
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Observation:
    pid: int
    path: str
    created: int
    threads: int
    exit_code: int
    wait_result: int
    user_ticks: int
    has_window: bool

    def same_process(self, other: _Observation) -> bool:
        return (self.pid, self.path, self.created) == (other.pid, other.path, other.created)

    def is_duplicate_of(self, primary: _Observation) -> bool:
        return (
            self.pid != primary.pid
            and self.path == primary.path
            and self.threads == 1
            and self.exit_code == 0
            and self.wait_result == WAIT_TIMEOUT
            and not self.has_window
        )


def _primary(processes: list[_Observation]) -> _Observation | None:
    active = [
        process for process in processes
        if ntpath.basename(process.path) == IMAGE_NAME
        and process.exit_code == STILL_ACTIVE and process.wait_result == WAIT_TIMEOUT
    ]
    if len(active) == 1 and active[0].threads > 1:
        return active[0]
    return None


def _clean_stalled_duplicates(windows: _WindowsBoostNet, cancel: Event) -> CleanupResult:
    if cancel.is_set():
        return CleanupResult()
    first = windows.snapshot()
    primary = _primary(first)
    if primary is None:
        return CleanupResult()
    candidates = {process.pid: process for process in first if process.is_duplicate_of(primary)}
    if not candidates or cancel.wait(SAMPLE_SECONDS):
        return CleanupResult()

    second = windows.snapshot()
    current_primary = _primary(second)
    if current_primary is None or not current_primary.same_process(primary):
        return CleanupResult()

    stopped: list[int] = []
    errors: list[str] = []
    for process in second:
        if cancel.is_set():
            break
        previous = candidates.get(process.pid)
        if previous is None or not process.same_process(previous) or not process.is_duplicate_of(current_primary):
            continue
        if process.user_ticks - previous.user_ticks < MIN_USER_CPU_TICKS:
            continue
        try:
            if windows.terminate(current_primary, process, cancel):
                stopped.append(process.pid)
        except OSError as error:
            errors.append(f"PID {process.pid}：{error}")
    return CleanupResult(tuple(stopped), tuple(errors))


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _ticks(time: wintypes.FILETIME) -> int:
    return (time.dwHighDateTime << 32) | time.dwLowDateTime


class _WindowsBoostNet:
    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        user = ctypes.WinDLL("user32", use_last_error=True)
        handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
        dword_ptr = ctypes.POINTER(dword)
        filetime_ptr = ctypes.POINTER(wintypes.FILETIME)
        entry_ptr = ctypes.POINTER(_ProcessEntry)
        self.window_callback = ctypes.WINFUNCTYPE(boolean, wintypes.HWND, wintypes.LPARAM)
        self.create_snapshot = _bind(kernel, "CreateToolhelp32Snapshot", handle, dword, dword)
        self.first_process = _bind(kernel, "Process32FirstW", boolean, handle, entry_ptr)
        self.next_process = _bind(kernel, "Process32NextW", boolean, handle, entry_ptr)
        self.process_session = _bind(kernel, "ProcessIdToSessionId", boolean, dword, dword_ptr)
        self.open_process = _bind(kernel, "OpenProcess", handle, dword, boolean, dword)
        self.close_handle = _bind(kernel, "CloseHandle", boolean, handle)
        self.image_name = _bind(kernel, "QueryFullProcessImageNameW", boolean, handle, dword, wintypes.LPWSTR, dword_ptr)
        self.exit_code = _bind(kernel, "GetExitCodeProcess", boolean, handle, dword_ptr)
        self.wait = _bind(kernel, "WaitForSingleObject", dword, handle, dword)
        self.times = _bind(kernel, "GetProcessTimes", boolean, handle, *([filetime_ptr] * 4))
        self.terminate_process = _bind(kernel, "TerminateProcess", boolean, handle, wintypes.UINT)
        self.enum_windows = _bind(user, "EnumWindows", boolean, self.window_callback, wintypes.LPARAM)
        self.window_visible = _bind(user, "IsWindowVisible", boolean, wintypes.HWND)
        self.window_process = _bind(user, "GetWindowThreadProcessId", dword, wintypes.HWND, dword_ptr)
        self.session = self._session_id(os.getpid())
        if self.session is None:
            raise OSError("无法确认当前 Windows 会话")

    def _session_id(self, pid: int) -> int | None:
        session = wintypes.DWORD()
        if self.process_session(pid, ctypes.byref(session)):
            return session.value
        error = ctypes.get_last_error()
        if error != ERROR_INVALID_PARAMETER:
            raise ctypes.WinError(error)
        return None

    @contextmanager
    def _open(self, pid: int, extra_access: int = 0):
        process = self.open_process(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE | extra_access, False, pid)
        if not process:
            error = ctypes.get_last_error()
            if error != ERROR_INVALID_PARAMETER:
                raise ctypes.WinError(error)
        try:
            yield process
        finally:
            if process:
                self.close_handle(process)

    def _entries(self) -> dict[int, int]:
        snapshot = self.create_snapshot(TH32CS_SNAPPROCESS, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        entries: dict[int, int] = {}
        try:
            has_entry = self.first_process(snapshot, ctypes.byref(entry))
            while has_entry:
                if entry.szExeFile.casefold() == IMAGE_NAME:
                    entries[entry.th32ProcessID] = entry.cntThreads
                has_entry = self.next_process(snapshot, ctypes.byref(entry))
            error = ctypes.get_last_error()
            if error != ERROR_NO_MORE_FILES:
                raise ctypes.WinError(error)
        finally:
            self.close_handle(snapshot)
        return entries

    def _visible_pids(self) -> set[int]:
        visible: set[int] = set()

        @self.window_callback
        def collect(window, _parameter):
            if self.window_visible(window):
                pid = wintypes.DWORD()
                if self.window_process(window, ctypes.byref(pid)):
                    visible.add(pid.value)
            return True

        if not self.enum_windows(collect, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return visible

    def _observe(self, pid: int, process, threads: int, visible: bool) -> _Observation | None:
        if self._session_id(pid) != self.session:
            return None
        wait_result = self.wait(process, 0)
        if wait_result == WAIT_FAILED:
            raise ctypes.WinError(ctypes.get_last_error())
        if wait_result != WAIT_TIMEOUT:
            return None
        code = wintypes.DWORD()
        size = wintypes.DWORD(32768)
        path_buffer = ctypes.create_unicode_buffer(size.value)
        creation, exit_time, system, user = (wintypes.FILETIME() for _ in range(4))
        if not (
            self.exit_code(process, ctypes.byref(code))
            and self.image_name(process, 0, path_buffer, ctypes.byref(size))
            and self.times(process, ctypes.byref(creation), ctypes.byref(exit_time), ctypes.byref(system), ctypes.byref(user))
        ):
            error = ctypes.get_last_error()
            if self.wait(process, 0) == WAIT_OBJECT_0:
                return None
            raise ctypes.WinError(error)
        path = ntpath.normcase(ntpath.normpath(path_buffer.value))
        if not ntpath.isabs(path) or ntpath.basename(path) != IMAGE_NAME:
            return None
        return _Observation(pid, path, _ticks(creation), threads, code.value, wait_result, _ticks(user), visible)

    def snapshot(self) -> list[_Observation]:
        entries = self._entries()
        if not entries:
            return []
        visible = self._visible_pids()
        processes = []
        for pid, threads in entries.items():
            if self._session_id(pid) != self.session:
                continue
            with self._open(pid) as process:
                if process:
                    observation = self._observe(pid, process, threads, pid in visible)
                    if observation is not None:
                        processes.append(observation)
        return processes

    def terminate(self, primary: _Observation, candidate: _Observation, cancel: Event) -> bool:
        # Keep a query handle open while adding termination access, so a recycled PID
        # cannot cause us to request termination access to another process.
        with self._open(candidate.pid) as held, self._open(primary.pid) as primary_handle:
            if not held or not primary_handle or cancel.is_set():
                return False
            current = self.snapshot()
            current_primary = _primary(current)
            current_candidate = next((item for item in current if item.same_process(candidate)), None)
            if current_primary is None or not current_primary.same_process(primary):
                return False
            if current_candidate is None or not current_candidate.is_duplicate_of(current_primary):
                return False
            observed = self._observe(candidate.pid, held, current_candidate.threads, current_candidate.has_window)
            if observed is None or not observed.same_process(candidate) or not observed.is_duplicate_of(current_primary):
                return False

            with self._open(candidate.pid, PROCESS_TERMINATE) as target:
                if not target or cancel.is_set():
                    return False
                observed = self._observe(candidate.pid, target, current_candidate.threads, current_candidate.has_window)
                if observed is None or not observed.same_process(candidate) or not observed.is_duplicate_of(current_primary):
                    return False
                verified_primary = self._observe(primary.pid, primary_handle, current_primary.threads, current_primary.has_window)
                if verified_primary is None or not verified_primary.same_process(primary) or _primary([verified_primary]) is None:
                    return False
                if cancel.is_set():
                    return False
                if not self.terminate_process(target, 0):
                    error = ctypes.get_last_error()
                    if self.wait(target, 0) == WAIT_OBJECT_0:
                        return False
                    raise ctypes.WinError(error)
                if self.wait(target, 1000) != WAIT_OBJECT_0:
                    raise OSError("结束请求已发送，但未确认进程退出")
                return True


def clean_stalled_duplicates(cancel: Event) -> CleanupResult:
    if os.name != "nt" or cancel.is_set():
        return CleanupResult()
    try:
        return _clean_stalled_duplicates(_WindowsBoostNet(), cancel)
    except OSError as error:
        return CleanupResult(errors=(f"检测失败：{error}",))
