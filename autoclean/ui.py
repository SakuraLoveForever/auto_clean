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

from .cleaners import CLEANERS, RAMMAP_FLAGS, CleanResult, detect_running_app_root, find_rammap, format_bytes, is_admin, run_selected, scan_cleaner, validate_app_cache_root
from .config import load_config, save_config
from .logfile import append_log, ensure_log_file, log_path
from .scheduler import is_due, next_run, parse_time
from .startup import is_startup_enabled, launch_cleanmgr_settings, set_startup

BLUE, BLUE_DARK = "#2563eb", "#1d4ed8"
LIGHT = {"bg": "#f4f7fb", "card": "#ffffff", "text": "#172033", "muted": "#667085", "border": "#dfe5ee", "field": "#f8fafc", "button": "#e8eefb", "small": "#eef2f7"}
DARK = {"bg": "#111827", "card": "#1f2937", "text": "#f3f4f6", "muted": "#9ca3af", "border": "#374151", "field": "#111827", "button": "#263b65", "small": "#374151"}


class AutoCleanApp:
    def __init__(self, root: tk.Tk, start_hidden: bool = False) -> None:
        self.root = root
        self.config = load_config()
        self.clean_vars: dict[str, tk.BooleanVar] = {}
        self.busy = False
        self.exiting = False
        self.tray_icon: pystray.Icon | None = None
        self._check_images: dict[str, tuple[ImageTk.PhotoImage, ImageTk.PhotoImage]] = {}
        self.dark_mode = bool(self.config["settings"].get("dark_mode", False))
        self.palette = DARK if self.dark_mode else LIGHT
        root.title("AutoClean - 定时自动清理")
        root.geometry("900x650")
        root.minsize(820, 600)
        root.configure(bg=self.palette["bg"])
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._styles()
        self._build_ui()
        self._create_tray()
        self._sync_startup()
        self._update_next_run()
        self._log("AutoClean 已启动，配置已载入。")
        root.after(1500, self._scheduler_tick)
        if start_hidden or bool(self.config["settings"].get("start_minimized", False)):
            root.after(50, root.withdraw)

    def _styles(self) -> None:
        p = self.palette
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure("TFrame", background=p["bg"])
        s.configure("Card.TFrame", background=p["card"])
        s.configure("TLabel", background=p["bg"], foreground=p["text"], font=("Microsoft YaHei UI", 9))
        s.configure("Card.TLabel", background=p["card"], foreground=p["text"], font=("Microsoft YaHei UI", 9))
        s.configure("Muted.Card.TLabel", background=p["card"], foreground=p["muted"], font=("Microsoft YaHei UI", 8))
        s.configure("Title.TLabel", background=p["bg"], foreground=p["text"], font=("Microsoft YaHei UI", 19, "bold"))
        s.configure("Subtitle.TLabel", background=p["bg"], foreground=p["muted"], font=("Microsoft YaHei UI", 9))
        s.configure("Section.Card.TLabel", background=p["card"], foreground=p["text"], font=("Microsoft YaHei UI", 11, "bold"))
        for name in ("TCheckbutton", "TRadiobutton"):
            s.configure(name, background=p["card"], foreground=p["text"], font=("Microsoft YaHei UI", 9))
            s.map(name, background=[("active", p["card"])], foreground=[("active", p["text"])])
        self._install_checkbox_indicator(s)
        s.configure("TEntry", fieldbackground=p["field"], foreground=p["text"], insertcolor=p["text"], bordercolor=p["border"])
        s.configure("TSpinbox", fieldbackground=p["field"], foreground=p["text"], arrowcolor=p["text"], bordercolor=p["border"])
        s.configure("TSeparator", background=p["border"])
        s.configure("TNotebook", background=p["card"], borderwidth=0)
        s.configure("TNotebook.Tab", background=p["small"], foreground=p["text"], padding=(12, 6), font=("Microsoft YaHei UI", 9))
        s.map("TNotebook.Tab", background=[("selected", BLUE)], foreground=[("selected", "white")])
        s.configure("Primary.TButton", background=BLUE, foreground="white", padding=(14, 8), font=("Microsoft YaHei UI", 9, "bold"), borderwidth=0)
        s.map("Primary.TButton", background=[("active", BLUE_DARK), ("disabled", "#9db7ef")])
        s.configure("Secondary.TButton", background=p["button"], foreground="#93b4ff" if self.dark_mode else BLUE_DARK, padding=(13, 8), font=("Microsoft YaHei UI", 9), borderwidth=0)
        s.configure("Small.TButton", background=p["small"], foreground=p["text"], padding=(9, 5), font=("Microsoft YaHei UI", 8), borderwidth=0)
        s.configure("TProgressbar", troughcolor=p["border"], background=BLUE, thickness=7)

    def _install_checkbox_indicator(self, style: ttk.Style) -> None:
        """Use a filled blue box with a white tick instead of the theme's X mark."""
        mode = "dark" if self.dark_mode else "light"
        element = f"AutoClean.{mode}.indicator"
        if mode not in self._check_images:
            unchecked = Image.new("RGBA", (18, 18), (0, 0, 0, 0))
            draw = ImageDraw.Draw(unchecked)
            draw.rounded_rectangle((1, 1, 16, 16), radius=4, fill=self.palette["card"], outline=self.palette["border"], width=2)
            checked = Image.new("RGBA", (18, 18), (0, 0, 0, 0))
            draw = ImageDraw.Draw(checked)
            draw.rounded_rectangle((1, 1, 16, 16), radius=4, fill=BLUE, outline=BLUE, width=1)
            draw.line(((4, 9), (8, 13), (14, 5)), fill="white", width=3, joint="curve")
            self._check_images[mode] = (ImageTk.PhotoImage(unchecked), ImageTk.PhotoImage(checked))
        unchecked_image, checked_image = self._check_images[mode]
        if element not in style.element_names():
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
        outer = ttk.Frame(self.root, padding=(20, 15, 20, 16))
        outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 11))
        titles = ttk.Frame(header)
        titles.pack(side="left")
        ttk.Label(titles, text="AutoClean", style="Title.TLabel").pack(anchor="w")
        ttk.Label(titles, text="定时清理 Windows 临时文件，清理项目由你决定", style="Subtitle.TLabel").pack(anchor="w")
        self.next_label = ttk.Label(header, text="下次清理：未启用", style="Subtitle.TLabel")
        self.next_label.pack(side="right", anchor="s", pady=4)

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3, uniform="body")
        body.columnconfigure(1, weight=2, uniform="body")
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body, style="Card.TFrame", padding=(16, 13))
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        right = ttk.Frame(body, style="Card.TFrame", padding=(16, 13))
        right.grid(row=0, column=1, sticky="nsew", padx=(7, 0))

        ttk.Label(left, text="选择清理项目", style="Section.Card.TLabel").pack(anchor="w")
        ttk.Label(left, text="勾选项同时用于手动清理和定时清理", style="Muted.Card.TLabel").pack(anchor="w", pady=(2, 8))
        self.clean_notebook = ttk.Notebook(left)
        self.clean_notebook.pack(fill="both", expand=True, pady=(0, 7))
        disk_tab = ttk.Frame(self.clean_notebook, style="Card.TFrame", padding=(8, 8))
        app_cache_tab = ttk.Frame(self.clean_notebook, style="Card.TFrame", padding=(8, 8))
        rammap_tab = ttk.Frame(self.clean_notebook, style="Card.TFrame", padding=(8, 8))
        self.clean_notebook.add(disk_tab, text="磁盘清理")
        self.clean_notebook.add(app_cache_tab, text="应用缓存")
        self.clean_notebook.add(rammap_tab, text="RAMMap 内存清理")

        for item in (entry for entry in CLEANERS if entry.kind not in {"rammap", "app_cache"}):
            row = ttk.Frame(disk_tab, style="Card.TFrame")
            row.pack(fill="x", pady=2)
            var = tk.BooleanVar(value=bool(self.config["cleaners"].get(item.key, False)))
            self.clean_vars[item.key] = var
            ttk.Checkbutton(row, text=item.name, variable=var, command=self._save_cleaners).pack(anchor="w")
            desc = item.description + (f" · {item.warning}" if item.warning else "")
            ttk.Label(row, text=desc, style="Muted.Card.TLabel", wraplength=430, justify="left").pack(anchor="w", padx=(22, 0))
        preset = ttk.Frame(disk_tab, style="Card.TFrame")
        preset.pack(fill="x", pady=(7, 0))
        ttk.Button(preset, text="配置 C 盘清理项目", style="Small.TButton", command=self._configure_cleanmgr).pack(side="left")
        ttk.Label(preset, text="首次使用前请先选择项目", style="Muted.Card.TLabel").pack(side="left", padx=10)

        ttk.Label(app_cache_tab, text="只清理可重建的缓存和临时文件", style="Card.TLabel").pack(anchor="w", pady=(0, 2))
        ttk.Label(app_cache_tab, text="不会清理聊天数据库、接收文件、图片或视频原件。运行中的程序可能锁定部分缓存，建议清理前退出。", style="Muted.Card.TLabel", wraplength=430, justify="left").pack(anchor="w", pady=(0, 10))
        self.app_root_vars: dict[str, tk.StringVar] = {}
        for item in (entry for entry in CLEANERS if entry.kind == "app_cache"):
            row = ttk.Frame(app_cache_tab, style="Card.TFrame")
            row.pack(fill="x", pady=4)
            var = tk.BooleanVar(value=bool(self.config["cleaners"].get(item.key, False)))
            self.clean_vars[item.key] = var
            ttk.Checkbutton(row, text=item.name, variable=var, command=self._save_cleaners).pack(anchor="w")
            desc = item.description + (f" · {item.warning}" if item.warning else "")
            ttk.Label(row, text=desc, style="Muted.Card.TLabel", wraplength=430, justify="left").pack(anchor="w", padx=(22, 0))
            config_key = "wechat_root" if item.key == "wechat_cache" else "qq_root"
            root_var = tk.StringVar(value=str(self.config["app_cache"].get(config_key, "")))
            self.app_root_vars[item.key] = root_var
            path_row = ttk.Frame(row, style="Card.TFrame")
            path_row.pack(fill="x", padx=(22, 0), pady=(3, 0))
            ttk.Label(path_row, text="目录", style="Muted.Card.TLabel").pack(side="left")
            ttk.Entry(path_row, textvariable=root_var, state="readonly").pack(side="left", fill="x", expand=True, padx=(5, 5))
            ttk.Button(path_row, text="选择…", style="Small.TButton", command=lambda key=item.key: self._browse_app_cache_root(key)).pack(side="left")
            ttk.Button(path_row, text="进程检测", style="Small.TButton", command=lambda key=item.key: self._detect_app_cache_process(key)).pack(side="left", padx=(4, 0))
            ttk.Button(path_row, text="自动", style="Small.TButton", command=lambda key=item.key: self._use_auto_app_cache_root(key)).pack(side="left", padx=(4, 0))

        configured_path = str(self.config.get("rammap", {}).get("path", ""))
        detected_path = find_rammap(configured_path)
        self.rammap_path_var = tk.StringVar(value=str(detected_path or configured_path))
        if detected_path and not configured_path:
            self.config["rammap"]["path"] = str(detected_path)
            save_config(self.config)
        ttk.Label(rammap_tab, text="RAMMap 程序", style="Card.TLabel").pack(anchor="w")
        path_row = ttk.Frame(rammap_tab, style="Card.TFrame")
        path_row.pack(fill="x", pady=(3, 3))
        ttk.Entry(path_row, textvariable=self.rammap_path_var, state="readonly").pack(side="left", fill="x", expand=True)
        ttk.Button(path_row, text="选择…", style="Small.TButton", command=self._browse_rammap).pack(side="left", padx=(6, 0))
        ttk.Button(path_row, text="检测", style="Small.TButton", command=self._detect_rammap).pack(side="left", padx=(5, 0))
        admin_text = "管理员权限：已具备" if is_admin() else "需要以管理员身份运行 AutoClean 才能自动执行"
        self.rammap_status_label = ttk.Label(rammap_tab, text=admin_text, style="Muted.Card.TLabel")
        self.rammap_status_label.pack(anchor="w", pady=(0, 5))
        for item in (entry for entry in CLEANERS if entry.kind == "rammap"):
            row = ttk.Frame(rammap_tab, style="Card.TFrame")
            row.pack(fill="x", pady=2)
            var = tk.BooleanVar(value=bool(self.config["cleaners"].get(item.key, False)))
            self.clean_vars[item.key] = var
            ttk.Checkbutton(row, text=item.name, variable=var, command=self._save_cleaners).pack(anchor="w")
            desc = item.description + (f" · {item.warning}" if item.warning else "")
            ttk.Label(row, text=desc, style="Muted.Card.TLabel", wraplength=430, justify="left").pack(anchor="w", padx=(22, 0))
        actions = ttk.Frame(left, style="Card.TFrame")
        actions.pack(fill="x", pady=(4, 8))
        self.scan_button = ttk.Button(actions, text="扫描所选项目", style="Secondary.TButton", command=self.scan_selected)
        self.scan_button.pack(side="left")
        self.clean_button = ttk.Button(actions, text="立即清理", style="Primary.TButton", command=self.clean_now)
        self.clean_button.pack(side="left", padx=10)
        self.progress = ttk.Progressbar(left, mode="indeterminate")
        self.progress.pack(fill="x", pady=(4, 7))
        self.status_label = ttk.Label(left, text="就绪", style="Muted.Card.TLabel")
        self.status_label.pack(anchor="w")

        ttk.Label(right, text="定时设置", style="Section.Card.TLabel").pack(anchor="w")
        schedule = self.config["schedule"]
        self.schedule_enabled = tk.BooleanVar(value=bool(schedule.get("enabled")))
        ttk.Checkbutton(right, text="启用定时自动清理", variable=self.schedule_enabled, command=self._schedule_preview).pack(anchor="w", pady=(10, 8))
        self.schedule_mode = tk.StringVar(value=str(schedule.get("mode", "daily")))
        interval = ttk.Frame(right, style="Card.TFrame")
        interval.pack(fill="x", pady=3)
        ttk.Radiobutton(interval, text="每隔", variable=self.schedule_mode, value="interval", command=self._schedule_preview).pack(side="left")
        self.interval_hours = tk.StringVar(value=str(schedule.get("interval_hours", 24)))
        ttk.Spinbox(interval, from_=1, to=168, width=5, textvariable=self.interval_hours).pack(side="left", padx=6)
        ttk.Label(interval, text="小时", style="Card.TLabel").pack(side="left")
        daily = ttk.Frame(right, style="Card.TFrame")
        daily.pack(fill="x", pady=3)
        ttk.Radiobutton(daily, text="每天", variable=self.schedule_mode, value="daily", command=self._schedule_preview).pack(side="left")
        self.daily_time = tk.StringVar(value=str(schedule.get("daily_time", "03:00")))
        ttk.Entry(daily, width=8, textvariable=self.daily_time).pack(side="left", padx=6)
        ttk.Label(daily, text="执行（24 小时制）", style="Card.TLabel").pack(side="left")
        ttk.Button(right, text="保存定时设置", style="Secondary.TButton", command=self.save_schedule).pack(anchor="w", pady=(10, 20))

        ttk.Separator(right).pack(fill="x", pady=(0, 16))
        ttk.Label(right, text="程序设置", style="Section.Card.TLabel").pack(anchor="w")
        self.startup_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(right, text="开机时自动启动", variable=self.startup_var, command=self._toggle_startup).pack(anchor="w", pady=(10, 4))
        self.start_minimized_var = tk.BooleanVar(value=bool(self.config["settings"].get("start_minimized", False)))
        ttk.Checkbutton(right, text="启动后自动最小化到系统托盘", variable=self.start_minimized_var, command=self._save_settings).pack(anchor="w", pady=4)
        self.hide_var = tk.BooleanVar(value=bool(self.config["settings"].get("hide_on_close", True)))
        ttk.Checkbutton(right, text="关闭窗口后隐藏到系统托盘", variable=self.hide_var, command=self._save_settings).pack(anchor="w", pady=4)
        self.hide_cleanup_windows_var = tk.BooleanVar(value=bool(self.config["settings"].get("hide_cleanup_windows", True)))
        ttk.Checkbutton(right, text="清理时后台隐藏所有弹窗", variable=self.hide_cleanup_windows_var, command=self._save_settings).pack(anchor="w", pady=4)
        self.theme_var = tk.BooleanVar(value=self.dark_mode)
        ttk.Checkbutton(right, text="深色模式", variable=self.theme_var, command=self._toggle_theme).pack(anchor="w", pady=4)

        ttk.Separator(right).pack(fill="x", pady=(16, 12))
        log_header = ttk.Frame(right, style="Card.TFrame")
        log_header.pack(fill="x", pady=(0, 7))
        ttk.Label(log_header, text="运行记录", style="Section.Card.TLabel").pack(side="left")
        ttk.Button(log_header, text="日志位置", style="Small.TButton", command=self._open_log_location).pack(side="right")
        ttk.Button(log_header, text="打开日志", style="Small.TButton", command=self._open_log_file).pack(side="right", padx=(0, 5))
        self.log_frame = tk.Frame(right, bg=self.palette["border"], highlightthickness=1, highlightbackground=self.palette["border"])
        self.log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(self.log_frame, height=6, bg=self.palette["field"], fg=self.palette["text"], insertbackground=self.palette["text"], relief="flat", borderwidth=0, padx=8, pady=6, font=("Microsoft YaHei UI", 8), state="disabled", wrap="word")
        scroll = ttk.Scrollbar(self.log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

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

    def _set_rammap_path(self, path: str) -> None:
        resolved = find_rammap(path)
        if resolved is None:
            messagebox.showerror("RAMMap 路径无效", "请选择 RAMMap64.exe 或 RAMMap.exe。")
            return
        self.rammap_path_var.set(str(resolved))
        self.config["rammap"]["path"] = str(resolved)
        save_config(self.config)
        admin_text = "管理员权限：已具备" if is_admin() else "已找到 RAMMap；自动执行仍需要管理员权限"
        self.rammap_status_label.configure(text=admin_text)
        self._log(f"已设置 RAMMap：{resolved}")

    def _browse_rammap(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择 RAMMap 程序",
            filetypes=[("RAMMap", "RAMMap*.exe"), ("可执行文件", "*.exe")],
        )
        if selected:
            self._set_rammap_path(selected)

    def _detect_rammap(self) -> None:
        found = find_rammap(self.rammap_path_var.get())
        if found:
            self._set_rammap_path(str(found))
        else:
            messagebox.showinfo("未检测到 RAMMap", "请下载 RAMMap 后点击“选择…”，或把 RAMMap64.exe 放在 AutoClean.exe 同目录。")

    def _save_settings(self) -> None:
        self.config["settings"]["start_minimized"] = self.start_minimized_var.get()
        self.config["settings"]["hide_on_close"] = self.hide_var.get()
        self.config["settings"]["hide_cleanup_windows"] = self.hide_cleanup_windows_var.get()
        save_config(self.config)

    def _toggle_theme(self) -> None:
        self.dark_mode = self.theme_var.get()
        self.palette = DARK if self.dark_mode else LIGHT
        self.config["settings"]["dark_mode"] = self.dark_mode
        save_config(self.config)
        self.root.configure(bg=self.palette["bg"])
        self._styles()
        self.log_frame.configure(bg=self.palette["border"], highlightbackground=self.palette["border"])
        self.log_text.configure(bg=self.palette["field"], fg=self.palette["text"], insertbackground=self.palette["text"])
        self._log("已切换为深色模式。" if self.dark_mode else "已切换为浅色模式。")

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
        self.progress.start(12) if busy else self.progress.stop()
        self.status_label.configure(text=status)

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
        rammap_path = self.rammap_path_var.get()
        app_cache_roots = self._app_cache_roots()
        hide_windows = self.hide_cleanup_windows_var.get()
        def progress(text: str) -> None:
            self.root.after(0, lambda: self.status_label.configure(text=text))
        def worker() -> None:
            results = run_selected(keys, progress, rammap_path, app_cache_roots, hide_windows=hide_windows)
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
    def _scheduler_tick(self) -> None:
        if self.exiting:
            return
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
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        self.root.destroy()
