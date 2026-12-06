from __future__ import annotations

import threading
import tkinter as tk
import os
import subprocess
from datetime import datetime
from tkinter import filedialog, messagebox, ttk
from typing import Any

import pystray
from PIL import Image, ImageDraw, ImageTk

from .boostnet_cleanup import CleanupResult as BoostNetCleanupResult, clean_stalled_duplicates
from .cleaners import CLEANERS, RAMMAP_MISSING_MESSAGE, CleanerDefinition, CleanResult, detect_running_app_root, find_rammap, format_bytes, is_admin, run_selected, scan_cleaner, validate_app_cache_root
from .config import load_config, save_config
from .motion import Motion, blend, system_animations_enabled
from .logfile import append_log, ensure_log_file, log_path
from .scheduler import is_due, next_run, parse_time
from .startup import is_startup_enabled, launch_cleanmgr_settings, set_startup

BLUE, BLUE_DARK = "#2563eb", "#1d4ed8"
DARK = {"bg": "#111827", "card": "#1f2937", "text": "#f3f4f6", "muted": "#9ca3af", "border": "#374151", "field": "#111827", "button": "#263b65", "small": "#374151"}
APP_CACHE_SCOPE = "仅清理可重建的缓存和临时文件。聊天数据库、接收文件、图片和视频原件会保留。运行中的应用可能锁定缓存。"


class _Tooltips:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self._pending: str | None = None
        self._popup: tk.Toplevel | None = None
        for event in ("<ButtonPress>", "<Escape>", "<<NotebookTabChanged>>"):
            root.bind(event, self.hide, add="+")
        for event in ("<Unmap>", "<Destroy>"):
            root.bind(event, self._window_hidden, add="+")

    def bind(self, widget: tk.Widget, text: str) -> None:
        widget.bind("<Enter>", lambda _: self._schedule(widget, text), add="+")
        for event in ("<Leave>", "<ButtonPress>"):
            widget.bind(event, self.hide, add="+")

    def _schedule(self, widget: tk.Widget, text: str) -> None:
        self.hide()
        self._pending = self.root.after(450, self._show, widget, text)

    def hide(self, _event: tk.Event | None = None) -> None:
        if self._pending is not None:
            self.root.after_cancel(self._pending)
            self._pending = None
        if self._popup is not None:
            if self._popup.winfo_exists():
                self._popup.destroy()
            self._popup = None

    def _window_hidden(self, event: tk.Event) -> None:
        if event.widget is self.root:
            self.hide()

    def _show(self, widget: tk.Widget, text: str) -> None:
        self._pending = None
        if not widget.winfo_ismapped():
            return
        popup = tk.Toplevel(self.root)
        self._popup = popup
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.root)
        tk.Label(
            popup, text=text, justify="left", font=("Microsoft YaHei UI", 9),
            bg=DARK["card"], fg=DARK["text"], highlightbackground=DARK["muted"],
            highlightthickness=1, padx=8, pady=5,
            wraplength=min(self.root.winfo_pixels("3.5i"), self.root.winfo_width() - 24),
        ).pack()
        popup.update_idletasks()

        left = self.root.winfo_rootx()
        right = left + self.root.winfo_width()
        bottom = self.root.winfo_rooty() + self.root.winfo_height()
        screen_top = self.root.winfo_vrooty()
        screen_bottom = screen_top + self.root.winfo_vrootheight()
        height = popup.winfo_reqheight()
        x = max(left, min(widget.winfo_rootx(), right - popup.winfo_reqwidth()))
        y = widget.winfo_rooty() + widget.winfo_height() + 4
        above = widget.winfo_rooty() - height - 4
        if y + height > bottom and above >= screen_top:
            y = above
        y = max(screen_top, min(y, screen_bottom - height))
        popup.geometry(f"+{x}+{y}")
        popup.deiconify()


class AutoCleanApp:
    def __init__(self, root: tk.Tk, start_hidden: bool = False) -> None:
        self.root = root
        self.config = load_config()
        self.clean_vars: dict[str, tk.BooleanVar] = {}
        self.busy = False
        self.exiting = False
        self._boostnet_check: threading.Event | None = None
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
        root.after(1500, self._scheduler_tick)
        if start_hidden or bool(self.config["settings"].get("start_minimized", False)):
            root.after(50, root.withdraw)
        root.after(100, self._clean_on_startup)

    def _clean_on_startup(self) -> None:
        if self.exiting or not self.config["settings"].get("clean_on_startup", True):
            return
        keys = self._selected()
        if keys:
            self._start_clean(keys, False)

    def _styles(self) -> None:
        p = DARK
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure("TFrame", background=p["bg"])
        s.configure("Card.TFrame", background=p["card"])
        s.configure("TLabel", background=p["bg"], foreground=p["text"], font=("Microsoft YaHei UI", 9))
        s.configure("Card.TLabel", background=p["card"], foreground=p["text"], font=("Microsoft YaHei UI", 9))
        s.configure("Muted.Card.TLabel", background=p["card"], foreground=p["muted"], font=("Microsoft YaHei UI", 8))
        s.configure("Muted.TLabel", foreground=p["muted"], font=("Microsoft YaHei UI", 8))
        s.configure("Section.Card.TLabel", background=p["card"], foreground=p["text"], font=("Microsoft YaHei UI", 11, "bold"))
        for name in ("TCheckbutton", "TRadiobutton"):
            s.configure(name, background=p["card"], foreground=p["text"], font=("Microsoft YaHei UI", 9), padding=(2, 0))
            s.map(name, background=[("active", p["card"])], foreground=[("active", p["text"])])
        self._install_checkbox_indicator(s)
        s.configure("TEntry", fieldbackground=p["field"], foreground=p["text"], insertcolor=p["text"], bordercolor=p["border"], lightcolor=p["border"])
        s.configure("TSpinbox", fieldbackground=p["field"], background=p["small"], foreground=p["text"], arrowcolor=p["text"], bordercolor=p["border"], lightcolor=p["border"])
        s.configure("TSeparator", background=p["border"])
        s.configure("TNotebook", background=p["card"], bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"], borderwidth=0)
        s.configure("TNotebook.Tab", background=p["small"], foreground=p["text"], bordercolor=p["border"], lightcolor=p["border"], darkcolor=p["border"], padding=(8, 4), font=("Microsoft YaHei UI", 9))
        s.map("TNotebook.Tab", background=[("selected", BLUE)], foreground=[("selected", "white")], lightcolor=[("selected", BLUE)])
        s.configure("Primary.TButton", background=BLUE, foreground="white", padding=(10, 5), font=("Microsoft YaHei UI", 9, "bold"), borderwidth=0, width=0)
        s.map("Primary.TButton", background=[("disabled", p["small"]), ("active", BLUE_DARK)], foreground=[("disabled", p["muted"])])
        s.configure("Secondary.TButton", background=p["button"], foreground="#93b4ff", padding=(10, 5), font=("Microsoft YaHei UI", 9), borderwidth=0, width=0)
        s.map("Secondary.TButton", background=[("disabled", p["small"]), ("active", BLUE_DARK)], foreground=[("disabled", p["muted"]), ("active", "white")])
        s.configure("Small.TButton", background=p["small"], foreground=p["text"], padding=(6, 3), font=("Microsoft YaHei UI", 8), borderwidth=0, width=0)
        s.map("Small.TButton", background=[("active", p["button"])])
        s.configure("TScrollbar", background=p["small"], troughcolor=p["field"], bordercolor=p["border"], arrowcolor=p["muted"], lightcolor=p["small"], darkcolor=p["small"])
        s.map("TScrollbar", background=[("disabled", p["field"]), ("active", p["button"])])
        s.configure("TProgressbar", troughcolor=p["border"], background=BLUE, bordercolor=p["border"], lightcolor=BLUE, darkcolor=BLUE, thickness=5)

    def _install_checkbox_indicator(self, style: ttk.Style) -> None:
        """Use a filled blue box with a white tick instead of the theme's X mark."""
        unchecked = Image.new("RGBA", (18, 18), (0, 0, 0, 0))
        draw = ImageDraw.Draw(unchecked)
        draw.rounded_rectangle((1, 1, 16, 16), radius=4, fill=DARK["card"], outline=DARK["muted"], width=1)
        checked = Image.new("RGBA", (18, 18), (0, 0, 0, 0))
        draw = ImageDraw.Draw(checked)
        draw.rounded_rectangle((1, 1, 16, 16), radius=4, fill=BLUE, outline=BLUE, width=1)
        draw.line(((4, 9), (8, 13), (14, 5)), fill="white", width=3, joint="curve")
        unchecked_image = ImageTk.PhotoImage(unchecked, master=self.root)
        checked_image = ImageTk.PhotoImage(checked, master=self.root)
        self._check_images = (unchecked_image, checked_image)
        element = "AutoClean.indicator"
        style.element_create(element, "image", unchecked_image, ("selected", checked_image))
        style.layout(
            "TCheckbutton",
            [("Checkbutton.padding", {"sticky": "nswe", "children": [
                (element, {"side": "left", "sticky": ""}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"})
                ]}),
            ]})],
        )

    def _build_ui(self) -> None:
        self._tooltips = _Tooltips(self.root)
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
            status = "RAMMap 已就绪" if is_admin() else "RAMMap 已找到，运行清理需要管理员权限"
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
        if not boostnet_enabled and self._boostnet_check is not None:
            self._boostnet_check.set()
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
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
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
        keys = self._selected()
        if not keys:
            messagebox.showinfo("没有清理项目", "请至少勾选一个清理项目。")
            return
        self._set_busy(True, "正在扫描…")
        def worker() -> None:
            roots = self._app_cache_roots()
            results = [scan_cleaner(key, roots) for key in keys]
            self.root.after(0, lambda: self._scan_done(results))
        threading.Thread(target=worker, name="AutoCleanScan", daemon=True).start()

    def _scan_done(self, results: list[CleanResult]) -> None:
        files, size = sum(x.files for x in results), sum(x.bytes_freed for x in results)
        self._set_busy(False, f"扫描完成：{files} 个文件，约 {format_bytes(size)}")
        for item in results:
            self._log(f"扫描 {item.name}：{item.message or f'{item.files} 个文件，约 {format_bytes(item.bytes_freed)}'}")

    def clean_now(self) -> None:
        keys = self._selected()
        if not keys:
            messagebox.showinfo("没有清理项目", "请至少勾选一个清理项目。")
            return
        self._start_clean(keys, False)

    def _start_clean(self, keys: list[str], scheduled: bool) -> None:
        if self.busy:
            return
        self._set_busy(True, "正在清理…")
        self._log("定时清理开始。" if scheduled else "手动清理开始。")
        app_cache_roots = self._app_cache_roots()
        hide_windows = self.hide_cleanup_windows_var.get()
        def progress(text: str) -> None:
            self.root.after(0, lambda: self.status_label.configure(text=text))
        def worker() -> None:
            results = run_selected(keys, progress, app_cache_roots, hide_windows=hide_windows)
            self.root.after(0, lambda: self._clean_done(results))
        threading.Thread(target=worker, name="AutoCleanWorker", daemon=True).start()

    def _clean_done(self, results: list[CleanResult]) -> None:
        files, size = sum(x.files for x in results), sum(x.bytes_freed for x in results)
        unprocessed = sum(x.skipped if x.skipped else len(x.errors) for x in results)
        for item in results:
            detail = item.message or f"删除 {item.files} 个文件，释放 {format_bytes(item.bytes_freed)}"
            if item.skipped:
                detail += f"，跳过 {item.skipped} 项"
            if item.errors:
                detail += f"，{len(item.errors)} 个错误"
            self._log(f"{item.name}：{detail}")
            if item.unprocessed:
                self._log("  未能处理的项目：")
                for description in item.unprocessed:
                    self._log(f"    └ {description}")
                omitted = item.skipped - len(item.unprocessed)
                if omitted > 0:
                    self._log(f"    └ 另有 {omitted} 项未展开（详细记录上限为 {len(item.unprocessed)} 项）")
            elif item.errors:
                for error in item.errors:
                    self._log(f"  └ 未能处理：{error}")
        summary = f"清理完成：删除 {files} 个文件，释放 {format_bytes(size)}"
        if unprocessed:
            summary += f"，{unprocessed} 个项目未能处理（原因见日志）"
        self._set_busy(False, summary)
        self._log(summary)
        self.config["schedule"]["last_run"] = datetime.now().isoformat(timespec="seconds")
        save_config(self.config)
        self._update_next_run()

    def _start_boostnet_check(self) -> None:
        if self._boostnet_check is not None or self.config["settings"].get("boostnet_cleanup_enabled") is not True:
            return
        cancel = threading.Event()
        self._boostnet_check = cancel

        def worker() -> None:
            result = clean_stalled_duplicates(cancel)
            if not self.exiting:
                try:
                    self.root.after(0, self._boostnet_check_done, result)
                except (RuntimeError, tk.TclError):
                    pass

        threading.Thread(target=worker, name="AutoCleanBoostNet", daemon=True).start()

    def _boostnet_check_done(self, result: BoostNetCleanupResult) -> None:
        self._boostnet_check = None
        for pid in result.stopped:
            self._log(f"已结束 BoostNet 异常副本 PID {pid}。")
        for error in result.errors:
            self._log(f"BoostNet 异常副本清理：{error}")

    def _scheduler_tick(self) -> None:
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
        self.root.after(30_000, self._scheduler_tick)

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
            pystray.MenuItem("打开 AutoClean", lambda *_: self.root.after(0, self.show_window), default=True),
            pystray.MenuItem("立即清理", lambda *_: self.root.after(0, self.clean_now)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda *_: self.root.after(0, self.exit_app)),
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
        self.exiting = True
        self.motion.close()
        if self._boostnet_check is not None:
            self._boostnet_check.set()
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()
