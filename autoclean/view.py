"""Native Tk visual primitives; colors and widget behavior stay unchanged."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

BLUE, BLUE_DARK = "#2563eb", "#1d4ed8"
DARK = {"bg": "#111827", "card": "#1f2937", "text": "#f3f4f6", "muted": "#9ca3af", "border": "#374151", "field": "#111827", "button": "#263b65", "small": "#374151"}


class Tooltips:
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


class ViewStyle:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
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
