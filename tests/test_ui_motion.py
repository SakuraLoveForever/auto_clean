import time
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from tkinter import ttk

from tools.preview_motion import isolated_app
from autoclean import ui
from autoclean.config import load_config, save_config


def pump(root, seconds=.28):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(.003)
    root.update()


class UIMotionTests(unittest.TestCase):
    def setUp(self):
        self.context = isolated_app()
        self.root, self.app = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        pump(self.root)

    def test_latest_tab_height_and_idle_jobs(self):
        for index in (1, 4, 2, 0, 3):
            self.app.clean_notebook.select(index)
            pump(self.root, .025)
        pump(self.root)
        self.assertEqual(self.app.clean_notebook.index('current'), 3)
        self.assertEqual(self.root.winfo_height(), self.root.minsize()[1])
        self.assertEqual(self.app.motion.jobs, {})
        self.assertTrue(self.app.nav_marker.winfo_ismapped())
        midpoint = self.app.nav_marker.winfo_x() + self.app.nav_marker.winfo_width() // 2
        self.assertEqual(self.app.clean_notebook.index(f'@{midpoint},8'), 3)

    def test_manual_enlargement_preserved_and_all_pages_fit(self):
        self.root.geometry(f'{self.root.winfo_width() + 100}x650')
        pump(self.root)
        for index in range(5):
            self.app.clean_notebook.select(index)
            pump(self.root)
            self.assertEqual(self.root.winfo_height(), 650)
            page = self.app.clean_notebook.nametowidget(self.app.clean_notebook.select())
            self.assertGreaterEqual(page.winfo_height(), page.winfo_reqheight())
        self.assertGreaterEqual(self.app.clean_notebook.winfo_width(), self.app.clean_notebook.winfo_reqwidth())

    def test_disable_midflight_settles_and_saves(self):
        self.app.clean_notebook.select(3)
        pump(self.root, .025)
        self.app._set_busy(True, '正在扫描…')
        self.app.animations_var.set(False)
        self.app._save_settings()
        pump(self.root, .04)
        self.assertFalse(self.app.config['settings']['animations_enabled'])
        self.assertEqual(self.app.motion.jobs, {})
        self.assertEqual(self.root.winfo_height(), self.root.minsize()[1])
        self.assertEqual(self.app.status_label.cget('text'), '正在扫描…')
        self.assertTrue(self.app.progress.winfo_ismapped())

    def test_hidden_minimized_restored_and_exit_cancel_visual_jobs(self):
        self.app._set_busy(True, '正在扫描…')
        pump(self.root, .05)
        self.root.withdraw()
        pump(self.root, .05)
        self.assertEqual(self.app.motion.jobs, {})
        self.app.show_window()
        pump(self.root, .05)
        self.assertEqual(list(self.app.motion.jobs), ['busy'])
        self.root.iconify()
        pump(self.root, .1)
        self.assertEqual(self.app.motion.jobs, {})
        self.app.show_window()
        pump(self.root, .1)
        self.app.exit_app()
        self.assertEqual(self.app.motion.jobs, {})

    def test_native_button_mouse_keyboard_disabled_and_focus(self):
        button = self.app.scan_button
        calls = []
        button.configure(command=lambda: calls.append('scan'))
        button.event_generate('<Enter>')
        pump(self.root, .15)
        style = ttk.Style(self.root)
        self.assertNotEqual(style.lookup(button.cget('style'), 'background'), ui.DARK['button'])
        button.focus_force()
        pump(self.root, .03)
        self.assertTrue(button.instate(['focus']))
        button.event_generate('<KeyPress-space>')
        button.event_generate('<KeyRelease-space>')
        pump(self.root, .05)
        self.assertEqual(calls, ['scan'])
        button.event_generate('<ButtonPress-1>', x=6, y=6)
        pump(self.root, .1)
        self.assertTrue(button.instate(['pressed']))
        self.assertEqual(style.lookup(button.cget('style'), 'background'), ui.BLUE_DARK)
        button.event_generate('<ButtonRelease-1>', x=6, y=6)
        pump(self.root, .03)
        self.assertEqual(calls, ['scan', 'scan'])
        self.app._set_busy(True)
        button.invoke()
        self.assertEqual(calls, ['scan', 'scan'])
        self.assertTrue(button.instate(['disabled']))
        self.app._set_busy(False, '扫描完成')
        pump(self.root)
        self.assertFalse(button.instate(['disabled']))

    def test_completion_empty_selection_and_error_status(self):
        self.app._set_busy(True, '扫描中')
        self.app._scan_done([ui.CleanResult('测试', files=2, bytes_freed=1024)])
        self.assertIn('2 个文件', self.app.status_label.cget('text'))
        self.assertFalse(self.app.busy)
        pump(self.root, .4)
        self.assertEqual(self.app.motion.jobs, {})
        for var in self.app.clean_vars.values():
            var.set(False)
        before = self.app.status_label.cget('text')
        self.app.scan_selected()
        self.app.clean_now()
        self.assertFalse(self.app.busy)
        self.assertEqual(self.app.status_label.cget('text'), before)
        self.app._clean_done([ui.CleanResult('测试', skipped=1, errors=['占用'])])
        self.assertIn('1 个项目未能处理', self.app.status_label.cget('text'))

    def test_system_reduce_motion_preference_gates_effects(self):
        with patch.object(ui, 'system_animations_enabled', return_value=False):
            self.app._save_settings()
        self.app._set_busy(True, '扫描中')
        pump(self.root, .03)
        self.assertEqual(self.app.motion.jobs, {})
        self.assertTrue(self.app.progress.winfo_ismapped())
        self.assertIn('系统动画已关闭', self.app.motion_preference_label.cget('text'))

    def test_animation_setting_roundtrips_through_real_config(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'config.json'
            with patch.object(ui, 'save_config', lambda data: save_config(data, target)):
                self.app.animations_var.set(False)
                self.app._save_settings()
            self.assertFalse(load_config(target)['settings']['animations_enabled'])
            self.assertTrue(load_config(Path(directory) / 'missing.json')['settings']['animations_enabled'])

    def test_keyboard_navigation_updates_marker_and_height(self):
        self.app.clean_notebook.focus_force()
        self.app.clean_notebook.event_generate('<KeyPress-Right>')
        self.app.clean_notebook.event_generate('<KeyRelease-Right>')
        pump(self.root)
        self.assertEqual(self.app.clean_notebook.index('current'), 1)
        self.assertGreater(self.app.nav_marker.winfo_x(), 20)
        self.assertEqual(self.root.winfo_height(), self.root.minsize()[1])

    def test_busy_shimmer_has_gradient_and_static_reduced_feedback(self):
        self.app._set_busy(True, '扫描中')
        pump(self.root, .08)
        fills = {self.app.progress.itemcget(item, 'fill') for item in self.app.progress.find_all()}
        self.assertGreaterEqual(len(fills), 3)
        self.app.animations_var.set(False)
        self.app._save_settings()
        self.assertEqual(self.app.motion.jobs, {})
        self.assertTrue(any(self.app.progress.coords(item)[0] < 44 and self.app.progress.coords(item)[2] > 0 for item in self.app.progress.find_all()))

    def test_long_completion_keeps_status_and_page_content_visible(self):
        self.app._clean_done([ui.CleanResult('测试', files=123456, bytes_freed=9876543210, skipped=1234, errors=['占用'])])
        pump(self.root, .45)
        page = self.app.clean_notebook.nametowidget(self.app.clean_notebook.select())
        self.assertGreaterEqual(page.winfo_height(), page.winfo_reqheight())
        self.assertGreaterEqual(self.root.winfo_height(), self.root.winfo_reqheight())

    def test_manual_height_takes_over_active_auto_height(self):
        requested_while_animating, configured, actual_after_commit = [], [], []
        self.root.bind('<Configure>', lambda event: configured.append((event.width, event.height, 'height' in self.app.motion.jobs)) if event.widget is self.root else None, add='+')
        self.app.clean_notebook.select(3)
        def take_over():
            requested_while_animating.append('height' in self.app.motion.jobs)
            self.root.geometry('373x650')
            # Commit the WM request: an uncommitted program request can coalesce.
            self.root.update_idletasks()
            actual_after_commit.append((self.root.winfo_width(), self.root.winfo_height()))
        self.root.after(0, take_over)
        pump(self.root, .8)
        self.assertEqual(requested_while_animating, [True])
        self.assertEqual(actual_after_commit, [(373, 650)])
        self.assertIn((373, 650, False), configured)
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (373, 650))
        self.assertNotIn('height', self.app.motion.jobs)
        for index in (0, 4, 3):
            self.app.clean_notebook.select(index)
            pump(self.root)
            self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (373, 650))

    def test_width_only_resize_takes_over_active_auto_height(self):
        width = self.root.winfo_width() + 100
        height = self.root.winfo_height()
        requested_while_animating, configured, actual_after_commit = [], [], []
        self.root.bind('<Configure>', lambda event: configured.append((event.width, event.height, 'height' in self.app.motion.jobs)) if event.widget is self.root else None, add='+')
        self.app.clean_notebook.select(3)
        def take_over():
            requested_while_animating.append('height' in self.app.motion.jobs)
            self.root.geometry(f'{width}x{height}')
            self.root.update_idletasks()
            actual_after_commit.append((self.root.winfo_width(), self.root.winfo_height()))
        self.root.after(0, take_over)
        pump(self.root, .8)
        self.assertEqual(requested_while_animating, [True])
        self.assertEqual(len(actual_after_commit), 1)
        self.assertEqual(actual_after_commit[0][0], width)
        self.assertGreaterEqual(actual_after_commit[0][1], height)
        self.assertIn((width, height, False), configured)
        # The selected page's minimum may raise height to avoid clipping content.
        settled_height = max(height, self.root.minsize()[1])
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (width, settled_height))
        self.assertNotIn('height', self.app.motion.jobs)
        self.app.clean_notebook.select(0)
        pump(self.root)
        # Only width was chosen; native WM may re-evaluate the height constraint.
        self.assertEqual(self.root.winfo_width(), width)
        self.assertGreaterEqual(self.root.winfo_height(), self.root.minsize()[1])
        self.assertNotIn('height', self.app.motion.jobs)
        self.assertFalse(self.app._auto_height)
