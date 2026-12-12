import json
import os
import subprocess
import tempfile
import tkinter as tk
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock, patch

from autoclean.cleaners import CLEANERS, clean_cleaner, scan_cleaner
from autoclean.config import DEFAULT_CONFIG, load_config, save_config
from autoclean.ui import AutoCleanApp
from autoclean.tasks import CleanupTasks


KEY = "disable_hibernation"


class HibernationConfigTests(unittest.TestCase):
    def test_new_and_legacy_configs_enable_hibernation_cleanup_by_default(self):
        self.assertIs(DEFAULT_CONFIG["cleaners"].get(KEY), True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            self.assertIs(load_config(path)["cleaners"][KEY], True)
            path.write_text(json.dumps({"cleaners": {"user_temp": False}}), encoding="utf-8")
            self.assertIs(load_config(path)["cleaners"][KEY], True)

    def test_explicitly_disabled_selection_survives_save_and_load(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            data = load_config(path)
            data["cleaners"][KEY] = False
            save_config(data, path)
            self.assertIs(load_config(path)["cleaners"][KEY], False)


class HibernationCleanerTests(unittest.TestCase):
    def test_definition_appears_in_disk_tab_with_permissions_and_effects(self):
        item = next(item for item in CLEANERS if item.key == KEY)
        self.assertEqual(item.name, "关闭 Windows 休眠")
        self.assertEqual(item.kind, "command")
        self.assertIn("powercfg /h off", item.description)
        self.assertIn("管理员", item.warning)
        self.assertIn("快速启动", item.warning)
        app = AutoCleanApp.__new__(AutoCleanApp)
        app._add_cleaner = MagicMock()
        app._tooltips = MagicMock()
        with patch("autoclean.ui.ttk.Button"):
            app._build_disk_tab(MagicMock())
        self.assertIn(item, [call.args[1] for call in app._add_cleaner.call_args_list])

    @patch("autoclean.cleaning.windows.subprocess.run")
    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    def test_scan_never_executes_powercfg(self, hidden_run, run):
        result = scan_cleaner(KEY)
        self.assertEqual(result.message, "系统项无法预估大小")
        self.assertFalse(result.errors)
        hidden_run.assert_not_called()
        run.assert_not_called()

    @patch("autoclean.cleaning.windows.is_admin", return_value=True)
    @patch("autoclean.cleaning.windows.subprocess.run")
    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    def test_action_uses_exact_command_and_existing_window_setting(self, hidden_run, run, _admin):
        hidden_run.return_value.returncode = run.return_value.returncode = 0
        command = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "powercfg.exe"), "/h", "off"]
        for hide_windows in (True, False):
            with self.subTest(hide_windows=hide_windows):
                hidden_run.reset_mock()
                run.reset_mock()
                result = clean_cleaner(KEY, hide_windows=hide_windows)
                self.assertFalse(result.errors)
                self.assertIn("已关闭", result.message)
                if hide_windows:
                    hidden_run.assert_called_once_with(command, timeout=120)
                    run.assert_not_called()
                else:
                    run.assert_called_once_with(command, check=False, timeout=120)
                    hidden_run.assert_not_called()

    @patch("autoclean.cleaning.windows.is_admin", return_value=False)
    @patch("autoclean.cleaning.windows.subprocess.run")
    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    def test_missing_admin_permission_is_reported_without_launch(self, hidden_run, run, _admin):
        result = clean_cleaner(KEY)
        self.assertTrue(result.errors)
        self.assertIn("管理员", result.errors[0])
        self.assertFalse(result.message)
        hidden_run.assert_not_called()
        run.assert_not_called()

    @patch("autoclean.cleaning.windows.is_admin", return_value=True)
    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    def test_failed_exit_is_reported_not_success(self, run, _admin):
        run.return_value.returncode = 5
        result = clean_cleaner(KEY)
        self.assertIn("5", result.errors[0])
        self.assertFalse(result.message)

    @patch("autoclean.cleaning.windows.is_admin", return_value=True)
    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    def test_launch_and_timeout_errors_are_reported(self, run, _admin):
        for failure in (OSError("launch failed"), subprocess.TimeoutExpired("powercfg.exe", 120)):
            with self.subTest(failure=failure):
                run.side_effect = failure
                result = clean_cleaner(KEY)
                self.assertTrue(result.errors)
                self.assertFalse(result.message)

    @patch("autoclean.cleaning.windows.is_admin", return_value=True)
    @patch("autoclean.cleaning.windows._run_on_hidden_desktop")
    def test_manual_and_scheduled_entry_points_run_selected_action(self, run, _admin):
        run.return_value.returncode = 0
        app = AutoCleanApp.__new__(AutoCleanApp)
        app.root = MagicMock()
        app.busy = False
        app.exiting = False
        app.tasks = CleanupTasks()
        app._set_busy = MagicMock()
        app._log = MagicMock()
        app._selected = MagicMock(return_value=[KEY])
        app._app_cache_roots = lambda: {}
        app.hide_cleanup_windows_var = tk.BooleanVar(tk.Tcl(), True)
        app._start_boostnet_check = MagicMock()
        app._update_next_run = MagicMock()
        app.config = deepcopy(DEFAULT_CONFIG)
        app.config["schedule"]["enabled"] = True
        with patch("autoclean.tasks.Thread") as thread, patch("autoclean.ui.is_due", return_value=True):
            thread.side_effect = lambda **kwargs: MagicMock(start=kwargs["target"])
            app.clean_now()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(list(app.tasks.drain())[-1].action, "done")
            app._scheduler_tick()
            self.assertEqual(run.call_count, 2)
        app._log.assert_any_call("手动清理开始。")
        app._log.assert_any_call("定时清理开始。")


if __name__ == "__main__":
    unittest.main()
