"""Isolated real-Tk preview. All external application actions are replaced."""
from __future__ import annotations

import sys
from inspect import signature
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from pathlib import Path
from time import sleep
from unittest.mock import patch
import tkinter as tk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autoclean import ui
from autoclean.config import DEFAULT_CONFIG
from autoclean.cleaners import CleanResult
from autoclean.boostnet_cleanup import CleanupResult
from autoclean.tasks import CleanupTasks


@contextmanager
def isolated_app(module=ui, *, tasks=None):
    config = deepcopy(DEFAULT_CONFIG)
    # Preview only: keep normal UI tests idle instead of starting a cleanup.
    config["settings"]["clean_on_startup"] = False

    def scan(key, roots):
        sleep(.35)
        return CleanResult('预览数据', files=12, bytes_freed=3145728)

    def clean(keys, progress, roots, **kwargs):
        sleep(.5)
        return [CleanResult('预览数据', files=12, bytes_freed=3145728)]

    with ExitStack() as stack:
        replacements = {
            'load_config': lambda: config, 'save_config': lambda *a, **k: None,
            'is_startup_enabled': lambda: False, 'set_startup': lambda *a: None,
            'append_log': lambda *a, **k: None, 'find_rammap': lambda: None,
            'ensure_log_file': lambda: Path('preview-log.txt'), 'log_path': lambda: Path('preview-log.txt'),
            'scan_cleaner': scan, 'run_selected': clean,
            'launch_cleanmgr_settings': lambda: None,
            'detect_running_app_root': lambda key: (None, '隔离预览：未检测进程'),
            'clean_stalled_duplicates': lambda *a: CleanupResult(),
        }
        for name, value in replacements.items():
            # Historical ui.py modules remain usable by measure_motion --baseline.
            if hasattr(module, name):
                stack.enter_context(patch.object(module, name, value))
        stack.enter_context(patch.object(module.AutoCleanApp, '_create_tray'))
        stack.enter_context(patch.object(module.AutoCleanApp, '_scheduler_tick'))
        stack.enter_context(patch.object(module, 'system_animations_enabled', return_value=True, create=True))
        stack.enter_context(patch.object(module.os, 'startfile'))
        stack.enter_context(patch.object(module.subprocess, 'Popen'))
        stack.enter_context(patch.object(module.filedialog, 'askdirectory', return_value=''))
        stack.enter_context(patch.object(module.messagebox, 'showinfo'))
        stack.enter_context(patch.object(module.messagebox, 'showerror'))
        root = tk.Tk()
        if 'tasks' in signature(module.AutoCleanApp).parameters:
            isolated_tasks = tasks if tasks is not None else CleanupTasks(
                scan=scan, clean=clean, boostnet=lambda cancel: CleanupResult(),
            )
            app = module.AutoCleanApp(root, tasks=isolated_tasks)
        else:
            app = module.AutoCleanApp(root)
        try:
            yield root, app
        finally:
            # Tcl's interpreter can outlive a destroyed root between GUI tests.
            for token in root.tk.call('after', 'info'):
                root.tk.call('after', 'cancel', token)
            if not app.exiting:
                app.exit_app()


def main():
    with isolated_app() as (root, app):
        root.title('AutoClean 动效隔离预览 | F6 忙碌 F7 完成 F8 错误 F9 动效 F10 隐藏恢复')
        root.bind('<F6>', lambda e: app._set_busy(True, '正在扫描预览数据…'))
        root.bind('<F7>', lambda e: app._scan_done([CleanResult('预览数据', files=12, bytes_freed=3145728)]))
        root.bind('<F8>', lambda e: app._clean_done([CleanResult('预览数据', skipped=1, errors=['预览：文件被占用'])]))
        root.bind('<F9>', lambda e: (app.animations_var.set(not app.animations_var.get()), app._save_settings()))
        root.bind('<F10>', lambda e: (root.withdraw(), root.after(1800, app.show_window)))
        print('Preview ready. F6 busy; F7 done; F8 error; F9 motion; F10 hide/show.', flush=True)
        root.mainloop()


if __name__ == '__main__':
    main()
