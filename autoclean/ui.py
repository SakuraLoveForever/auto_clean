from __future__ import annotations

import tkinter as tk
import os
import subprocess
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from typing import Any

import pystray
from PIL import Image, ImageDraw

from .boostnet_cleanup import CleanupResult as BoostNetCleanupResult
from .cleaners import CLEANERS, RAMMAP_MISSING_MESSAGE, CleanerDefinition, CleanResult, detect_running_app_root, find_rammap, is_admin, validate_app_cache_root
from .config import load_config, save_config
from .motion import Motion, blend, system_animations_enabled
from .logfile import append_log, ensure_log_file, log_path
from .scheduler import is_due, next_run, parse_time
from .startup import is_startup_enabled, launch_cleanmgr_settings, set_startup
from .reporting import boostnet_lines, clean_report, scan_report
from .tasks import CleanupTasks
from .view import BLUE, BLUE_DARK, DARK, Tooltips, ViewStyle

APP_CACHE_SCOPE = "仅清理可重建的缓存和临时文件。聊天数据库、接收文件、图片和视频原件会保留。运行中的应用可能锁定缓存。"


class AutoCleanApp:
    def __init__(self, root: tk.Tk, start_hidden: bool = False, *, tasks: CleanupTasks | None = None,
                 skip_startup_cleanup: bool = False) -> None:
        self.root = root
        self.config = load_config()
        self.clean_vars: dict[str, tk.BooleanVar] = {}
        self.busy = False
        self.exiting = False
        self.tasks = tasks if tasks is not None else CleanupTasks()
        self._message_job = None
        self._scheduler_job = None
        self._startup_job = None
        self._hide_job = None
        self.tray_icon: pystray.Icon | None = None
        root.title("AutoClean - 定时自动清理")
        root.configure(bg=DARK["bg"])
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._system_motion_enabled = system_animations_enabled()
        self.motion = Motion(root, bool(self.config["settings"].get("animations_enabled", True)) and self._system_motion_enabled)
        self._height_target: int | None = None
        self._auto_height = True
        self._height_requested_size: tuple[int, int] | None = None
        self._marker_bounds = (0.0, 0.0)
        self._marker_target = None
        self._styles()
        self._build_ui()
        self._install_button_motion(root)
        root.bind("<Configure>", self._height_configured, add="+")
        root.bind("<Unmap>", self._motion_visibility, add="+")
        root.bind("<Map>", self._motion_visibility, add="+")
        root.bind("<Destroy>", self._motion_destroy, add="+")
        self._create_tray()
        self._sync_startup()
        self._log("AutoClean 已启动，配置已载入。")
        rammap = find_rammap()
        self._log(f"RAMMap 程序：{rammap}" if rammap else RAMMAP_MISSING_MESSAGE)
        self._message_job = root.after(50, self._dispatch_messages)
        self._scheduler_job = root.after(1500, self._scheduler_tick)
        if start_hidden or bool(self.config["settings"].get("start_minimized", False)):
            self._hide_job = root.after(50, root.withdraw)
        if not skip_startup_cleanup:
            self._startup_job = root.after(100, self._clean_on_startup)

    def _clean_on_startup(self) -> None:
        self._startup_job = None
        if self.exiting or not self.config["settings"].get("clean_on_startup", True):
            return
        keys = self._selected()
        if keys:
            self._start_clean(keys, False)

    def _styles(self) -> None:
        self._view_style = ViewStyle(self.root)

    def _build_ui(self) -> None:
        self._tooltips = Tooltips(self.root)
        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill="both", expand=True)
        actions = ttk.Frame(outer)
        actions.pack(side="bottom", fill="x", pady=(4, 0))
        actions.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(actions, text="就绪", style="Muted.TLabel")
        self.status_label.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.status_label.bind("<Configure>", lambda event: self.status_label.configure(wraplength=max(1, event.width - 8)))
        self.progress = tk.Canvas(actions, width=44, height=5, bg=DARK["border"], highlightthickness=0)
        self._progress_bands = [
            self.progress.create_rectangle(0, 0, 4, 5, fill=blend(DARK["border"], "#93c5fd", strength), outline="")
            for strength in (.15, .4, .7, 1, .7, .4, .15)
        ]
        self.scan_button = ttk.Button(actions, text="扫描", style="Secondary.TButton", command=self.scan_selected)
        self.scan_button.grid(row=0, column=2, padx=(0, 4))
        self.clean_button = ttk.Button(actions, text="立即清理", style="Primary.TButton", command=self.clean_now)
        self.clean_button.grid(row=0, column=3)

        self.clean_notebook = ttk.Notebook(outer)
        self.clean_notebook.pack(fill="both", expand=True)
        self.nav_marker = tk.Frame(self.clean_notebook, bg="#60a5fa", height=2)
        self.clean_notebook.bind("<Configure>", self._move_nav_marker, add="+")
        for title, build in (
            ("磁盘清理", self._build_disk_tab),
            ("应用缓存", self._build_app_cache_tab),
            ("RAMMap 内存清理", self._build_rammap_tab),
            ("设置", self._build_settings_tab),
            ("日志", self._build_log_tab),
        ):
            page = ttk.Frame(self.clean_notebook, style="Card.TFrame", padding=5)
            self.clean_notebook.add(page, text=title)
            build(page)

        self._update_next_run()
        self.root.update_idletasks()
        # Keep two lines available for long completion messages.
        actions.rowconfigure(0, minsize=self.status_label.winfo_reqheight() * 2)
        self._minimum_width = self.root.winfo_reqwidth()
        self.clean_notebook.bind("<<NotebookTabChanged>>", self._fit_clean_tab)
        self._fit_clean_tab()
        self._move_nav_marker()

    def _add_cleaner(self, page: ttk.Frame, item: CleanerDefinition, extra_help: str = "") -> ttk.Frame:
        row = ttk.Frame(page, style="Card.TFrame")
        row.pack(fill="x", pady=(0, 2))
        row.columnconfigure(0, weight=1)
        var = tk.BooleanVar(value=bool(self.config["cleaners"].get(item.key, False)))
        self.clean_vars[item.key] = var
        checkbox = ttk.Checkbutton(row, text=item.name, variable=var, command=self._save_cleaners)
        checkbox.grid(row=0, column=0, sticky="w")
        self._tooltips.bind(checkbox, "\n".join(part for part in (item.description, item.warning, extra_help) if part))
        return row

    def _build_disk_tab(self, disk_tab: ttk.Frame) -> None:
        for item in (entry for entry in CLEANERS if entry.kind not in {"rammap", "app_cache"}):
            row = self._add_cleaner(disk_tab, item)
            if item.key == "cleanmgr_99":
                configure = ttk.Button(row, text="配置 C 盘清理项目", style="Small.TButton", command=self._configure_cleanmgr)
                configure.grid(row=0, column=1)
                self._tooltips.bind(configure, "首次清理 C 盘前，请在此配置要清理的项目。")

    def _build_app_cache_tab(self, app_cache_tab: ttk.Frame) -> None:
        self.app_root_vars: dict[str, tk.StringVar] = {}
        for item in (entry for entry in CLEANERS if entry.kind == "app_cache"):
            row = self._add_cleaner(app_cache_tab, item, APP_CACHE_SCOPE)
            config_key = "wechat_root" if item.key == "wechat_cache" else "qq_root"
            root_var = tk.StringVar(value=str(self.config["app_cache"].get(config_key, "")))
            self.app_root_vars[item.key] = root_var
            path_row = ttk.Frame(row, style="Card.TFrame")
            path_row.grid(row=1, column=0, sticky="ew", padx=(18, 0), pady=(2, 0))
            ttk.Label(path_row, text="目录", style="Muted.Card.TLabel").pack(side="left")
            ttk.Entry(path_row, width=14, textvariable=root_var, state="readonly").pack(side="left", fill="x", expand=True, padx=4)
            ttk.Button(path_row, text="选择…", style="Small.TButton", command=lambda key=item.key: self._browse_app_cache_root(key)).pack(side="left")
            ttk.Button(path_row, text="进程检测", style="Small.TButton", command=lambda key=item.key: self._detect_app_cache_process(key)).pack(side="left", padx=(4, 0))
            ttk.Button(path_row, text="自动", style="Small.TButton", command=lambda key=item.key: self._use_auto_app_cache_root(key)).pack(side="left", padx=(4, 0))

    def _build_rammap_tab(self, rammap_tab: ttk.Frame) -> None:
        status = RAMMAP_MISSING_MESSAGE
        if find_rammap():
            status = "RAMMap 已就绪" if is_admin() else "RAMMap 已找到，清理时由 Windows 请求管理员授权"
        ttk.Label(rammap_tab, text=status, style="Muted.Card.TLabel").pack(anchor="w", pady=(0, 4))
        for item in (entry for entry in CLEANERS if entry.kind == "rammap"):
            self._add_cleaner(rammap_tab, item)

    def _build_settings_tab(self, page: ttk.Frame) -> None:
        heading = ttk.Frame(page, style="Card.TFrame")
        heading.pack(fill="x", pady=(0, 2))
        ttk.Label(heading, text="定时设置", style="Section.Card.TLabel").pack(side="left")
        self.next_label = ttk.Label(heading, text="下次清理：未启用", style="Muted.Card.TLabel")
        self.next_label.pack(side="right")
        schedule = self.config["schedule"]
        self.schedule_enabled = tk.BooleanVar(value=bool(schedule.get("enabled")))
        ttk.Checkbutton(page, text="定时清理所选项目", variable=self.schedule_enabled, command=self._schedule_preview).pack(anchor="w", pady=(0, 2))
        self.schedule_mode = tk.StringVar(value=str(schedule.get("mode", "daily")))
        times = ttk.Frame(page, style="Card.TFrame")
        times.pack(fill="x", pady=(0, 2))
        ttk.Radiobutton(times, text="每隔", variable=self.schedule_mode, value="interval", command=self._schedule_preview).pack(side="left")
        self.interval_hours = tk.StringVar(value=str(schedule.get("interval_hours", 24)))
        ttk.Spinbox(times, from_=1, to=168, width=4, textvariable=self.interval_hours).pack(side="left", padx=4)
        ttk.Label(times, text="小时", style="Card.TLabel").pack(side="left", padx=(0, 12))
        daily = ttk.Radiobutton(times, text="每天", variable=self.schedule_mode, value="daily", command=self._schedule_preview)
        daily.pack(side="left")
        self.daily_time = tk.StringVar(value=str(schedule.get("daily_time", "03:00")))
        time_entry = ttk.Entry(times, width=5, textvariable=self.daily_time)
        time_entry.pack(side="left", padx=4)
        for control in (daily, time_entry):
            self._tooltips.bind(control, "输入 24 小时制时间，例如 21:15。")
        ttk.Button(page, text="保存定时设置", style="Small.TButton", command=self.save_schedule).pack(anchor="w", pady=(2, 0))

        ttk.Separator(page).pack(fill="x", pady=5)
        ttk.Label(page, text="程序设置", style="Section.Card.TLabel").pack(anchor="w")
        options = ttk.Frame(page, style="Card.TFrame")
        options.pack(fill="x", pady=(2, 0))
        options.columnconfigure(0, weight=1)
        options.columnconfigure(1, weight=1)
        self.startup_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text="开机时自动启动", variable=self.startup_var, command=self._toggle_startup).grid(row=0, column=0, sticky="w")
        self.start_minimized_var = tk.BooleanVar(value=bool(self.config["settings"].get("start_minimized", False)))
        ttk.Checkbutton(options, text="启动时隐藏到托盘", variable=self.start_minimized_var, command=self._save_settings).grid(row=1, column=0, sticky="w")
        self.hide_var = tk.BooleanVar(value=bool(self.config["settings"].get("hide_on_close", True)))
        ttk.Checkbutton(options, text="关闭窗口后隐藏到托盘", variable=self.hide_var, command=self._save_settings).grid(row=0, column=1, sticky="w")
        self.hide_cleanup_windows_var = tk.BooleanVar(value=bool(self.config["settings"].get("hide_cleanup_windows", True)))
        ttk.Checkbutton(options, text="清理时隐藏弹窗", variable=self.hide_cleanup_windows_var, command=self._save_settings).grid(row=1, column=1, sticky="w")
        self.boostnet_cleanup_var = tk.BooleanVar(value=self.config["settings"].get("boostnet_cleanup_enabled") is True)
        boostnet_cleanup = ttk.Checkbutton(
            options, text="自动清理 BoostNet 异常副本", variable=self.boostnet_cleanup_var,
            command=self._save_boostnet_setting,
        )
        boostnet_cleanup.grid(row=2, column=0, columnspan=2, sticky="w")
        self._tooltips.bind(boostnet_cleanup, "每 30 秒后台检查。仅处理已进入退出状态且持续占用 CPU 的 BoostNet 副本。")
        self.animations_var = tk.BooleanVar(value=bool(self.config["settings"].get("animations_enabled", True)))
        animations = ttk.Checkbutton(options, text="启用界面动效", variable=self.animations_var, command=self._save_settings)
        animations.grid(row=3, column=0, sticky="w")
        self.motion_preference_label = ttk.Label(options, style="Muted.Card.TLabel")
        self.motion_preference_label.grid(row=3, column=1, sticky="w")
        self._update_motion_preference()
        self._tooltips.bind(animations, "同时遵循 Windows 的客户区动画设置。关闭后仍显示静态操作状态。")
        self.clean_on_startup_var = tk.BooleanVar(value=bool(self.config["settings"].get("clean_on_startup", True)))
        clean_on_startup = ttk.Checkbutton(options, text="启动时自动清理一次", variable=self.clean_on_startup_var, command=self._save_settings)
        clean_on_startup.grid(row=4, column=0, columnspan=2, sticky="w")
        self._tooltips.bind(clean_on_startup, "每次启动 AutoClean 后按已勾选项目清理一次，后台启动也执行；从托盘恢复窗口不会重复，无勾选项目时跳过。")

    def _build_log_tab(self, page: ttk.Frame) -> None:
        log_header = ttk.Frame(page, style="Card.TFrame")
        log_header.pack(fill="x", pady=(0, 3))
        ttk.Button(log_header, text="打开日志", style="Small.TButton", command=self._open_log_file).pack(side="left")
        ttk.Button(log_header, text="日志位置", style="Small.TButton", command=self._open_log_location).pack(side="left", padx=(5, 0))
        self.log_frame = tk.Frame(page, bg=DARK["border"], highlightthickness=1, highlightbackground=DARK["border"])
        self.log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(self.log_frame, width=24, height=8, bg=DARK["field"], fg=DARK["text"], insertbackground=DARK["text"], relief="flat", borderwidth=0, padx=4, pady=3, font=("Microsoft YaHei UI", 8), state="disabled", wrap="word")
        scroll = ttk.Scrollbar(self.log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _fit_clean_tab(self, event: tk.Event | None = None) -> None:
        old_minimum = self.root.minsize()[1]
        auto_fit = self._auto_height and (event is None or self.root.winfo_height() <= old_minimum + 2 or "height" in self.motion.jobs)
        active_tab = self.clean_notebook.nametowidget(self.clean_notebook.select())
        self.clean_notebook.configure(height=active_tab.winfo_reqheight())
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        self._move_nav_marker()
        if height == self._height_target:
            return
        self._height_target = height
        self.motion.cancel("height")
        if not auto_fit:
            self.root.minsize(self._minimum_width, height)
            return
        start = self.root.winfo_height()
        self.root.minsize(self._minimum_width, min(start, height))

        def resize(progress: float) -> None:
            width = max(self.root.winfo_width(), self._minimum_width)
            frame_height = round(start + (height - start) * progress)
            self._height_requested_size = (width, frame_height)
            self.root.geometry(f"{width}x{frame_height}")
            if progress == 1:
                self.root.minsize(self._minimum_width, height)

        self.motion.animate("height", 200 if event is not None else 1, resize)

    def _height_configured(self, event: tk.Event) -> None:
        if event.widget is self.root and "height" in self.motion.jobs:
            # Configure notifications may describe an older queued geometry.
            actual_size = (self.root.winfo_width(), self.root.winfo_height())
            if actual_size != self._height_requested_size:
                # A native/user resize takes ownership; subsequent tabs keep that size.
                self._take_height_control()

    def _take_height_control(self) -> None:
        self.motion.cancel("height")
        self._auto_height = False
        self.root.minsize(self._minimum_width, self._height_target)

    def _move_nav_marker(self, event: tk.Event | None = None) -> None:
        selected = self.clean_notebook.index("current")
        edges = []
        # Use native tab hit-testing so fonts, DPI and tab padding stay authoritative.
        for x in range(0, self.clean_notebook.winfo_width(), 2):
            try:
                if self.clean_notebook.index(f"@{x},8") == selected:
                    edges.append(x)
            except tk.TclError:
                pass
        if not edges:
            return
        left, right = float(edges[0] + 4), float(edges[-1] - 2)
        start_left, start_right = self._marker_bounds
        if (left, right) == self._marker_target:
            return
        self._marker_target = (left, right)
        tab_height = self.clean_notebook.nametowidget(self.clean_notebook.select()).winfo_y()

        def draw(progress: float) -> None:
            a = start_left + (left - start_left) * progress
            b = start_right + (right - start_right) * progress
            self._marker_bounds = (a, b)
            self.nav_marker.place(x=round(a), y=max(1, tab_height - 3), width=max(1, round(b - a)), height=2)
            self.nav_marker.lift()

        self.motion.animate("navigation", 200, draw)

    def _install_button_motion(self, parent: tk.Widget) -> None:
        style = ttk.Style(self.root)
        for widget in parent.winfo_children():
            if isinstance(widget, ttk.Button):
                base = widget.cget("style") or "TButton"
                name = f"Motion{str(widget)}.{base}"
                normal = style.lookup(base, "background")
                hover = "#3b82f6" if base == "Primary.TButton" else "#36568a"
                colors = [normal]
                style.configure(name, background=normal, focuscolor="#93c5fd", focusthickness=1)
                style.map(name, background=[("disabled", DARK["small"])], foreground=[("disabled", DARK["muted"])])
                widget.configure(style=name)

                def change(event=None, button=widget, style_name=name, current=colors, rest=normal, hot=hover):
                    target = rest
                    if not button.instate(["disabled"]):
                        target = BLUE_DARK if button.instate(["pressed"]) else hot if button.instate(["active"]) else rest
                    start = current[0]
                    if start == target:
                        self.motion.cancel(f"button:{button}")
                        return

                    def draw(progress):
                        current[0] = blend(start, target, progress)
                        style.configure(style_name, background=current[0])

                    self.motion.animate(f"button:{button}", 80 if button.instate(["pressed"]) else 120, draw)

                # Run after native class state updates; never replace native bindings.
                tag = f"Motion:{widget}"
                widget.bindtags((*widget.bindtags(), tag))
                for event in ("<Enter>", "<Leave>", "<ButtonPress-1>", "<ButtonRelease-1>", "<FocusIn>", "<FocusOut>", "<KeyPress-space>", "<KeyRelease-space>"):
                    widget.bind_class(tag, event, change)
            self._install_button_motion(widget)

    def _busy_motion(self) -> None:
        self.motion.cancel("busy")
        if not self.busy:
            return
        def draw(progress: float) -> None:
            x = -28 + progress * 72
            for index, item in enumerate(self._progress_bands):
                left = x + index * 4
                self.progress.coords(item, left, 0, left + 4, 5)
        if self.motion.active:
            self.motion.animate("busy", 1000, draw, repeat=True)
        else:
            draw(.5)

    def _motion_visibility(self, event: tk.Event) -> None:
        if event.widget is self.root:
            visible = self.root.winfo_ismapped() and self.root.state() != "iconic"
            self.motion.set_visible(bool(visible))
            self._busy_motion()

    def _motion_destroy(self, event: tk.Event) -> None:
        if event.widget is self.root:
            self.motion.close()

    def _selected(self) -> list[str]:
        return [key for key, var in self.clean_vars.items() if var.get()]

    def _save_cleaners(self) -> None:
        for key, var in self.clean_vars.items():
            self.config["cleaners"][key] = var.get()
        save_config(self.config)

    def _app_cache_roots(self) -> dict[str, str]:
        return {key: var.get() for key, var in self.app_root_vars.items()}

    @staticmethod
    def _app_cache_config_key(key: str) -> str:
        return "wechat_root" if key == "wechat_cache" else "qq_root"

    def _browse_app_cache_root(self, key: str) -> None:
        app_name = "微信" if key == "wechat_cache" else "QQ"
        selected = filedialog.askdirectory(title=f"选择{app_name}数据目录")
        if not selected:
            return
        root = validate_app_cache_root(key, selected)
        if root is None:
            messagebox.showerror(
                "目录无法识别",
                f"该目录不像{app_name}数据目录，或清理范围过大。\n\n请选择 xwechat_files、WeChat Files、Tencent Files、nt_qq 或 QQNT 目录。",
            )
            return
        self.app_root_vars[key].set(str(root))
        self.config["app_cache"][self._app_cache_config_key(key)] = str(root)
        save_config(self.config)
        self._log(f"已设置{app_name}数据目录：{root}")

    def _use_auto_app_cache_root(self, key: str) -> None:
        app_name = "微信" if key == "wechat_cache" else "QQ"
        self.app_root_vars[key].set("")
        self.config["app_cache"][self._app_cache_config_key(key)] = ""
        save_config(self.config)
        self._log(f"{app_name}缓存目录已恢复自动检测。")

    def _detect_app_cache_process(self, key: str) -> None:
        app_name = "微信" if key == "wechat_cache" else "QQ"
        root, detail = detect_running_app_root(key)
        if root is None:
            messagebox.showinfo("进程检测", detail)
            self._log(detail)
            return
        self.app_root_vars[key].set(str(root))
        self.config["app_cache"][self._app_cache_config_key(key)] = str(root)
        save_config(self.config)
        self._log(f"{detail}：{root}")
        messagebox.showinfo("检测成功", f"已找到{app_name}数据目录：\n{root}")

    def _save_settings(self) -> None:
        self.config["settings"]["start_minimized"] = self.start_minimized_var.get()
        self.config["settings"]["clean_on_startup"] = self.clean_on_startup_var.get()
        self.config["settings"]["hide_on_close"] = self.hide_var.get()
        self.config["settings"]["hide_cleanup_windows"] = self.hide_cleanup_windows_var.get()
        self.config["settings"]["animations_enabled"] = self.animations_var.get()
        self._update_motion_preference()
        save_config(self.config)

    def _update_motion_preference(self) -> None:
        self._system_motion_enabled = system_animations_enabled()
        self.motion_preference_label.configure(text="跟随 Windows 动画设置" if self._system_motion_enabled else "系统动画已关闭")
        self.motion.set_enabled(self.animations_var.get() and self._system_motion_enabled)
        self._busy_motion()

    def _save_boostnet_setting(self) -> None:
        boostnet_enabled = self.boostnet_cleanup_var.get()
        self.config["settings"]["boostnet_cleanup_enabled"] = boostnet_enabled
        if not boostnet_enabled:
            self.tasks.cancel_boostnet()
        save_config(self.config)

    def _sync_startup(self) -> None:
        actual = is_startup_enabled()
        self.startup_var.set(actual)
        self.config["settings"]["start_with_windows"] = actual
        save_config(self.config)

    def _toggle_startup(self) -> None:
        requested = self.startup_var.get()
        try:
            set_startup(requested)
            self.config["settings"]["start_with_windows"] = requested
            save_config(self.config)
            self._log("已启用开机自启动。" if requested else "已关闭开机自启动。")
        except OSError as exc:
            self.startup_var.set(not requested)
            messagebox.showerror("设置失败", f"无法修改开机自启动：\n{exc}")

    def _preview_schedule(self) -> dict[str, Any]:
        schedule = dict(self.config["schedule"])
        schedule["enabled"] = self.schedule_enabled.get()
        schedule["mode"] = self.schedule_mode.get()
        try:
            schedule["interval_hours"] = int(self.interval_hours.get())
        except ValueError:
            schedule["interval_hours"] = 24
        schedule["daily_time"] = self.daily_time.get().strip()
        return schedule

    def _schedule_preview(self) -> None:
        self._update_next_run(self._preview_schedule())

    def save_schedule(self) -> None:
        try:
            hours = int(self.interval_hours.get())
            if not 1 <= hours <= 168:
                raise ValueError("间隔小时数必须在 1 到 168 之间")
            parse_time(self.daily_time.get())
        except ValueError as exc:
            messagebox.showerror("定时设置无效", str(exc))
            return
        schedule = self.config["schedule"]
        schedule.update(enabled=self.schedule_enabled.get(), mode=self.schedule_mode.get(), interval_hours=hours, daily_time=self.daily_time.get().strip())
        save_config(self.config)
        self._update_next_run()
        self._log("定时设置已保存。")

    def _update_next_run(self, schedule: dict[str, Any] | None = None) -> None:
        try:
            upcoming = next_run(schedule or self.config["schedule"])
            text = "未启用" if upcoming is None else upcoming.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            text = "时间格式无效"
        self.next_label.configure(text=f"下次清理：{text}")

    def _set_busy(self, busy: bool, status: str = "就绪") -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.scan_button.configure(state=state)
        self.clean_button.configure(state=state)
        if busy:
            self.progress.grid(row=0, column=1, padx=(0, 5))
        else:
            self.progress.grid_remove()
        self._busy_motion()
        self.motion.cancel("completion")
        self.status_label.configure(text=status, foreground=DARK["muted"])
        if not busy and status != "就绪":
            self.motion.animate("completion", 360, lambda progress: self.status_label.configure(foreground=blend("#93c5fd", DARK["muted"], progress)))

    def _log(self, text: str) -> None:
        timestamp = datetime.now()
        line = f"[{timestamp:%H:%M:%S}] {text}"
        follow_tail = self.log_text.yview()[1] >= 0.995
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        if follow_tail:
            self.log_text.see("end")
        self.log_text.configure(state="disabled")
        try:
            append_log(text, now=timestamp)
        except OSError:
            pass

    def _open_log_file(self) -> None:
        try:
            target = ensure_log_file()
            os.startfile(str(target))
            self._log(f"已打开日志文件：{target}")
        except OSError as exc:
            messagebox.showerror("无法打开日志", f"日志文件：{log_path()}\n\n{exc}")

    def _open_log_location(self) -> None:
        try:
            target = ensure_log_file()
            subprocess.Popen(["explorer.exe", "/select,", str(target)])
            self._log(f"已在资源管理器中定位日志：{target}")
        except OSError as exc:
            messagebox.showerror("无法打开日志位置", f"日志文件：{log_path()}\n\n{exc}")

    def scan_selected(self) -> None:
        if self.exiting or self.busy:
            return
        keys = self._selected()
        if not keys:
            messagebox.showinfo("没有清理项目", "请至少勾选一个清理项目。")
            return
        if self.tasks.start("scan", keys, self._app_cache_roots()):
            self._set_busy(True, "正在扫描…")

    def _scan_done(self, results: list[CleanResult]) -> None:
        report = scan_report(results)
        self._set_busy(False, report.status)
        for line in report.lines:
            self._log(line)

    def clean_now(self) -> None:
        keys = self._selected()
        if not keys:
            messagebox.showinfo("没有清理项目", "请至少勾选一个清理项目。")
            return
        self._start_clean(keys, False)

    def _start_clean(self, keys: list[str], scheduled: bool) -> None:
        if self.exiting or self.busy:
            return
        if not self.tasks.start("clean", keys, self._app_cache_roots(), hide_windows=self.hide_cleanup_windows_var.get()):
            return
        self._set_busy(True, "正在清理…")
        self._log("定时清理开始。" if scheduled else "手动清理开始。")

    def _clean_done(self, results: list[CleanResult]) -> None:
        report = clean_report(results)
        for line in report.lines:
            self._log(line)
        self._set_busy(False, report.status)
        self.config["schedule"]["last_run"] = datetime.now().isoformat(timespec="seconds")
        try:
            save_config(self.config)
        except OSError as exc:
            self._log(f"保存最近清理时间失败：{exc}")
        self._update_next_run()

    def _start_boostnet_check(self) -> None:
        self.tasks.start_boostnet(self.config["settings"].get("boostnet_cleanup_enabled") is True)

    def _boostnet_check_done(self, result: BoostNetCleanupResult) -> None:
        for line in boostnet_lines(result):
            self._log(line)

    def _dispatch_messages(self) -> None:
        self._message_job = None
        if self.exiting:
            return
        try:
            for message in self.tasks.drain():
                if message.kind == "command":
                    {"show": self.show_window, "clean": self.clean_now, "exit": self.exit_app}[message.action]()
                elif message.action == "progress":
                    self.status_label.configure(text=message.value)
                elif message.action == "error":
                    label = {"scan": "扫描", "clean": "清理", "boostnet": "BoostNet 异常副本清理"}[message.kind]
                    text = f"{label}失败：{message.value}"
                    if message.kind != "boostnet":
                        self._set_busy(False, text)
                    self._log(text)
                elif message.kind == "scan":
                    self._scan_done(message.value)
                elif message.kind == "clean":
                    self._clean_done(message.value)
                else:
                    self._boostnet_check_done(message.value)
        finally:
            # A failed view callback must not disable the tray/message pump.
            if not self.exiting:
                self._message_job = self.root.after(50, self._dispatch_messages)

    def _scheduler_tick(self) -> None:
        self._scheduler_job = None
        if self.exiting:
            return
        self._start_boostnet_check()
        try:
            due = is_due(self.config["schedule"])
        except ValueError as exc:
            due = False
            self._log(f"定时设置错误：{exc}")
        if due and not self.busy and self._selected():
            self._start_clean(self._selected(), True)
        self._update_next_run()
        self._scheduler_job = self.root.after(30_000, self._scheduler_tick)

    def _configure_cleanmgr(self) -> None:
        try:
            launch_cleanmgr_settings()
            self._log("已打开 C 盘清理项目配置窗口。")
        except OSError as exc:
            messagebox.showerror("无法启动磁盘清理", str(exc))

    @staticmethod
    def _tray_image() -> Image.Image:
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((5, 5, 59, 59), radius=14, fill=BLUE)
        draw.polygon([(20, 20), (44, 20), (40, 48), (24, 48)], fill="white")
        draw.rectangle((17, 15, 47, 21), fill="white")
        draw.rectangle((27, 10, 37, 16), fill="white")
        return image

    def _create_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("打开 AutoClean", lambda *_: self.tasks.post_command("show"), default=True),
            pystray.MenuItem("立即清理", lambda *_: self.tasks.post_command("clean")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda *_: self.tasks.post_command("exit")),
        )
        self.tray_icon = pystray.Icon("AutoClean", self._tray_image(), "AutoClean 定时清理", menu)
        self.tray_icon.run_detached()

    def show_window(self) -> None:
        self._update_motion_preference()
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def on_close(self) -> None:
        if self.hide_var.get() and self.tray_icon:
            self.root.withdraw()
            try:
                self.tray_icon.notify("AutoClean 仍在后台运行，定时清理不会中断。", "已隐藏到托盘")
            except Exception:
                pass
        else:
            self.exit_app()

    def exit_app(self) -> None:
        if self.exiting:
            return
        self.exiting = True
        self.tasks.close()
        for token in (self._message_job, self._scheduler_job, self._startup_job, self._hide_job):
            if token is not None:
                self.root.after_cancel(token)
        self._message_job = self._scheduler_job = self._startup_job = self._hide_job = None
        self.motion.close()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()
