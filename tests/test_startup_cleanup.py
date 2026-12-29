import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path
from tkinter import ttk
from unittest.mock import MagicMock, patch

from autoclean import ui
from autoclean import app as entry
from autoclean.config import DEFAULT_CONFIG, load_config, save_config
from tools.preview_motion import isolated_app


@contextmanager
def startup_app(config=None, start_hidden=False, skip_startup_cleanup=False):
    """Construct the production startup path without UI or external actions."""
    with ExitStack() as stack:
        stack.enter_context(patch.object(ui, "load_config", return_value=deepcopy(config or DEFAULT_CONFIG)))
        for method in ("_styles", "_build_ui", "_create_tray", "_sync_startup", "_log", "_update_motion_preference"):
            stack.enter_context(patch.object(ui.AutoCleanApp, method))
        root = MagicMock()
        app = ui.AutoCleanApp(root, start_hidden=start_hidden, skip_startup_cleanup=skip_startup_cleanup)
        app._selected = MagicMock(return_value=["user_temp", "disable_hibernation"])
        app._start_clean = MagicMock()
        yield root, app


class StartupCleanupTests(unittest.TestCase):
    def test_deployment_argument_reaches_production_constructor(self):
        with patch.object(sys, "argv", [
            "AutoClean.exe", "--background", "--skip-startup-cleanup",
        ]), patch.object(entry, "_single_instance", return_value=(123, None)), \
             patch.object(entry.tk, "Tk") as root, patch.object(entry, "AutoCleanApp") as app, \
             patch.object(entry, "_windows_api"):
            entry.main()
        app.assert_called_once_with(root.return_value, start_hidden=True, skip_startup_cleanup=True)
        root.return_value.mainloop.assert_called_once()

    def test_deployment_skip_leaves_saved_setting_and_scheduler_enabled(self):
        with startup_app(start_hidden=True, skip_startup_cleanup=True) as (root, app):
            self.assertTrue(app.config["settings"]["clean_on_startup"])
            self.assertIsNone(app._startup_job)
            self.assertFalse(any(call.args == (100, app._clean_on_startup) for call in root.after.call_args_list))
            root.after.assert_any_call(1500, app._scheduler_tick)
            root.after.assert_any_call(50, root.withdraw)
            app._start_clean.assert_not_called()

    def test_default_and_legacy_config_enable_startup_cleanup(self):
        self.assertIs(DEFAULT_CONFIG["settings"].get("clean_on_startup"), True)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            self.assertIs(load_config(path)["settings"]["clean_on_startup"], True)
            path.write_text(json.dumps({"settings": {"hide_on_close": False}}), encoding="utf-8")
            self.assertIs(load_config(path)["settings"]["clean_on_startup"], True)

    def test_foreground_and_background_launch_schedule_one_cleanup(self):
        for start_hidden, start_minimized in ((False, False), (True, False), (False, True)):
            with self.subTest(start_hidden=start_hidden, start_minimized=start_minimized):
                config = deepcopy(DEFAULT_CONFIG)
                config["settings"]["start_minimized"] = start_minimized
                with startup_app(config, start_hidden) as (root, app):
                    startup_calls = [call for call in root.after.call_args_list if call.args == (100, app._clean_on_startup)]
                    self.assertEqual(len(startup_calls), 1)
                    root.after.assert_any_call(1500, app._scheduler_tick)
                    if start_hidden or start_minimized:
                        root.after.assert_any_call(50, root.withdraw)
                    startup_calls[0].args[1]()
                    app._start_clean.assert_called_once_with(["user_temp", "disable_hibernation"], False)
                    root.after.reset_mock()
                    app.show_window()
                    app.show_window()
                    app._start_clean.assert_called_once()
                    root.after.assert_not_called()

    def test_disabled_empty_and_exiting_launches_skip_silently(self):
        for enabled, selected, exiting in ((False, ["user_temp"], False), (True, [], False), (True, ["user_temp"], True)):
            with self.subTest(enabled=enabled, selected=selected, exiting=exiting):
                with startup_app() as (_root, app), patch.object(ui.messagebox, "showinfo") as info:
                    app.config["settings"]["clean_on_startup"] = enabled
                    app._selected.return_value = selected
                    app.exiting = exiting
                    app._clean_on_startup()
                    app._start_clean.assert_not_called()
                    info.assert_not_called()

    def test_setting_is_visible_and_saved_when_disabled(self):
        # The preview suppresses startup cleanup but keeps all real setting widgets.
        with isolated_app() as (root, app):
            root.update()
            self.assertFalse(app.config["settings"]["clean_on_startup"])
            app.clean_notebook.select(3)
            root.update()
            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)
            checkbox = next(widget for widget in descendants(root) if isinstance(widget, ttk.Checkbutton) and widget.cget("text") == "启动时自动清理一次")
            self.assertTrue(checkbox.winfo_ismapped())
            checkbox.invoke()
            self.assertTrue(app.config["settings"]["clean_on_startup"])
            self.assertTrue(checkbox.instate(["selected"]))
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.json"
                with patch.object(ui, "save_config", side_effect=lambda data: save_config(data, path)):
                    checkbox.invoke()
                self.assertIs(load_config(path)["settings"]["clean_on_startup"], False)


if __name__ == "__main__":
    unittest.main()
