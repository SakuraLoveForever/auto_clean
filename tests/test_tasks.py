import threading
import unittest
from unittest.mock import Mock, patch

from autoclean.boostnet_cleanup import CleanupResult
from autoclean.cleaners import CleanResult
from autoclean.reporting import boostnet_lines, clean_report, scan_report
from autoclean.tasks import CleanupTasks


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.scan = Mock(return_value=CleanResult("scan", files=2))
        self.clean = Mock(return_value=[CleanResult("clean", files=1)])
        self.boostnet = Mock(return_value=CleanupResult())
        self.tasks = CleanupTasks(scan=self.scan, clean=self.clean, boostnet=self.boostnet)
        self.addCleanup(lambda: self.tasks.close())
        self.jobs = []
        thread = patch("autoclean.tasks.Thread")
        self.thread = thread.start()
        self.addCleanup(thread.stop)
        self.thread.side_effect = lambda **kwargs: Mock(start=lambda: self.jobs.append(kwargs["target"]))

    def test_snapshot_and_shared_scan_clean_exclusion(self):
        keys, roots = ["wechat_cache"], {"wechat_cache": "original"}
        self.assertTrue(self.tasks.start("scan", keys, roots))
        keys.append("qq_cache")
        roots["wechat_cache"] = "changed"
        self.assertFalse(self.tasks.start("scan", keys, roots))
        self.assertFalse(self.tasks.start("clean", keys, roots))
        self.jobs.pop()()
        self.scan.assert_called_once_with("wechat_cache", {"wechat_cache": "original"})
        self.assertTrue(self.tasks.busy)
        messages = list(self.tasks.drain())
        self.assertEqual([(x.kind, x.action) for x in messages], [("scan", "done")])
        self.assertFalse(self.tasks.busy)
        self.assertTrue(self.tasks.start("clean", ["user_temp"], {}, hide_windows=False))
        self.jobs.pop()()
        self.assertEqual(self.clean.call_args.kwargs, {"hide_windows": False})

    def test_progress_precedes_completion_and_carries_snapshot(self):
        def clean(keys, progress, roots, *, hide_windows):
            progress("first")
            progress("second")
            self.assertEqual(keys, ["user_temp"])
            self.assertEqual(roots, {"qq_cache": "original"})
            self.assertFalse(hide_windows)
            return [CleanResult("done")]
        self.tasks = CleanupTasks(scan=self.scan, clean=clean, boostnet=self.boostnet)
        self.assertTrue(self.tasks.start("clean", ["user_temp"], {"qq_cache": "original"}, hide_windows=False))
        self.jobs.pop()()
        messages = self.tasks.drain()
        self.assertEqual(next(messages).value, "first")
        self.assertTrue(self.tasks.busy)
        self.assertEqual(next(messages).value, "second")
        self.assertEqual(next(messages).action, "done")
        self.assertFalse(self.tasks.busy)

    def test_failure_releases_slot_and_allows_retry(self):
        for kind, action in (("scan", self.scan), ("clean", self.clean)):
            with self.subTest(kind=kind):
                action.side_effect = ValueError("broken")
                self.assertTrue(self.tasks.start(kind, ["user_temp"], {}))
                self.jobs.pop()()
                messages = list(self.tasks.drain())
                self.assertEqual(messages[-1].action, "error")
                self.assertEqual(messages[-1].value, "ValueError: broken")
                self.assertFalse(self.tasks.busy)
                action.side_effect = None
                self.assertTrue(self.tasks.start(kind, ["user_temp"], {}))
                self.jobs.pop()()
                self.assertEqual(list(self.tasks.drain())[-1].action, "done")

    def test_thread_start_failure_is_delivered_and_recoverable(self):
        self.thread.side_effect = RuntimeError("cannot start")
        self.assertTrue(self.tasks.start("scan", ["user_temp"], {}))
        self.assertEqual(list(self.tasks.drain())[-1].value, "RuntimeError: cannot start")
        self.assertFalse(self.tasks.busy)
        self.tasks.start_boostnet(True)
        self.assertEqual(list(self.tasks.drain())[-1].kind, "boostnet")
        self.assertIsNone(self.tasks.boostnet_cancel)

    def test_boostnet_is_independent_single_and_cancellable(self):
        self.assertTrue(self.tasks.start("scan", ["user_temp"], {}))
        self.assertFalse(self.tasks.start_boostnet(False))
        self.assertTrue(self.tasks.start_boostnet(True))
        cancel = self.tasks.boostnet_cancel
        self.assertIsInstance(cancel, threading.Event)
        self.assertFalse(self.tasks.start_boostnet(True))
        self.tasks.cancel_boostnet()
        self.assertTrue(cancel.is_set())
        self.boostnet.side_effect = OSError("probe failed")
        self.jobs.pop()()
        self.assertEqual(list(self.tasks.drain())[-1].action, "error")
        self.assertIsNone(self.tasks.boostnet_cancel)
        self.assertTrue(self.tasks.busy)
        self.assertTrue(self.tasks.start_boostnet(True))

    def test_close_blocks_pending_launches_and_late_messages(self):
        self.tasks.start("clean", ["user_temp"], {})
        self.tasks.start_boostnet(True)
        cancel = self.tasks.boostnet_cancel
        self.tasks.post_command("show")
        self.tasks.close()
        for job in self.jobs:
            job()
        self.scan.assert_not_called()
        self.clean.assert_not_called()
        self.boostnet.assert_not_called()
        self.assertTrue(cancel.is_set())
        self.assertEqual(list(self.tasks.drain()), [])
        self.assertFalse(self.tasks.start("clean", ["user_temp"], {}))
        self.assertFalse(self.tasks.start_boostnet(True))
        self.tasks.post_command("exit")
        self.assertEqual(list(self.tasks.drain()), [])

    def test_running_worker_can_finish_after_close_without_delivery(self):
        started, release = threading.Event(), threading.Event()
        def clean(*args, **kwargs):
            started.set()
            release.wait(2)
            args[1]("late progress")
            return [CleanResult("late")]
        self.tasks = CleanupTasks(scan=self.scan, clean=clean, boostnet=self.boostnet)
        self.tasks.start("clean", ["user_temp"], {})
        worker = threading.Thread(target=self.jobs.pop())
        worker.start()
        self.assertTrue(started.wait(2))
        try:
            self.tasks.close()
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(list(self.tasks.drain()), [])

    def test_empty_selection_has_no_worker(self):
        self.assertFalse(self.tasks.start("scan", [], {}))
        self.assertFalse(self.tasks.start("clean", [], {}))
        self.thread.assert_not_called()

    def test_unknown_task_never_falls_through_to_cleanup(self):
        with self.assertRaisesRegex(ValueError, "Unknown cleanup task: scna"):
            self.tasks.start("scna", ["test-key"], {})
        self.thread.assert_not_called()
        self.scan.assert_not_called()
        self.clean.assert_not_called()
        self.assertFalse(self.tasks.busy)


class ReportingTests(unittest.TestCase):
    def test_scan_summary_and_message_override(self):
        results = [CleanResult("files", files=2, bytes_freed=1024), CleanResult("system", message="系统项无法预估大小")]
        report = scan_report(results)
        self.assertEqual(report.status, "扫描完成：2 个文件，约 1.0 KB")
        self.assertEqual(report.lines, ("扫描 files：2 个文件，约 1.0 KB", "扫描 system：系统项无法预估大小"))

    def test_cleanup_details_omissions_and_error_count_are_preserved(self):
        results = [CleanResult("files", files=2, bytes_freed=1024, skipped=4, errors=["denied"], unprocessed=["a", "b"]),
                   CleanResult("system", errors=["one", "two"])]
        report = clean_report(results)
        self.assertEqual(report.status, "清理完成：删除 2 个文件，释放 1.0 KB，6 个项目未能处理（原因见日志）")
        self.assertEqual(report.lines[0], "files：删除 2 个文件，释放 1.0 KB，跳过 4 项，1 个错误")
        self.assertIn("    └ 另有 2 项未展开（详细记录上限为 2 项）", report.lines)
        self.assertIn("  └ 未能处理：one", report.lines)
        self.assertIn("  └ 未能处理：two", report.lines)
        self.assertEqual(report.lines[-1], report.status)
        self.assertEqual(results[0].unprocessed, ["a", "b"])

    def test_boostnet_messages(self):
        self.assertEqual(boostnet_lines(CleanupResult((123,), ("denied",))), (
            "已结束 BoostNet 异常副本 PID 123。", "BoostNet 异常副本清理：denied",
        ))


if __name__ == "__main__":
    unittest.main()
