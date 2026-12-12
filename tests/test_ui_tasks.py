import threading
import time
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from autoclean import ui
from autoclean.boostnet_cleanup import CleanupResult
from autoclean.cleaners import CleanResult
from autoclean.tasks import CleanupTasks
from tools.preview_motion import isolated_app


def until(root, predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        root.update()
        time.sleep(.003)
    if not predicate():
        raise AssertionError("Tk task did not finish before the deadline")


class UITaskTests(unittest.TestCase):
    def test_incoming_log_preserves_reading_position_and_follows_tail(self):
        with isolated_app() as (root, app):
            app._log("示例初始化")
            # Select the log page without running or scanning any cleaner.
            app.clean_notebook.select(app.clean_notebook.tabs()[-1])
            for index in range(45):
                app._log(f"示例记录 {index}")
            root.update()
            app.log_text.yview_moveto(0.0)
            app._log("一条后台消息")
            root.update()
            self.assertAlmostEqual(app.log_text.yview()[0], 0.0)

            app.log_text.see("end")
            app._log("另一条后台消息")
            root.update()
            self.assertAlmostEqual(app.log_text.yview()[1], 1.0)

    def test_worker_uses_main_thread_snapshot_and_only_main_thread_touches_tk(self):
        owner = threading.get_ident()
        entered, release = threading.Event(), threading.Event()
        observed = []
        clean = Mock(return_value=[])
        def scan(key, roots):
            entered.set()
            release.wait(2)
            observed.append((threading.get_ident(), key, roots))
            return CleanResult("snapshot", files=2)
        tasks = CleanupTasks(scan=scan, clean=clean, boostnet=Mock(return_value=CleanupResult()))
        with isolated_app(tasks=tasks) as (root, app), ExitStack() as guards:
            root.update()
            for key, value in app.clean_vars.items():
                value.set(key == "wechat_cache")
            app.app_root_vars["wechat_cache"].set("before")
            def guard(call):
                def checked(*args, **kwargs):
                    self.assertEqual(threading.get_ident(), owner)
                    return call(*args, **kwargs)
                return checked
            guards.enter_context(patch.object(root, "after", side_effect=guard(root.after)))
            for value in (*app.clean_vars.values(), *app.app_root_vars.values()):
                guards.enter_context(patch.object(value, "get", side_effect=guard(value.get)))
            app.scan_selected()
            self.assertTrue(entered.wait(2))
            self.assertTrue(app.busy)
            app.scan_selected()
            app.clean_now()
            app.app_root_vars["wechat_cache"].set("after")
            try:
                release.set()
                until(root, lambda: not app.busy)
            finally:
                release.set()
            self.assertEqual(len(observed), 1)
            self.assertNotEqual(observed[0][0], owner)
            self.assertEqual(observed[0][1:], ("wechat_cache", {"wechat_cache": "before", "qq_cache": ""}))
            self.assertIn("扫描完成：2 个文件", app.status_label.cget("text"))
            clean.assert_not_called()
            self.assertIsNone(app.config["schedule"]["last_run"])

    def test_worker_failures_restore_controls_and_do_not_record_success(self):
        scan = Mock(side_effect=[OSError("scan broken"), CleanResult("scan ok")])
        clean = Mock(side_effect=[RuntimeError("clean broken"), [CleanResult("clean ok")]])
        tasks = CleanupTasks(scan=scan, clean=clean, boostnet=Mock(return_value=CleanupResult()))
        with isolated_app(tasks=tasks) as (root, app):
            root.update()
            for key, value in app.clean_vars.items():
                value.set(key == "user_temp")
            app.scan_selected()
            until(root, lambda: not app.busy)
            self.assertIn("扫描失败：OSError: scan broken", app.status_label.cget("text"))
            self.assertFalse(app.scan_button.instate(["disabled"]))
            self.assertIsNone(app.config["schedule"]["last_run"])
            app.scan_selected()
            until(root, lambda: not app.busy)
            self.assertIn("扫描完成", app.status_label.cget("text"))
            self.assertIsNone(app.config["schedule"]["last_run"])
            app.clean_now()
            until(root, lambda: not app.busy)
            self.assertIn("清理失败：RuntimeError: clean broken", app.status_label.cget("text"))
            self.assertIsNone(app.config["schedule"]["last_run"])
            app.clean_now()
            until(root, lambda: not app.busy)
            self.assertIn("清理完成", app.status_label.cget("text"))
            self.assertIsNotNone(app.config["schedule"]["last_run"])
            text = app.log_text.get("1.0", "end")
            self.assertIn("scan broken", text)
            self.assertIn("clean broken", text)

    def test_completion_save_failure_keeps_message_pump_and_tray_commands_alive(self):
        tasks = CleanupTasks(scan=Mock(), clean=Mock(return_value=[]), boostnet=Mock())
        with isolated_app(tasks=tasks) as (root, app):
            root.update()
            with patch.object(ui, "save_config", side_effect=OSError("test-persist-failure")):
                app.clean_now()
                until(root, lambda: not app.busy)
            self.assertIn("保存最近清理时间失败：test-persist-failure", app.log_text.get("1.0", "end"))
            self.assertIsNotNone(app._message_job)
            with patch.object(app, "show_window") as show:
                tasks.post_command("show")
                until(root, lambda: show.called)
                show.assert_called_once_with()

    def test_message_pump_reschedules_after_view_callback_failure(self):
        app = ui.AutoCleanApp.__new__(ui.AutoCleanApp)
        app.tasks = CleanupTasks(scan=Mock(return_value=CleanResult("scan")), clean=Mock(), boostnet=Mock())
        self.addCleanup(app.tasks.close)
        app.exiting = False
        app.root = Mock()
        app._scan_done = Mock(side_effect=RuntimeError("view callback"))
        with patch("autoclean.tasks.Thread") as thread:
            thread.side_effect = lambda **kwargs: Mock(start=kwargs["target"])
            app.tasks.start("scan", ["user_temp"], {})
        with self.assertRaisesRegex(RuntimeError, "view callback"):
            app._dispatch_messages()
        app.root.after.assert_called_once_with(50, app._dispatch_messages)
        self.assertIsNotNone(app._message_job)
        self.assertFalse(app.tasks.busy)

    def test_exit_cancels_timers_boostnet_and_ignores_late_worker_and_commands(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def clean(keys, progress, roots, **kwargs):
            entered.set()
            release.wait(2)
            progress("late")
            finished.set()
            return []
        tasks = CleanupTasks(scan=Mock(), clean=clean, boostnet=lambda cancel: (cancel.wait(2), CleanupResult())[1])
        with isolated_app(tasks=tasks) as (root, app):
            root.update()
            errors = []
            root.report_callback_exception = lambda *args: errors.append(args)
            app.clean_now()
            self.assertTrue(entered.wait(2))
            tasks.start_boostnet(True)
            cancel = tasks.boostnet_cancel
            with patch.object(root, "after", wraps=root.after) as after:
                app.exit_app()
                try:
                    release.set()
                    self.assertTrue(finished.wait(2))
                    tasks.post_command("show")
                    tasks.post_command("clean")
                    self.assertEqual(list(tasks.drain()), [])
                    self.assertTrue(cancel.is_set())
                    self.assertIsNone(app._message_job)
                    self.assertEqual(app.motion.jobs, {})
                    self.assertEqual(errors, [])
                    after.assert_not_called()
                finally:
                    release.set()

    def test_real_tray_callbacks_only_enqueue_and_dispatch_on_application_thread(self):
        create_tray = ui.AutoCleanApp._create_tray
        tasks = CleanupTasks(scan=Mock(), clean=Mock(), boostnet=Mock())
        with isolated_app(tasks=tasks) as (root, app):
            root.update()
            with patch.object(ui.pystray, "Icon") as icon:
                create_tray(app)
                menu = icon.call_args.args[3]
                callback_errors = []
                def invoke():
                    try:
                        for item in menu.items:
                            if item.text in {"打开 AutoClean", "立即清理", "退出"}:
                                item(icon.return_value)
                    except BaseException as exc:
                        callback_errors.append(exc)
                with patch.object(root, "after", side_effect=AssertionError("tray touched Tk")):
                    worker = threading.Thread(target=invoke)
                    worker.start()
                    worker.join(2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(callback_errors, [])
                with patch.object(app, "show_window") as show, patch.object(app, "clean_now") as clean, patch.object(app, "exit_app") as close:
                    app._dispatch_messages()
                    show.assert_called_once_with()
                    clean.assert_called_once_with()
                    close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
