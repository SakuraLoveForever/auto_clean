import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from autoclean.app import _single_instance
from autoclean.cleaners import RAMMAP_FLAGS, _clean_app_cache, _clean_recent_items, _hidden_process_options, _is_safe_cleanup_root, _paths, _remove_tree_contents, _run_on_hidden_desktop, clean_cleaner, detect_running_app_root, find_rammap
from autoclean.config import DEFAULT_CONFIG, load_config, save_config
from autoclean.logfile import append_log, ensure_log_file
from autoclean.scheduler import is_due, next_run, parse_time
from autoclean.ui import AutoCleanApp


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
            self.assertIn("cleaners", data)
            save_config(data, path)
            self.assertFalse(json.loads(path.read_text(encoding="utf-8"))["settings"]["hide_on_close"])

    def test_log_file_is_created_and_appended(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "AutoClean.log"
            self.assertEqual(ensure_log_file(path), path)
            rendered = append_log("测试记录", path, datetime(2026, 8, 5, 16, 30, 0))
            self.assertEqual(rendered, "[2026-08-05 16:30:00] 测试记录")
            self.assertEqual(path.read_text(encoding="utf-8"), rendered + "\n")


class AppTests(unittest.TestCase):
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
    @patch("autoclean.cleaners._path_stats", side_effect=[(9, 4096, 0), (2, 512, 0)])
    @patch("autoclean.cleaners.ctypes.windll.shell32")
    def test_recent_items_uses_shell_api_and_preserves_pinned_items(self, shell32, _stats):
        result = _clean_recent_items()
        shell32.SHAddToRecentDocs.assert_called_once_with(0x00000001, None)
        shell32.SHChangeNotify.assert_called_once()
        self.assertEqual(result.files, 7)
        self.assertEqual(result.bytes_freed, 3584)
        self.assertIn("固定项目已保留", result.message)

    @patch("autoclean.cleaners.running_process_paths", return_value=[])
    def test_process_detection_requires_running_app(self, _running):
        root, message = detect_running_app_root("wechat_cache")
        self.assertIsNone(root)
        self.assertIn("请先打开微信", message)

    @patch("autoclean.cleaners.running_process_paths")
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

    @patch("autoclean.cleaners._app_cache_paths")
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

    def test_find_rammap_only_accepts_rammap_executable_name(self):
        with tempfile.TemporaryDirectory() as folder:
            wrong = Path(folder) / "other.exe"
            right = Path(folder) / "RAMMap64.exe"
            wrong.touch()
            right.touch()
            with patch("autoclean.cleaners.shutil.which", return_value=None), patch.dict("os.environ", {"ProgramFiles": folder}):
                self.assertIsNone(find_rammap(str(wrong)))
            self.assertEqual(find_rammap(str(right)), right.resolve())

    @patch("autoclean.cleaners.subprocess.run")
    @patch("autoclean.cleaners.is_admin", return_value=True)
    @patch("autoclean.cleaners.find_rammap", return_value=Path("RAMMap64.exe"))
    def test_rammap_action_uses_selected_flag(self, _find, _admin, run):
        run.return_value.returncode = 0
        result = clean_cleaner("rammap_standby_list", "RAMMap64.exe")
        self.assertFalse(result.errors)
        self.assertEqual(run.call_args.args[0], ["RAMMap64.exe", "-Et"])
        self.assertEqual(run.call_args.kwargs["startupinfo"].wShowWindow, 0)
        self.assertTrue(run.call_args.kwargs["startupinfo"].dwFlags & 1)

    def test_cleanup_processes_are_hidden(self):
        options = _hidden_process_options()
        self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(options["startupinfo"].wShowWindow, subprocess.SW_HIDE)
        self.assertTrue(options["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW)

    @patch("autoclean.cleaners.subprocess.run")
    def test_gui_cleanup_runs_on_separate_desktop(self, run):
        user32 = MagicMock()
        user32.CreateDesktopW.return_value = 123
        _run_on_hidden_desktop(["cleanmgr.exe", "/sagerun:99"], user32)
        desktop_name = run.call_args.kwargs["startupinfo"].lpDesktop
        self.assertTrue(desktop_name.startswith("AutoClean-"))
        user32.CreateDesktopW.assert_called_once_with(desktop_name, None, None, 0, 0x10000000, None)
        user32.CloseDesktop.assert_called_once_with(123)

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
