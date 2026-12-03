"""Measure the same isolated Tk workload before/after motion (no fixed-FPS claim)."""
from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import sys
from time import monotonic, process_time
from pathlib import Path
import tkinter as tk

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.preview_motion import isolated_app
from autoclean import ui


def measure(module):
    with isolated_app(module) as (root, app):
        root.title(f"AutoClean automated measurement - {module.__name__}")
        frames, costs = [], []
        original_after = root.after

        def after(delay, callback=None, *args):
            if callback and callback.__qualname__.startswith('Motion.animate.<locals>.frame'):
                key = dict(zip(callback.__code__.co_freevars, (cell.cell_contents for cell in callback.__closure__)))['key']
                def observe():
                    frames.append((key, monotonic()))
                    started = monotonic()
                    callback(*args)
                    costs.append((monotonic() - started) * 1000)
                return original_after(delay, observe)
            return original_after(delay, callback, *args)

        root.after = after
        root.tk.eval('''
            set ::progress_frames 0
            rename ttk::progressbar::Autoincrement ttk::progressbar::OriginalAutoincrement
            proc ttk::progressbar::Autoincrement {args} {
                incr ::progress_frames
                tailcall ttk::progressbar::OriginalAutoincrement {*}$args
            }
        ''')

        def settle(milliseconds):
            root.after(milliseconds, root.quit)
            root.mainloop()

        settle(350)
        result = {}

        def phase(name, milliseconds):
            print(f"Measuring {module.__name__}: {name}", file=sys.stderr, flush=True)
            samples = []
            visual_start = len(frames)
            native_start = int(root.tk.getvar('progress_frames'))
            cpu_start, wall_start = process_time(), monotonic()
            running = True

            def heartbeat():
                samples.append(monotonic())
                if running:
                    root.after(10, heartbeat)

            root.after(10, heartbeat)
            settle(milliseconds)
            running = False
            # Cancel only this phase's heartbeat, not application animations.
            for job in root.tk.call('after', 'info'):
                script = str(root.tk.call('after', 'info', job))
                if 'heartbeat' in script:
                    root.after_cancel(job)
            elapsed = monotonic() - wall_start
            root.update_idletasks()
            intervals = [(b - a) * 1000 for a, b in zip(samples, samples[1:])]
            visual = frames[visual_start:]
            visual_intervals = []
            last = {}
            for key, now in visual:
                if key in last:
                    visual_intervals.append((now - last[key]) * 1000)
                last[key] = now
            def summary(values):
                return {'median_ms': round(statistics.median(values), 2), 'max_ms': round(max(values), 2)} if values else None
            result[name] = {
                'wall_s': round(elapsed, 3),
                'cpu_ms': round((process_time() - cpu_start) * 1000, 2),
                'heartbeat': summary(intervals),
                'python_visual_callbacks': len(visual),
                'native_progress_callbacks': int(root.tk.getvar('progress_frames')) - native_start,
                'visual_intervals': summary(visual_intervals),
                'visual_callback_cost': summary(costs[visual_start:]),
                'pending_visual_jobs': list(app.motion.jobs) if hasattr(app, 'motion') else None,
                'selected_tab': app.clean_notebook.index('current'),
                'height': root.winfo_height(), 'minimum_height': root.minsize()[1],
            }

        for delay, index in enumerate((1, 4, 2, 0, 3)):
            root.after(delay * 40, app.clean_notebook.select, index)
        phase('rapid_tabs', 850)
        app._set_busy(True, '正在扫描预览数据…')
        phase('busy', 1000)
        app._set_busy(False, '扫描完成：12 个文件')
        settle(450)
        phase('idle', 650)
        app._set_busy(True, '正在扫描预览数据…')
        root.withdraw()
        settle(80)
        phase('hidden_busy', 650)
        root.deiconify()
        root.state('normal')
        settle(80)
        phase('restored_busy', 700)
        if hasattr(app, 'animations_var'):
            app.animations_var.set(False)
            app._save_settings()
            phase('disabled_busy', 650)
        return result


def measure_timers():
    root = tk.Tk()
    root.title('AutoClean timer interval measurement')
    root.geometry('400x180')
    root.update()
    result = {}
    try:
        for delay in (8, 10, 12, 16):
            samples, costs = [], []
            def tick():
                started = monotonic()
                samples.append(started)
                if len(samples) < 40:
                    root.after(delay, tick)
                else:
                    root.quit()
                costs.append((monotonic() - started) * 1000)
            root.after(delay, tick)
            root.mainloop()
            intervals = [(b - a) * 1000 for a, b in zip(samples, samples[1:])]
            result[str(delay)] = {
                'callbacks': len(samples),
                'interval_median_ms': round(statistics.median(intervals), 3),
                'interval_max_ms': round(max(intervals), 3),
                'callback_cost_median_ms': round(statistics.median(costs), 3),
                'callback_cost_max_ms': round(max(costs), 3),
            }
    finally:
        root.destroy()
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--timers', action='store_true')
    options = parser.parse_args()
    results = {}
    if options.timers:
        results['timers'] = measure_timers()
    elif options.baseline:
        spec = importlib.util.spec_from_file_location('autoclean.ui_baseline', options.baseline)
        baseline = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(baseline)
        results['baseline'] = measure(baseline)
    if not options.timers:
        results['motion'] = measure(ui)
    data = json.dumps(results, ensure_ascii=False, indent=2)
    print(data)
    if options.output:
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(data + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
