import json
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from autoclean.app import _single_instance
from autoclean.cleaners import RAMMAP_FLAGS, clean_cleaner, detect_running_app_root, find_rammap
from autoclean.cleaning.app_cache import _clean_app_cache
from autoclean.cleaning.files import _is_safe_cleanup_root, _paths, _remove_tree_contents
from autoclean.cleaning.windows import _clean_recent_items, _hidden_process_options, _run_on_hidden_desktop
from autoclean.motion import Motion
from autoclean.config import DEFAULT_CONFIG, load_config, save_config
from autoclean.logfile import append_log, ensure_log_file
from autoclean.scheduler import is_due, next_run, parse_time
from autoclean.ui import AutoCleanApp
from autoclean.tasks import CleanupTasks


class ConfigTests(unittest.TestCase):
    def test_missing_config_uses_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            data = load_config(Path(folder) / "missing.json")
        self.assertEqual(data, DEFAULT_CONFIG)
        self.assertIsNot(data, DEFAULT_CONFIG)

    def test_partial_config_is_merged_and_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({"settings": {"hide_on_close": False}}), encoding="utf-8")
            data = load_config(path)
            self.assertFalse(data["settings"]["hide_on_close"])
            self.assertFalse(data["settings"]["start_minimized"])
            self.assertTrue(data["settings"]["hide_cleanup_windows"])
            self.assertIn("cleaners", data)
            save_config(data, path)
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["settings"]["hide_on_close"])

    def test_legacy_rammap_path_is_removed_when_config_is_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({
                "rammap": {"path": r"C:\OldLocation\RAMMap.exe"},
                "cleaners": {"rammap_standby_list": True},
            }), encoding="utf-8")
            data = load_config(path)
            self.assertNotIn("rammap", data)
            self.assertTrue(data["cleaners"]["rammap_standby_list"])
            save_config(data, path)
            self.assertNotIn("rammap", json.loads(path.read_text(encoding="utf-8")))

    def test_log_file_is_created_and_appended(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "AutoClean.log"
            self.assertEqual(ensure_log_file(path), path)
            rendered = append_log("测试记录", path, datetime(2026, 8, 5, 16, 30, 0))
            self.assertEqual(rendered, "[2026-08-05 16:30:00] 测试记录")
            self.assertEqual(path.read_text(encoding="utf-8"), rendered + "\n")


class AppTests(unittest.TestCase):
    def test_background_cleanup_setting_is_saved_and_restored(self):
        interpreter = tk.Tcl()
        app = AutoCleanApp.__new__(AutoCleanApp)
        app.config = json.loads(json.dumps(DEFAULT_CONFIG))
        app.start_minimized_var = tk.BooleanVar(interpreter, False)
        app.clean_on_startup_var = tk.BooleanVar(interpreter, True)
        app.hide_var = tk.BooleanVar(interpreter, True)
        app.hide_cleanup_windows_var = tk.BooleanVar(interpreter, False)
        app.animations_var = tk.BooleanVar(interpreter, True)
        app.motion_preference_label = MagicMock()
        app.motion = Motion(interpreter)
        app.busy = False
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            with patch("autoclean.ui.save_config", side_effect=lambda data: save_config(data, path)):
                app._save_settings()
            self.assertFalse(load_config(path)["settings"]["hide_cleanup_windows"])

    @patch("autoclean.cleaning.windows.subprocess.run")
    @patch("autoclean.cleaning.windows.is_admin", return_value=True)
    @patch("autoclean.cleaning.windows.find_rammap", return_value=Path("RAMMap64.exe"))
    @patch("autoclean.cleaning.windows.ctypes.windll.user32")
    @patch("autoclean.cleaning.windows.ctypes.windll.kernel32")
    def test_manual_and_scheduled_cleanup_respect_window_setting(self, kernel32, user32, _find, _admin, run):
        interpreter = tk.Tcl()
        user32.CreateDesktopW.return_value = 123
        kernel32.WaitForSingleObject.return_value = 0
        kernel32.GetExitCodeProcess.return_value = 1
        kernel32.CreateProcessW.return_value = 1
        run.return_value.returncode = 0
        app = AutoCleanApp.__new__(AutoCleanApp)
        app.root = MagicMock()
        app.busy = False
        app.exiting = False
        app.tasks = CleanupTasks()
        app._set_busy = MagicMock()
        app._log = MagicMock()
        app._app_cache_roots = lambda: {}
        # Only replace thread dispatch; exercise the real UI-to-process path safely.
        with patch("autoclean.tasks.Thread") as thread:
            thread.side_effect = lambda **kwargs: MagicMock(start=kwargs["target"])
            for hidden, scheduled in ((True, False), (False, False), (True, True), (False, True)):
                with self.subTest(hidden=hidden, scheduled=scheduled):
                    app.hide_cleanup_windows_var = tk.BooleanVar(interpreter, hidden)
                    run.reset_mock()
                    kernel32.CreateProcessW.reset_mock()
                    app._start_clean(["cleanmgr_99", "rammap_standby_list"], scheduled)
                    messages = list(app.tasks.drain())
                    self.assertEqual(messages[-1].action, "done")
                    if hidden:
                        self.assertEqual(kernel32.CreateProcessW.call_count, 2)
                        run.assert_not_called()
                        for call in kernel32.CreateProcessW.call_args_list:
                            self.assertTrue(call.args[-2]._obj.lpDesktop.startswith("AutoClean-"))
                    else:
                        kernel32.CreateProcessW.assert_not_called()
                        self.assertEqual(run.call_count, 2)
                        for call in run.call_args_list:
                            self.assertNotIn("startupinfo", call.kwargs)
                            self.assertEqual(call.kwargs.get("creationflags", 0), 0)

    @patch.object(AutoCleanApp, "_log")
    @patch.object(AutoCleanApp, "_update_next_run")
    @patch.object(AutoCleanApp, "_sync_startup")
    @patch.object(AutoCleanApp, "_create_tray")
    @patch.object(AutoCleanApp, "_build_ui")
    @patch.object(AutoCleanApp, "_styles")
    @patch("autoclean.ui.load_config")
    def test_start_minimized_setting_hides_window_after_launch(
        self, load_config_mock, _styles, _build_ui, _create_tray, _sync_startup, _update_next_run, _log
    ):
        config = json.loads(json.dumps(DEFAULT_CONFIG))
        config["settings"]["start_minimized"] = True
        load_config_mock.return_value = config
        root = MagicMock()

        AutoCleanApp(root)

        root.after.assert_any_call(50, root.withdraw)

    def test_second_instance_signals_existing_app_without_dialog(self):
        kernel32 = MagicMock()
        kernel32.CreateEventW.return_value = 101
        kernel32.CreateMutexW.return_value = 202
        kernel32.GetLastError.return_value = 183
        with patch("autoclean.app.os.name", "nt"):
            mutex, event = _single_instance(kernel32)
        self.assertIsNone(mutex)
        self.assertIsNone(event)
        kernel32.SetEvent.assert_called_once_with(101)
        kernel32.CloseHandle.assert_any_call(101)
        kernel32.CloseHandle.assert_any_call(202)

    @patch("autoclean.ui.messagebox.askyesno")
    def test_clean_now_starts_without_confirmation(self, askyesno):
        app = AutoCleanApp.__new__(AutoCleanApp)
        app._selected = MagicMock(return_value=["user_temp", "recycle_bin"])
        app._start_clean = MagicMock()

        app.clean_now()

        askyesno.assert_not_called()
        app._start_clean.assert_called_once_with(["user_temp", "recycle_bin"], False)


class SchedulerTests(unittest.TestCase):
    def test_parse_time_validation(self):
        self.assertEqual(parse_time("03:25"), (3, 25))
        with self.assertRaises(ValueError):
            parse_time("25:00")

    def test_daily_is_due_once_per_day(self):
        now = datetime(2026, 8, 5, 4, 0)
        schedule = {"enabled": True, "mode": "daily", "daily_time": "03:00", "last_run": None}
        self.assertTrue(is_due(schedule, now))
        self.assertEqual(next_run(schedule, now), now)
        schedule["last_run"] = now.isoformat()
        self.assertFalse(is_due(schedule, now + timedelta(hours=1)))
        self.assertEqual(next_run(schedule, now).date(), datetime(2026, 8, 6).date())

    def test_interval_uses_last_run(self):
        now = datetime(2026, 8, 5, 12, 0)
        schedule = {"enabled": True, "mode": "interval", "interval_hours": 6, "last_run": now.isoformat()}
        self.assertFalse(is_due(schedule, now + timedelta(hours=5)))
        self.assertTrue(is_due(schedule, now + timedelta(hours=6)))


class CleanerTests(unittest.TestCase):
    @patch("autoclean.cleaning.windows._path_stats", side_effect=[(9, 4096, 0), (2, 512, 0)])
    @patch("autoclean.cleaning.windows.ctypes.windll.shell32")
    def test_recent_items_uses_shell_api_and_preserves_pinned_items(self, shell32, _stats):
        result = _clean_recent_items()
        shell32.SHAddToRecentDocs.assert_called_once_with(0x00000001, None)
        shell32.SHChangeNotify.assert_called_once()
        self.assertEqual(result.files, 7)
        self.assertEqual(result.bytes_freed, 3584)
        self.assertIn("固定项目已保留", result.message)

    @patch("autoclean.cleaning.app_cache.running_process_paths", return_value=[])
    def test_process_detection_requires_running_app(self, _running):
        root, message = detect_running_app_root("wechat_cache")
        self.assertIsNone(root)
        self.assertIn("请先打开微信", message)

    @patch("autoclean.cleaning.app_cache.running_process_paths")
    def test_process_detection_searches_near_executable(self, running):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "Apps"
            executable = base / "Weixin" / "Weixin.exe"
            executable.parent.mkdir(parents=True)
            executable.touch()
            data = base / "xwechat_files"
            (data / "all_users").mkdir(parents=True)
            running.return_value = [executable]
            with patch.dict("os.environ", {"USERPROFILE": str(Path(folder) / "User"), "APPDATA": str(Path(folder) / "Roaming")}):
                detected, _ = detect_running_app_root("wechat_cache")
            self.assertEqual(detected, data.resolve())

    @patch("autoclean.cleaning.app_cache._app_cache_paths")
    def test_app_cache_does_not_touch_files_outside_cache_roots(self, cache_paths):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache = root / "cache"
            cache.mkdir()
            (cache / "cached.bin").write_bytes(b"cache")
            chat_database = root / "messages.db"
            chat_database.write_bytes(b"keep")
            cache_paths.return_value = [cache]
            result = _clean_app_cache("wechat_cache", "微信缓存")
            self.assertEqual(result.files, 1)
            self.assertTrue(chat_database.exists())
            self.assertEqual(chat_database.read_bytes(), b"keep")

    def test_rammap_flags_match_sysinternals_usage(self):
        self.assertEqual(
            set(RAMMAP_FLAGS.values()),
            {"-Ew", "-Es", "-Em", "-Et", "-E0"},
        )

    def test_find_rammap_in_project_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            tools = project / "tools"
            tools.mkdir()
            (project / "RAMMap.exe").touch()
            with (
                patch.object(sys, "frozen", False, create=True),
                patch("autoclean.cleaning.windows.__file__", str(project / "autoclean" / "cleaning" / "windows.py")),
                patch.dict("os.environ", {"PATH": folder, "ProgramFiles": folder}),
            ):
                self.assertIsNone(find_rammap())
                alternate = tools / "RAMMap64.exe"
                alternate.touch()
                self.assertEqual(find_rammap(), alternate.resolve())
                preferred = tools / "RAMMap.exe"
                preferred.touch()
                self.assertEqual(find_rammap(), preferred.resolve())

    def test_find_rammap_in_tools_beside_packaged_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            dist = Path(folder) / "dist"
            tools = dist / "tools"
            tools.mkdir(parents=True)
            bundled = tools / "RAMMap.exe"
            bundled.touch()
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(dist / "AutoClean.exe")):
                self.assertEqual(find_rammap(), bundled.resolve())

    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    @patch("autoclean.cleaning.windows.is_admin", return_value=True)
    @patch("autoclean.cleaning.windows.find_rammap", return_value=Path("RAMMap64.exe"))
    def test_rammap_action_uses_selected_flag(self, _find, _admin, run):
        run.return_value.returncode = 0
        result = clean_cleaner("rammap_standby_list")
        self.assertFalse(result.errors)
        self.assertEqual(run.call_args.args[0], ["RAMMap64.exe", "-Et"])
        self.assertEqual(run.call_args.kwargs["timeout"], 120)

    def test_cleanup_processes_are_hidden(self):
        options = _hidden_process_options()
        self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(options["startupinfo"].wShowWindow, subprocess.SW_HIDE)
        self.assertTrue(options["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW)

    def test_gui_cleanup_really_runs_on_separate_desktop(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "desktop.txt"
            script = (
                "import ctypes, sys; from pathlib import Path; from ctypes import wintypes; "
                "user32 = ctypes.windll.user32; "
                "user32.GetThreadDesktop.restype = wintypes.HANDLE; "
                "user32.GetUserObjectInformationW.argtypes = "
                "[wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]; "
                "name = ctypes.create_unicode_buffer(256); "
                "desktop = user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId()); "
                "assert user32.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), None); "
                "Path(sys.argv[1]).write_text(name.value, encoding='utf-8')"
            )
            result = _run_on_hidden_desktop([sys.executable, "-c", script, str(path)])
            self.assertEqual(result.returncode, 0)
            self.assertTrue(path.read_text(encoding="utf-8").startswith("AutoClean-"))

    @patch("autoclean.cleaning.windows.ctypes.windll.kernel32")
    def test_hidden_desktop_is_closed_when_cleanup_times_out(self, kernel32):
        user32 = MagicMock()
        user32.CreateDesktopW.return_value = 123
        kernel32.CreateProcessW.return_value = 1
        kernel32.WaitForSingleObject.side_effect = [258, 0]
        with self.assertRaises(subprocess.TimeoutExpired):
            _run_on_hidden_desktop(["RAMMap64.exe", "-Et"], user32, timeout=120)
        self.assertEqual(kernel32.WaitForSingleObject.call_args_list[0].args[1], 120000)
        kernel32.TerminateProcess.assert_called_once()
        self.assertEqual(kernel32.CloseHandle.call_count, 2)
        user32.CloseDesktop.assert_called_once_with(123)

    @patch("autoclean.cleaning.windows.subprocess.run")
    def test_hidden_desktop_failure_never_launches_on_foreground(self, run):
        user32 = MagicMock()
        user32.CreateDesktopW.return_value = 0
        with self.assertRaises(OSError):
            _run_on_hidden_desktop(["cleanmgr.exe", "/sagerun:99"], user32)
        run.assert_not_called()

    def test_cleanup_rejects_drive_or_filesystem_root(self):
        root = Path(Path.cwd().anchor)
        self.assertFalse(_is_safe_cleanup_root(root))
        result = _remove_tree_contents(root, "unsafe")
        self.assertTrue(result.errors)

    def test_user_temp_cleans_without_retention(self):
        self.assertEqual(_paths()["user_temp"][1], 0)

    def test_cleanup_zero_retention_deletes_recent_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            new_file = root / "new.tmp"
            new_file.write_bytes(b"new")
            result = _remove_tree_contents(root, "test", min_age_seconds=0)
            self.assertFalse(new_file.exists())
            self.assertEqual(result.files, 1)
            self.assertEqual(result.bytes_freed, 3)
            self.assertEqual(result.skipped, 0)

    def test_cleanup_keeps_recent_files_and_avoids_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old_file = root / "old.tmp"
            new_file = root / "new.tmp"
            old_file.write_bytes(b"old")
            new_file.write_bytes(b"new")
            old_time = datetime.now().timestamp() - 3600
            import os
            os.utime(old_file, (old_time, old_time))
            result = _remove_tree_contents(root, "test", min_age_seconds=600)
            self.assertFalse(old_file.exists())
            self.assertTrue(new_file.exists())
            self.assertEqual(result.files, 1)
            self.assertEqual(result.bytes_freed, 3)
            self.assertEqual(result.skipped, 1)
            self.assertEqual(len(result.unprocessed), 1)
            self.assertIn(str(new_file), result.unprocessed[0])
            self.assertIn("按保护规则保留", result.unprocessed[0])


if __name__ == "__main__":
    unittest.main()
