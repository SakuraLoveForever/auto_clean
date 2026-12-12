from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

from autoclean.boostnet_cleanup import _Observation, _WindowsBoostNet, _clean_stalled_duplicates
from autoclean.config import load_config, save_config
from autoclean.ui import AutoCleanApp
from autoclean.tasks import CleanupTasks


PRIMARY = _Observation(100, r"e:\boostnet\boostnet.exe", 1000, 80, 259, 258, 0, True)
COPY = _Observation(200, PRIMARY.path, 2000, 1, 0, 258, 10_000_000, False)
BUSY_COPY = replace(COPY, user_ticks=22_000_000)


class BoostNetCleanupTests(unittest.TestCase):
    def probe(self, first, second, *, cancel=None, termination=True):
        windows = Mock()
        windows.snapshot.side_effect = [first, second]
        windows.terminate.return_value = termination
        cancel = cancel or Mock()
        cancel.is_set.return_value = False
        cancel.wait.return_value = False
        result = _clean_stalled_duplicates(windows, cancel)
        return result, windows, cancel

    def test_only_still_busy_exiting_duplicate_is_terminated(self):
        result, windows, cancel = self.probe([PRIMARY, COPY], [PRIMARY, BUSY_COPY])
        cancel.wait.assert_called_once_with(2.0)
        windows.terminate.assert_called_once_with(PRIMARY, BUSY_COPY, cancel)
        self.assertEqual(result.stopped, (COPY.pid,))
        self.assertEqual(result.errors, ())

    def test_healthy_primary_core_and_same_name_at_different_path_are_skipped(self):
        core = replace(COPY, pid=300, path=r"e:\boostnet\boostnetcore.exe")
        helper = replace(COPY, pid=301, path=r"e:\boostnet\boostnethelperservice.exe")
        foreign = replace(COPY, pid=302, path=r"e:\elsewhere\boostnet.exe")
        active = replace(COPY, pid=303, exit_code=259)
        result, windows, cancel = self.probe([PRIMARY, core, helper, foreign, active], [])
        windows.terminate.assert_not_called()
        cancel.wait.assert_not_called()
        self.assertEqual(result.stopped, ())

    def test_ambiguous_or_missing_primary_is_skipped(self):
        for first in ([COPY], [PRIMARY, replace(PRIMARY, pid=101), COPY]):
            with self.subTest(first=first):
                result, windows, cancel = self.probe(first, [])
                cancel.wait.assert_not_called()
                windows.terminate.assert_not_called()
                self.assertEqual(result.stopped, ())

    def test_candidate_is_skipped_if_state_changes_or_cpu_is_idle(self):
        for second in (
            [PRIMARY],
            [BUSY_COPY],
            [replace(PRIMARY, created=4444), BUSY_COPY],
            [PRIMARY, replace(BUSY_COPY, created=4444)],
            [PRIMARY, replace(BUSY_COPY, wait_result=0)],
            [PRIMARY, replace(BUSY_COPY, wait_result=0xFFFFFFFF)],
            [PRIMARY, replace(BUSY_COPY, exit_code=259)],
            [PRIMARY, replace(BUSY_COPY, has_window=True)],
            [PRIMARY, replace(BUSY_COPY, threads=2)],
            [PRIMARY, replace(BUSY_COPY, user_ticks=COPY.user_ticks + 10)],
        ):
            with self.subTest(second=second):
                result, windows, _ = self.probe([PRIMARY, COPY], second)
                windows.terminate.assert_not_called()
                self.assertEqual(result.stopped, ())

    def test_cancellation_during_cpu_sample_skips_termination(self):
        windows = Mock()
        windows.snapshot.return_value = [PRIMARY, COPY]
        cancel = Mock()
        cancel.is_set.return_value = False
        cancel.wait.return_value = True
        result = _clean_stalled_duplicates(windows, cancel)
        windows.snapshot.assert_called_once_with()
        windows.terminate.assert_not_called()
        self.assertEqual(result.stopped, ())

    def test_failed_termination_is_logged_without_claiming_success(self):
        windows = Mock()
        windows.snapshot.side_effect = [[PRIMARY, COPY], [PRIMARY, BUSY_COPY]]
        windows.terminate.side_effect = OSError("access denied")
        cancel = Mock()
        cancel.is_set.return_value = False
        cancel.wait.return_value = False
        result = _clean_stalled_duplicates(windows, cancel)
        self.assertEqual(result.stopped, ())
        self.assertIn("200", result.errors[0])
        self.assertIn("access denied", result.errors[0])


class BoostNetNativeGuardTests(unittest.TestCase):
    def probe_terminator(self):
        windows = _WindowsBoostNet.__new__(_WindowsBoostNet)
        windows.snapshot = Mock(return_value=[PRIMARY, BUSY_COPY])
        windows._open = Mock(side_effect=lambda pid, access=0: nullcontext((pid, access)))
        windows._observe = Mock(side_effect=[BUSY_COPY, BUSY_COPY, PRIMARY])
        windows.terminate_process = Mock(return_value=True)
        windows.wait = Mock(return_value=0)
        return windows

    def test_terminate_requests_rights_only_for_verified_duplicate(self):
        windows = self.probe_terminator()
        self.assertTrue(windows.terminate(PRIMARY, BUSY_COPY, threading.Event()))
        self.assertEqual(windows._open.call_args_list, [call(200), call(100), call(200, 1)])
        windows.terminate_process.assert_called_once_with((200, 1), 0)
        windows.wait.assert_called_once_with((200, 1), 1000)

    def test_lost_primary_or_visible_duplicate_after_sampling_denies_termination_rights(self):
        for current in ([BUSY_COPY], [PRIMARY, replace(BUSY_COPY, has_window=True)]):
            with self.subTest(current=current):
                windows = self.probe_terminator()
                windows.snapshot.return_value = current
                self.assertFalse(windows.terminate(PRIMARY, BUSY_COPY, threading.Event()))
                self.assertEqual(windows._open.call_args_list, [call(200), call(100)])
                windows.terminate_process.assert_not_called()

    def test_replaced_termination_handle_fails_closed(self):
        windows = self.probe_terminator()
        windows._observe.side_effect = [BUSY_COPY, replace(BUSY_COPY, created=9000)]
        self.assertFalse(windows.terminate(PRIMARY, BUSY_COPY, threading.Event()))
        windows.terminate_process.assert_not_called()

    def test_never_signaled_termination_is_reported_as_error(self):
        windows = self.probe_terminator()
        windows.wait.return_value = 258
        with self.assertRaisesRegex(OSError, "未确认进程退出"):
            windows.terminate(PRIMARY, BUSY_COPY, threading.Event())

    def test_snapshot_does_not_open_boostnet_in_another_session(self):
        windows = _WindowsBoostNet.__new__(_WindowsBoostNet)
        windows.session = 1
        windows._entries = Mock(return_value={100: 80, 200: 1})
        windows._visible_pids = Mock(return_value={100})
        windows._session_id = Mock(side_effect=lambda pid: 1 if pid == 100 else 2)
        windows._open = Mock(return_value=nullcontext("primary"))
        windows._observe = Mock(return_value=PRIMARY)
        self.assertEqual(windows.snapshot(), [PRIMARY])
        windows._open.assert_called_once_with(100)


class BoostNetSettingsTests(unittest.TestCase):
    def test_setting_defaults_off_and_persists(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            config = load_config(path)
            self.assertIs(config["settings"]["boostnet_cleanup_enabled"], False)
            config["settings"]["boostnet_cleanup_enabled"] = True
            save_config(config, path)
            self.assertIs(load_config(path)["settings"]["boostnet_cleanup_enabled"], True)

    def test_scheduler_starts_watch_even_if_disk_cleanup_is_busy_and_disabled(self):
        app = AutoCleanApp.__new__(AutoCleanApp)
        app.exiting = False
        app.busy = True
        app.config = {"schedule": {"enabled": False}, "settings": {"boostnet_cleanup_enabled": True}}
        app.tasks = CleanupTasks(boostnet=Mock())
        app.root = Mock()
        app._update_next_run = Mock()
        app._start_clean = Mock()
        with patch("autoclean.tasks.Thread") as thread:
            app._scheduler_tick()
            app._scheduler_tick()
        thread.return_value.start.assert_called_once_with()
        self.assertIsInstance(app.tasks.boostnet_cancel, threading.Event)
        app._start_clean.assert_not_called()
        app.root.after.assert_called_with(30_000, app._scheduler_tick)

    def test_disabling_setting_cancels_in_progress_sample(self):
        app = AutoCleanApp.__new__(AutoCleanApp)
        app.config = {"settings": {"boostnet_cleanup_enabled": True}}
        app.tasks = CleanupTasks(boostnet=Mock())
        with patch("autoclean.tasks.Thread"):
            app.tasks.start_boostnet(True)
        app.boostnet_cleanup_var = Mock()
        app.boostnet_cleanup_var.get.return_value = False
        with patch("autoclean.ui.save_config"):
            app._save_boostnet_setting()
        self.assertTrue(app.tasks.boostnet_cancel.is_set())
        self.assertIs(app.config["settings"]["boostnet_cleanup_enabled"], False)
