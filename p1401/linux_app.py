"""1401 for Linux: the native Linux front end for the bundled 1401 / OpenCore Simplify engine.

The Windows build hides this engine behind 1401.exe (a .NET Framework WinForms window) and uses PowerShell/WMI
for disk writes.  Neither runs on Linux.  This module rebuilds the same assistant flow natively with Tk:
Introduction -> Check this PC -> Build the Mac setup -> BIOS steps -> Create the macOS stick -> Done.
The Python engine (p1401.engine, p1401.scan, p1401.apple, p1401.usbwriter payload checks, p1401.guide) does the
real work; only the GUI and Linux disk plumbing are new.
"""
import contextlib
import io
import json
import os
import queue
import shutil
import sys
import threading
import time
import traceback
import webbrowser

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import apple_reach, efi_export, engine, fullinstaller, guide, legacy, linux_extras, linux_usb, linux_writer, loc, opencore_theme, validate
from .linux_usb import GiB, UsbError

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_JPG = os.path.join(HERE, "moth-mark.jpg")
VERSION = "3.4.2"


def tr(text):
    return loc.t(text)


def trf(text, *args):
    return loc.t(text).format(*args)


def data_home():
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    path = os.path.join(base, "1401")
    os.makedirs(path, exist_ok=True)
    return path


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "1401", "settings.json")


def load_settings():
    try:
        with open(config_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**updates):
    data = load_settings()
    data.update(updates)
    path = config_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def detect_language():
    """Saved choice first, then A1401_LANG, then the desktop locale; English otherwise."""
    saved = str(load_settings().get("language") or "").lower()
    if saved.startswith("ru"):
        return "ru"
    if saved.startswith("en"):
        return "en"
    for probe in (os.environ.get("A1401_LANG", ""), os.environ.get("LANGUAGE", ""),
                  os.environ.get("LC_ALL", ""), os.environ.get("LC_MESSAGES", ""), os.environ.get("LANG", "")):
        if probe.lower().startswith("ru"):
            return "ru"
        if probe.lower().startswith("en"):
            return "en"
    return "en"


def _timestamp():
    return time.strftime("%Y%m%d-%H%M%S")


def _unique_dir(parent, prefix):
    os.makedirs(parent, exist_ok=True)
    stem = f"{prefix}-{_timestamp()}"
    path = os.path.join(parent, stem)
    n = 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(parent, f"{stem}-{n}")
    return path


class Linux1401App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.language = detect_language()
        loc.set_language(self.language)
        os.environ["A1401_LANG"] = self.language
        self.title(trf("1401 {} — macOS on the PC you already own", VERSION))
        self.geometry("1000x760")
        self.minsize(840, 640)
        self.data = data_home()
        self.scans_dir = os.path.join(self.data, "scans")
        self.builds_dir = os.path.join(self.data, "builds")
        self.recovery_cache = os.path.join(self.data, "recovery-cache")
        os.makedirs(self.scans_dir, exist_ok=True)
        os.makedirs(self.builds_dir, exist_ok=True)

        self.q = queue.Queue()
        self._busy = False
        self._on_done = None
        self._on_error = None
        self._active_log = None
        self._task_buttons = []
        self._selected_disk_iid = None

        # Session state
        self.scan_dir = None
        self.report_path = None
        self.raw_report = None
        self.build_dir = None
        self.build_result = None
        self.guide_steps = None
        self.guide_html_path = None
        self.guide_key = None
        self.write_result = None
        self.disks_by_iid = {}
        self._speed = linux_extras.SpeedMeter()
        self._last_progress_label = ""
        self._update_info = None

        self._style()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_after = self.after(80, self._poll_queue)
        self.show("intro")
        self._start_update_check()

    def destroy(self):
        try:
            self.after_cancel(self._poll_after)
        except Exception:  # noqa: BLE001
            pass
        super().destroy()

    # ------------------------------------------------------------------ look & feel
    def _style(self):
        style = ttk.Style(self)
        for theme in ("clam", "alt", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        bg = "#0f1419"
        surface = "#161d24"
        surface_alt = "#1d2630"
        border = "#283440"
        text = "#e6edf3"
        muted = "#8b98a5"
        accent = "#14b8a6"
        accent_dark = "#0d9488"
        accent_hover = "#2dd4bf"
        accent_press = "#0f766e"
        danger = "#dc2626"
        danger_hover = "#ef4444"
        danger_press = "#b91c1c"
        self._colors = dict(bg=bg, surface=surface, surface_alt=surface_alt, border=border,
                            text=text, muted=muted, accent=accent, log_bg="#0b1015")

        self.configure(background=bg)
        self.option_add("*TCombobox*Listbox.background", surface)
        self.option_add("*TCombobox*Listbox.foreground", text)
        self.option_add("*TCombobox*Listbox.selectBackground", accent_dark)
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.option_add("*TCombobox*Listbox.borderWidth", 0)

        style.configure(".", background=bg, foreground=text, font=("DejaVu Sans", 10))
        style.configure("TFrame", background=bg)
        style.configure("Card.TFrame", background=surface, relief="flat")
        style.configure("CardBorder.TFrame", background=border, relief="flat")
        style.configure("Stepper.TFrame", background=surface, relief="flat")
        style.configure("Footer.TFrame", background=surface, relief="flat")
        style.configure("Header.TFrame", background=bg)

        style.configure("TLabel", background=bg, foreground=text)
        style.configure("Card.TLabel", background=surface, foreground=text)
        style.configure("CardBold.TLabel", background=surface, foreground=text, font=("DejaVu Sans", 10, "bold"))
        style.configure("CardSub.TLabel", background=surface, foreground=muted, font=("DejaVu Sans", 10))
        style.configure("Title.TLabel", font=("DejaVu Sans", 20, "bold"), background=bg, foreground="#f8fafc")
        style.configure("HeroTitle.TLabel", font=("DejaVu Sans", 22, "bold"), background=surface, foreground="#f8fafc")
        style.configure("Sub.TLabel", font=("DejaVu Sans", 10), background=bg, foreground=muted)
        style.configure("Step.TLabel", font=("DejaVu Sans", 9, "bold"), background=bg, foreground=accent)
        style.configure("Status.TLabel", background=surface, foreground="#cbd5e1", font=("DejaVu Sans", 9))
        style.configure("Summary.TLabel", background=surface, foreground=accent, font=("DejaVu Sans", 10, "bold"))

        style.configure("StepActive.TLabel", background=surface, foreground=accent, font=("DejaVu Sans", 9, "bold"))
        style.configure("StepDone.TLabel", background=surface, foreground="#5eead4", font=("DejaVu Sans", 9))
        style.configure("StepTodo.TLabel", background=surface, foreground="#64748b", font=("DejaVu Sans", 9))
        style.configure("StepSep.TLabel", background=surface, foreground="#334155", font=("DejaVu Sans", 9))

        style.configure("TSeparator", background=border)

        style.configure("TButton", background=surface_alt, foreground=text, bordercolor=border,
                        lightcolor=surface_alt, darkcolor=surface_alt, relief="flat",
                        padding=(14, 7), font=("DejaVu Sans", 10))
        style.map("TButton",
                  background=[("disabled", "#171f26"), ("pressed", "#27333f"), ("active", "#26323e")],
                  foreground=[("disabled", "#4b5966"), ("active", "#f8fafc")],
                  bordercolor=[("active", "#3b4c5e"), ("disabled", "#1f2933")])

        style.configure("Accent.TButton", background=accent_dark, foreground="#ffffff", bordercolor=accent_dark,
                        lightcolor=accent_dark, darkcolor=accent_dark, relief="flat",
                        padding=(16, 8), font=("DejaVu Sans", 10, "bold"))
        style.map("Accent.TButton",
                  background=[("disabled", "#1c2b2c"), ("pressed", accent_press), ("active", accent_hover)],
                  foreground=[("disabled", "#4f6f6e"), ("active", "#0b1414")],
                  bordercolor=[("disabled", "#1c2b2c"), ("active", accent_hover)])

        style.configure("Danger.TButton", background=danger, foreground="#ffffff", bordercolor=danger,
                        lightcolor=danger, darkcolor=danger, relief="flat",
                        padding=(16, 8), font=("DejaVu Sans", 10, "bold"))
        style.map("Danger.TButton",
                  background=[("disabled", "#2b1c1c"), ("pressed", danger_press), ("active", danger_hover)],
                  foreground=[("disabled", "#6e4f4f"), ("active", "#ffffff")],
                  bordercolor=[("disabled", "#2b1c1c"), ("active", danger_hover)])

        style.configure("TCheckbutton", background=bg, foreground=text,
                        indicatorbackground=surface, indicatorcolor=accent, focuscolor=bg)
        style.map("TCheckbutton",
                  background=[("active", bg)],
                  foreground=[("disabled", muted)],
                  indicatorbackground=[("selected", accent_dark), ("active", surface_alt)],
                  indicatorcolor=[("selected", accent), ("active", surface_alt)])

        style.configure("Card.TCheckbutton", background=surface, foreground=text,
                        indicatorbackground=bg, indicatorcolor=accent, focuscolor=surface)
        style.map("Card.TCheckbutton",
                  background=[("active", surface)],
                  foreground=[("disabled", muted)],
                  indicatorbackground=[("selected", accent_dark), ("active", surface_alt)],
                  indicatorcolor=[("selected", accent), ("active", surface_alt)])

        style.configure("TCombobox", fieldbackground=bg, background=surface_alt, foreground=text,
                        bordercolor=border, arrowcolor=accent, lightcolor=surface_alt, darkcolor=surface_alt,
                        padding=(8, 5))
        style.map("TCombobox",
                  fieldbackground=[("readonly", bg), ("disabled", "#12181f")],
                  foreground=[("readonly", text), ("disabled", "#556370")],
                  background=[("active", surface_alt), ("readonly", surface_alt)],
                  bordercolor=[("focus", accent), ("active", "#3b4c5e")])

        style.configure("Treeview", background=surface, fieldbackground=surface, foreground=text,
                        borderwidth=0, relief="flat", rowheight=32, font=("DejaVu Sans", 10))
        style.map("Treeview",
                  background=[("selected", accent_dark)],
                  foreground=[("selected", "#ffffff")])
        style.configure("Treeview.Heading", background=surface_alt, foreground="#cbd5e1",
                        relief="flat", borderwidth=0, padding=(8, 7), font=("DejaVu Sans", 9, "bold"))
        style.map("Treeview.Heading", background=[("active", "#26323e")])

        style.configure("Vertical.TScrollbar", background=surface_alt, troughcolor="#0b1015",
                        bordercolor="#0b1015", arrowcolor=muted, relief="flat", width=11)
        style.map("Vertical.TScrollbar", background=[("active", "#3b4c5e")])

        style.configure("Horizontal.TProgressbar", background=accent, troughcolor="#1f2933",
                        bordercolor="#1f2933", lightcolor=accent, darkcolor=accent, thickness=8)

        self._icon_image = None
        try:
            from PIL import Image, ImageTk  # noqa: PLC0415
            self._icon_image = ImageTk.PhotoImage(Image.open(ICON_JPG).resize((76, 76)))
            self.iconphoto(True, self._icon_image)
        except Exception:
            self._icon_image = None

    def _card(self, parent, padding=(16, 12), pady=(0, 10), fill="x", expand=False):
        outer = ttk.Frame(parent, style="CardBorder.TFrame", padding=1)
        outer.pack(fill=fill, expand=expand, pady=pady)
        inner = ttk.Frame(outer, style="Card.TFrame", padding=padding)
        inner.pack(fill="both", expand=True)
        return inner

    def _build_ui(self):
        self.stepper_outer = ttk.Frame(self, style="CardBorder.TFrame", padding=(0, 0, 0, 1))
        self.stepper_outer.pack(fill="x")
        stepper = ttk.Frame(self.stepper_outer, style="Stepper.TFrame", padding=(24, 10))
        stepper.pack(fill="x")
        self._step_labels = {}
        steps = (("check", tr("1. Check")), ("build", tr("2. Build")), ("guide", tr("3. BIOS")),
                 ("stick", tr("4. USB stick")), ("done", tr("5. Done")))
        for idx, (key, label) in enumerate(steps):
            if idx > 0:
                ttk.Label(stepper, text="›", style="StepSep.TLabel").pack(side="left", padx=10)
            lbl = ttk.Label(stepper, text=label, style="StepTodo.TLabel")
            lbl.pack(side="left")
            self._step_labels[key] = (lbl, label)
        self.update_btn = ttk.Button(stepper, text="", command=self._open_update_url)
        if self._update_info:
            self._show_update_banner(self._update_info)

        self.container = ttk.Frame(self, padding=(24, 16, 24, 12))
        self.container.pack(fill="both", expand=True)

        self.footer_outer = ttk.Frame(self, style="CardBorder.TFrame", padding=(0, 1, 0, 0))
        self.footer_outer.pack(fill="x")
        self.footer = ttk.Frame(self.footer_outer, style="Footer.TFrame", padding=(24, 10))
        self.footer.pack(fill="x")
        self.status_var = tk.StringVar(value=tr("Ready."))
        ttk.Label(self.footer, textvariable=self.status_var, style="Status.TLabel", wraplength=540,
                  justify="left").pack(side="left", fill="x", expand=True)
        self.footer_right = ttk.Frame(self.footer, style="Footer.TFrame")
        self.footer_right.pack(side="right")
        self.progress = ttk.Progressbar(self.footer_right, mode="indeterminate", length=190)
        self.progress.pack(side="left", padx=(0, 12))
        self.progress.pack_forget()
        ttk.Label(self.footer_right, text=tr("Language:"), style="Status.TLabel").pack(side="left", padx=(0, 6))
        self.lang_display = {"en": "English", "ru": "Русский"}
        self.lang_code_by_display = {v: k for k, v in self.lang_display.items()}
        self.lang_var = tk.StringVar(value=self.lang_display.get(self.language, "English"))
        self.lang_combo = ttk.Combobox(self.footer_right, textvariable=self.lang_var, state="readonly",
                                       width=10, values=list(self.lang_display.values()))
        self.lang_combo.pack(side="left")
        self.lang_combo.bind("<<ComboboxSelected>>", self._on_language_selected)

        self.pages = {}
        for name, builder in (("intro", self._page_intro), ("check", self._page_check),
                              ("build", self._page_build), ("guide", self._page_guide),
                              ("stick", self._page_stick), ("done", self._page_done)):
            frame = ttk.Frame(self.container)
            self.pages[name] = frame
            builder(frame)

    def _on_language_selected(self, _event=None):
        code = self.lang_code_by_display.get(self.lang_var.get(), self.language)
        if code == self.language:
            return
        if self._busy:
            self.lang_var.set(self.lang_display.get(self.language, "English"))
            self.status_var.set(tr("Wait for the current task to finish before changing the language."))
            return
        self._set_language(code)

    def _set_language(self, code):
        self.language = code if code in ("en", "ru") else "en"
        loc.set_language(self.language)
        os.environ["A1401_LANG"] = self.language
        save_settings(language=self.language)
        self._rebuild_ui()

    @staticmethod
    def _widget_text(widget):
        try:
            if widget is not None and widget.winfo_exists():
                return widget.get("1.0", "end-1c")
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _rebuild_ui(self):
        """Rebuild every page in the newly selected language while keeping all session state."""
        page = getattr(self, "current_page", "intro")
        snap = {
            "legacy": self.var_legacy.get(),
            "exp": self.var_exp.get(),
            "arm": self.var_arm.get(),
            "allow_large": self.var_allow_large.get(),
            "local_recovery": self.var_local_recovery.get(),
            "keep_cache": self.var_keep_cache.get(),
            "full_installer": self.var_full_installer.get(),
            "full_pkg_path": self.full_pkg_path.get(),
            "oc_theme": self.oc_theme_var.get(),
            "picker_timeout": self.picker_timeout_var.get(),
            "quiet_boot": self.var_quiet_boot.get(),
            "recovery_path": self.local_recovery_path.get(),
            "mac_code": self._mac_code(),
            "check_log": self._widget_text(getattr(self, "check_log", None)),
            "build_log": self._widget_text(getattr(self, "build_log", None)),
            "stick_log": self._widget_text(getattr(self, "stick_log", None)),
            "selected_device": self._selected_disk_device(),
            "guide_was_rendered": self.guide_key is not None,
        }
        try:
            self.progress.pack_forget()
        except Exception:  # noqa: BLE001
            pass
        self.stepper_outer.destroy()
        self.container.destroy()
        self.footer_outer.destroy()
        self._build_ui()
        self.title(trf("1401 {} — macOS on the PC you already own", VERSION))

        self.var_legacy.set(snap["legacy"])
        self.var_exp.set(snap["exp"])
        self.var_arm.set(snap["arm"])
        self.var_allow_large.set(snap["allow_large"])
        self.var_local_recovery.set(snap["local_recovery"])
        self.var_keep_cache.set(snap["keep_cache"])
        self.var_full_installer.set(snap["full_installer"])
        self.full_pkg_path.set(snap["full_pkg_path"])
        self.oc_theme_var.set(snap["oc_theme"])
        self.picker_timeout_var.set(snap["picker_timeout"])
        self.var_quiet_boot.set(snap["quiet_boot"])
        self.local_recovery_path.set(snap["recovery_path"])
        self._update_mac_choices()
        self._set_mac_code(snap["mac_code"])

        if snap["check_log"]:
            self._set_log_text(self.check_log, snap["check_log"])
        if self.raw_report:
            self._populate_hardware(self.raw_report)
        if self.scan_dir:
            self.check_status.set(tr("This PC was checked. Continue, or check again."))
            self.check_again.configure(state="normal")
            self.check_continue.configure(state="normal")

        if snap["build_log"]:
            self._set_log_text(self.build_log, snap["build_log"])
        if self.build_result:
            self._show_build_result()
        if self.raw_report:
            self.copy_specs_btn.configure(state="normal")
        if snap["stick_log"]:
            self._set_log_text(self.stick_log, snap["stick_log"])

        if snap["guide_was_rendered"] and self.build_result:
            self.guide_key = None
            self._render_guide()
        if self.write_result:
            self._display_name = self._macos_name(self.build_result.macos_version) if self.build_result else "macOS"
            self._fill_done()

        self._refresh_disks(select_device=snap["selected_device"])
        self.show(page)
        self.status_var.set(tr("Ready."))

    # ------------------------------------------------------------------ queue / tasks
    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "status":
                    self.status_var.set(str(payload))
                elif kind == "update":
                    self._show_update_banner(payload)
                elif kind == "apple_reach":
                    self._show_apple_reach(payload)
                elif kind == "progress":
                    pct, text = payload
                    if pct < 0 or pct >= 100:
                        self._show_progress("indeterminate")
                        self.status_var.set(str(text))
                    else:
                        self._show_progress("determinate")
                        self.progress["value"] = pct
                        self.status_var.set(f"{text} — {pct}%")
                elif kind == "done":
                    self._finish_task(True, payload)
                elif kind == "error":
                    self._finish_task(False, payload)
        except queue.Empty:
            pass
        self._poll_after = self.after(80, self._poll_queue)

    def _show_progress(self, mode="indeterminate"):
        if not self.progress.winfo_ismapped():
            self.progress.pack(side="left", padx=(0, 12), before=self.footer_right.winfo_children()[1])
        if mode == "determinate":
            self.progress.stop()
            self.progress.configure(mode="determinate", maximum=100, value=0)
        else:
            self.progress.configure(mode="indeterminate")
            self.progress.start(14)

    def _hide_progress(self):
        self.progress.stop()
        self.progress.pack_forget()

    def _append_log(self, text):
        widget = self._active_log
        if widget is None:
            return
        try:
            widget.configure(state="normal")
            widget.insert("end", str(text))
            if not str(text).endswith("\n"):
                widget.insert("end", "\n")
            # keep the log bounded but preserve the tail
            line_count = int(widget.index("end-1c").split(".")[0])
            if line_count > 4000:
                widget.delete("1.0", "1000.0")
            widget.see("end")
            widget.configure(state="disabled")
        except tk.TclError:
            pass

    def _start_task(self, label, fn, on_done=None, on_error=None, buttons=(), log=None):
        if self._busy:
            return
        self._busy = True
        self._on_done = on_done
        self._on_error = on_error
        self._task_buttons = list(buttons)
        for b in self._task_buttons:
            try:
                b.configure(state="disabled")
            except tk.TclError:
                pass
        try:
            self.lang_combo.configure(state="disabled")
        except tk.TclError:
            pass
        self.status_var.set(label)
        self._show_progress("indeterminate")
        if log is not None:
            self._active_log = log

        def worker():
            class QueueWriter(io.TextIOBase):
                def write(self_w, s):
                    if s:
                        self.q.put(("log", s))
                    return len(s)

                def flush(self_w):
                    pass

            try:
                with contextlib.redirect_stdout(QueueWriter()), contextlib.redirect_stderr(QueueWriter()):
                    result = fn()
            except BaseException as e:  # noqa: BLE001 - shown in the window and the log
                self.q.put(("error", (e, traceback.format_exc())))
            else:
                self.q.put(("done", result))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_task(self, ok, payload):
        self._busy = False
        self._hide_progress()
        try:
            self.lang_combo.configure(state="readonly")
        except tk.TclError:
            pass
        for b in self._task_buttons:
            try:
                b.configure(state="normal")
            except tk.TclError:
                pass
        self._task_buttons = []
        if ok:
            callback, self._on_done, self._on_error = self._on_done, None, None
            if callback:
                callback(payload)
        else:
            error, tb = payload
            self._append_log(tb)
            self.status_var.set(trf("Stopped: {}", error))
            self._on_done = None
            err_cb, self._on_error = self._on_error, None
            if err_cb:
                try:
                    err_cb(error)
                except Exception:
                    pass
            if isinstance(error, UsbError):
                messagebox.showerror("1401", str(error), parent=self)
            else:
                messagebox.showerror("1401", f"{type(error).__name__}: {error}", parent=self)

    # ------------------------------------------------------------------ page helpers
    def _header(self, parent, step, title, subtitle):
        ttk.Label(parent, text=step.upper(), style="Step.TLabel").pack(anchor="w")
        ttk.Label(parent, text=title, style="Title.TLabel").pack(anchor="w", pady=(2, 4))
        ttk.Label(parent, text=subtitle, style="Sub.TLabel", wraplength=920, justify="left").pack(anchor="w", pady=(0, 10))

    def _log_box(self, parent, height=12):
        border_wrap = ttk.Frame(parent, style="CardBorder.TFrame", padding=1)
        border_wrap.pack(fill="both", expand=True, pady=(6, 10))
        wrapper = tk.Frame(border_wrap, background=self._colors["log_bg"])
        wrapper.pack(fill="both", expand=True)
        text = tk.Text(wrapper, height=height, wrap="word", state="disabled",
                       background=self._colors["log_bg"], foreground="#cbd5e1",
                       insertbackground="#14b8a6", selectbackground="#0d9488", selectforeground="#ffffff",
                       relief="flat", borderwidth=0, highlightthickness=0, padx=12, pady=10,
                       font=("DejaVu Sans Mono", 9))
        scroll = ttk.Scrollbar(wrapper, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return border_wrap, text

    def show(self, name):
        for p in self.pages.values():
            p.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        self.current_page = name
        order = ("check", "build", "guide", "stick", "done")
        cur = order.index(name) if name in order else -1
        for i, key in enumerate(order):
            lbl, base = self._step_labels[key]
            if cur >= 0 and i < cur:
                lbl.configure(text=f"✓ {base}", style="StepDone.TLabel")
            elif i == cur:
                lbl.configure(text=base, style="StepActive.TLabel")
            else:
                lbl.configure(text=base, style="StepTodo.TLabel")

    def _on_close(self):
        if self._busy:
            if not messagebox.askyesno("1401", tr("A task is still running. Close the window and stop waiting? "
                                                 "For a stick write, wait until it finishes to avoid leaving it half written."),
                                       parent=self):
                return
        self.destroy()

    # ------------------------------------------------------------------ page 0: intro
    def _page_intro(self, parent):
        hero = self._card(parent, padding=(22, 20), pady=(6, 14))
        top = ttk.Frame(hero, style="Card.TFrame")
        top.pack(fill="x")
        if getattr(self, "_icon_image", None) is not None:
            ttk.Label(top, image=self._icon_image, style="Card.TLabel").pack(side="left", padx=(0, 18))
        titles = ttk.Frame(top, style="Card.TFrame")
        titles.pack(side="left", fill="x", expand=True)
        ttk.Label(titles, text=tr("1401 Assistant"), style="HeroTitle.TLabel").pack(anchor="w")
        ttk.Label(titles, text=tr("macOS on the PC you already own — Linux edition"),
                  style="CardSub.TLabel").pack(anchor="w", pady=(4, 0))

        body = self._card(parent, padding=(22, 18), pady=(0, 12))
        text = tr(
            "The 1401 Assistant helps you install macOS on this PC, the way Boot Camp put Windows on a Mac.\n\n"
            "It checks this PC, builds the startup files macOS needs for your exact hardware, shows BIOS settings "
            "based on your scan and startup files, and makes a macOS install stick. Nothing about this PC is sent "
            "anywhere.\n\n"
            "You need: an internet connection and a USB stick of 4 GB or more that can be erased.\n\n"
            "1401 is new and may not work on every PC. If it does not work on yours, set up OpenCore by hand with "
            "the guide below; the NullMoth app works on any OpenCore setup.\n\n"
            "This Linux build runs the same bundled engine and OpenCore validator as the Windows program."
        )
        ttk.Label(body, text=text, wraplength=880, justify="left", style="Card.TLabel").pack(anchor="w")
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(6, 0))
        ttk.Button(row, text=tr("OpenCore Install Guide (dortania.github.io)"),
                   command=lambda: webbrowser.open("https://dortania.github.io/OpenCore-Install-Guide/")).pack(side="left")
        if linux_extras.list_builds(self.builds_dir):
            ttk.Button(row, text=tr("Load previous build"),
                       command=self._load_latest_build).pack(side="left", padx=(8, 0))
        quit_btn = ttk.Button(row, text=tr("Quit"), command=self._on_close)
        quit_btn.pack(side="right")
        start_btn = ttk.Button(row, text=tr("Check this PC  >"), style="Accent.TButton",
                               command=self._go_check)
        start_btn.pack(side="right", padx=(0, 10))
        ttk.Label(parent, text=tr("Credits: NullMoth Systems · engine based on OpCore Simplify and Hardware Sniffer "
                                  "· OpenCorePkg · ACPICA. This is a PolyForm Noncommercial 1.0.0 project; "
                                  "see LICENSE.txt and NOTICE.md."),
                  style="Sub.TLabel", wraplength=900, justify="left").pack(anchor="w", side="bottom", pady=(8, 0))

    def _go_check(self):
        self.show("check")
        self._do_scan()

    # ------------------------------------------------------------------ page 1: check this PC
    def _page_check(self, parent):
        self._header(parent, tr("Step 1 of 5 — Check this PC"), tr("Check this PC"),
                     tr("1401 reads this PC's hardware (processor, board, graphics, network, storage) and its ACPI "
                        "firmware tables. Scanning takes about a minute. Linux asks for your administrator password "
                        "through the system prompt because reading the ACPI tables needs root."))
        self.check_status = tk.StringVar(value=tr("This PC has not been checked yet."))
        ttk.Label(parent, textvariable=self.check_status, style="TLabel", wraplength=860,
                  justify="left").pack(anchor="w", pady=(0, 6))

        card = self._card(parent, padding=(16, 12), pady=(0, 8))
        hdr = ttk.Frame(card, style="Card.TFrame")
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ttk.Label(hdr, text=tr("This PC"), style="CardBold.TLabel").pack(side="left")
        self.copy_specs_btn = ttk.Button(hdr, text=tr("Copy specs"), command=self._copy_specs, state="disabled")
        self.copy_specs_btn.pack(side="right")
        if linux_extras.list_scans(self.scans_dir):
            ttk.Button(hdr, text=tr("Load previous scan"), command=self._load_latest_scan).pack(side="right", padx=(0, 6))
        self.hw_vars = {}
        self._hw_row(card, 1, tr("Board"), "Motherboard")
        self._hw_row(card, 2, tr("Processor"), "Processor")
        self._hw_row(card, 3, tr("Graphics"), "Graphics")
        self._hw_row(card, 4, tr("Network"), "Network")
        self._hw_row(card, 5, tr("Storage"), "Storage")
        self._hw_row(card, 6, "BIOS", "BIOS")
        card.columnconfigure(1, weight=1)
        self.compat_bar = ttk.Frame(card, style="Card.TFrame")
        self.compat_bar.grid(row=7, column=0, columnspan=2, sticky="w", pady=(8, 0))

        log_wrap, self.check_log = self._log_box(parent, height=7)
        self._append_log_to(self.check_log, tr("Nothing is sent anywhere. Press Check this PC to start.\n"))

        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(4, 0))
        back = ttk.Button(row, text=tr("< Back"), command=lambda: self.show("intro"))
        back.pack(side="left")
        self.check_continue = ttk.Button(row, text=tr("Continue to Build  >"), style="Accent.TButton",
                                         command=lambda: self.show("build"), state="disabled")
        self.check_continue.pack(side="right")
        self.check_again = ttk.Button(row, text=tr("Check this PC again"), command=self._do_scan)
        self.check_again.pack(side="right", padx=(0, 8))

    def _hw_row(self, parent, row, label, key):
        ttk.Label(parent, text=label, style="CardSub.TLabel", font=("DejaVu Sans", 9, "bold")).grid(
            row=row, column=0, sticky="nw", padx=(0, 14), pady=3)
        var = tk.StringVar(value="—")
        ttk.Label(parent, textvariable=var, style="Card.TLabel", wraplength=740, justify="left").grid(
            row=row, column=1, sticky="w", pady=3)
        self.hw_vars[key] = var

    def _append_log_to(self, widget, text):
        try:
            widget.configure(state="normal")
            widget.insert("end", text)
            widget.see("end")
            widget.configure(state="disabled")
        except tk.TclError:
            pass

    def _set_log_text(self, widget, text):
        try:
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", text)
            widget.see("end")
            widget.configure(state="disabled")
        except tk.TclError:
            pass

    def _do_scan(self):
        if self._busy:
            return
        self._show_progress("indeterminate")
        self.check_status.set(tr("Checking this PC… waiting for administrator authorisation to read the ACPI tables."))
        self._active_log = self.check_log
        self.check_log.configure(state="normal")
        self.check_log.delete("1.0", "end")
        self.check_log.configure(state="disabled")
        self._append_log(tr("Starting hardware scan (lsblk/sysfs/ACPI via sysfs)…\n"))
        scan_dir = _unique_dir(self.scans_dir, "scan")
        self._start_task(tr("Checking this PC…"), lambda: linux_usb.scan_to(scan_dir),
                         on_done=lambda res: self._scan_done(scan_dir),
                         on_error=lambda e: self.check_status.set(trf("The check failed: {}", e)),
                         buttons=[self.check_again, self.check_continue],
                         log=self.check_log)

    def _scan_done(self, scan_dir):
        report_path = os.path.join(scan_dir, "Report.json")
        try:
            with open(report_path, encoding="utf-8") as fh:
                rep = json.load(fh)
        except (OSError, ValueError) as e:
            self.check_status.set(trf("The scan finished but Report.json could not be read: {}", e))
            return
        self.scan_dir = scan_dir
        self.report_path = report_path
        self.raw_report = rep
        # a fresh scan invalidates any earlier EFI build and guide
        self.build_dir = None
        self.build_result = None
        self.guide_steps = None
        self.guide_key = None
        self.build_summary_var.set(tr("No build yet. Choose a macOS version and press Build."))
        self.build_continue.configure(state="disabled")
        self.save_efi_button.configure(state="disabled")
        self.guide_continue.configure(state="disabled")
        self._populate_hardware(rep)
        tables = len([n for n in os.listdir(os.path.join(scan_dir, "ACPI"))]) if os.path.isdir(os.path.join(scan_dir, "ACPI")) else 0
        self._append_log(trf("OK scan saved to {}\n", scan_dir))
        self._append_log(trf("OK {} ACPI table(s) saved; Report.json bound by SHA-256 for the build.\n", tables))
        self.check_status.set(tr("This PC was checked. Continue, or check again."))
        self.check_again.configure(state="normal")
        self.check_continue.configure(state="normal")
        self.copy_specs_btn.configure(state="normal")
        self.status_var.set(tr("This PC was checked."))

    def _populate_hardware(self, rep):
        mb = rep.get("Motherboard") or {}
        bios = rep.get("BIOS") or {}
        cpu = rep.get("CPU") or {}
        gpus = rep.get("GPU") or {}
        nets = rep.get("Network") or {}
        storage = rep.get("Storage Controllers") or rep.get("Storage") or {}
        board = mb.get("Name") or tr("Unknown board")
        parts = [board]
        if mb.get("Chipset"):
            parts.append(str(mb["Chipset"]))
        if mb.get("Platform"):
            parts.append(str(mb["Platform"]))
        self.hw_vars["Motherboard"].set(" · ".join(parts))
        self.hw_vars["Processor"].set(cpu.get("Processor Name") or tr("Unknown processor"))
        self.hw_vars["Graphics"].set("\n".join(gpus.keys()) or tr("Unknown graphics"))
        self.hw_vars["Network"].set("\n".join(nets.keys()) or tr("None found"))
        self.hw_vars["Storage"].set("\n".join(storage.keys()) or tr("None found"))
        bios_bits = []
        if bios.get("Version"):
            bios_bits.append("BIOS " + str(bios["Version"]))
        if bios.get("Firmware Type"):
            bios_bits.append(str(bios["Firmware Type"]))
        if bios.get("Secure Boot"):
            bios_bits.append("Secure Boot " + str(bios["Secure Boot"]))
        if bios.get("Above 4G Decoding"):
            bios_bits.append("Above 4G " + str(bios["Above 4G Decoding"]))
        self.hw_vars["BIOS"].set(" · ".join(bios_bits) or tr("Unknown"))
        self._render_compat_badges(rep)

    def _render_compat_badges(self, rep):
        if not hasattr(self, "compat_bar"):
            return
        for child in self.compat_bar.winfo_children():
            child.destroy()
        data = linux_extras.assess_hardware(rep)
        score = data["score"]
        s_color = "#2dd4bf" if score >= 80 else ("#fbbf24" if score >= 55 else "#f87171")
        tk.Label(self.compat_bar, text=trf("Readiness: {}%", score),
                 background=self._colors["surface_alt"], foreground=s_color,
                 font=("DejaVu Sans", 9, "bold"), padx=8, pady=3).pack(side="left", padx=(0, 8))
        palette = {"ok": "#2dd4bf", "warn": "#fbbf24", "bad": "#f87171"}
        for key, status, detail in data["items"]:
            color = palette.get(status, "#8b98a5")
            tk.Label(self.compat_bar, text=f"● {key}: {detail}",
                     background=self._colors["surface_alt"], foreground=color,
                     font=("DejaVu Sans", 8, "bold"), padx=7, pady=3).pack(side="left", padx=(0, 5))

    # ------------------------------------------------------------------ page 2: build
    def _page_build(self, parent):
        self._header(parent, tr("Step 2 of 5 — Build the Mac setup"), tr("Build the Mac setup"),
                     tr("1401 picks the newest macOS your hardware runs, builds the startup files (OpenCore EFI) for "
                        "it, and checks them with OpenCore's own validator. It downloads OpenCore and the needed drivers."))
        opts = self._card(parent, padding=(16, 12), pady=(0, 8))
        ttk.Label(opts, text=tr("Build options"), style="CardBold.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        ttk.Label(opts, text=tr("macOS version:"), style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=4)
        self.var_legacy = tk.BooleanVar(value=False)
        self._mac_choices = self._mac_labels()
        self.mac_var = tk.StringVar(value=self._mac_choices[0][0])
        self.mac_combo = ttk.Combobox(opts, textvariable=self.mac_var, state="readonly", width=44,
                                      values=[label for label, _code in self._mac_choices])
        self.mac_combo.grid(row=1, column=1, sticky="w", pady=4)

        ttk.Checkbutton(opts, text=tr("Experimental: older macOS releases (Mac OS X 10.7 – macOS 14 Sonoma)"),
                        variable=self.var_legacy, command=self._update_mac_choices,
                        style="Card.TCheckbutton").grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 2))
        self.var_exp = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text=tr("Include experimental drivers (Wi-Fi, AMD RDNA 4 graphics, USB and power fixes)"),
                        variable=self.var_exp, style="Card.TCheckbutton").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=2)
        self.var_arm = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text=tr("Also set up ARM apps (opt-in): after macOS starts, 1401 offers to finish setting "
                                      "up ARM app support with one click"), variable=self.var_arm,
                        style="Card.TCheckbutton").grid(row=4, column=0, columnspan=3, sticky="w", pady=2)

        theme_row = ttk.Frame(opts, style="Card.TFrame")
        theme_row.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 2))
        ttk.Label(theme_row, text=tr("OpenCore theme:"), style="Card.TLabel").pack(side="left", padx=(0, 8))
        self.oc_theme_var = tk.StringVar(value="NullMothDark")
        self.oc_theme_combo = ttk.Combobox(theme_row, textvariable=self.oc_theme_var, state="readonly",
                                           width=16, values=list(opencore_theme.THEMES))
        self.oc_theme_combo.pack(side="left")
        ttk.Button(theme_row, text=tr("Preview"), command=self._preview_theme).pack(side="left", padx=(8, 6))
        ttk.Button(theme_row, text=tr("Custom bg…"), command=self._choose_custom_bg).pack(side="left", padx=(0, 14))
        ttk.Label(theme_row, text=tr("Timeout (s):"), style="Card.TLabel").pack(side="left", padx=(0, 6))
        self.picker_timeout_var = tk.StringVar(value="10")
        ttk.Combobox(theme_row, textvariable=self.picker_timeout_var, state="readonly",
                     width=5, values=["3", "5", "10", "20"]).pack(side="left")
        self.var_quiet_boot = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text=tr("Quiet boot (remove -v — enable only after macOS already boots stably)"),
                        variable=self.var_quiet_boot, style="Card.TCheckbutton").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))

        summary_row = ttk.Frame(parent)
        summary_row.pack(fill="x", pady=(0, 4))
        self.build_summary_var = tk.StringVar(value=tr("No build yet. Choose a macOS version and press Build."))
        ttk.Label(summary_row, textvariable=self.build_summary_var, wraplength=600, justify="left").pack(side="left", fill="x", expand=True)
        self.open_build_btn = ttk.Button(summary_row, text=tr("Open folder"), state="disabled", command=self._open_build_folder)
        self.open_build_btn.pack(side="right")
        self.save_efi_button = ttk.Button(summary_row, text=tr("Save EFI as zip…"), state="disabled", command=self._save_efi_zip)
        self.save_efi_button.pack(side="right", padx=(0, 6))

        log_wrap, self.build_log = self._log_box(parent, height=13)
        self._append_log_to(self.build_log, tr("The build downloads OpenCore and kexts once into ~/.cache/1401, "
                                               "then creates the EFI in ~/.local/share/1401/builds/.\n"))

        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(4, 0))
        ttk.Button(row, text=tr("< Back"), command=lambda: self.show("check")).pack(side="left")
        self.build_continue = ttk.Button(row, text=tr("Continue to BIOS steps  >"), style="Accent.TButton",
                                         state="disabled", command=self._go_guide)
        self.build_continue.pack(side="right")
        self.build_button = ttk.Button(row, text=tr("Build"), style="Accent.TButton", command=self._do_build)
        self.build_button.pack(side="right", padx=(0, 8))

    def _mac_labels(self):
        choices = [(tr("Automatic (newest supported)"), ""), ("macOS 26 Tahoe", "25"), ("macOS 15 Sequoia", "24")]
        if self.var_legacy.get():
            suffix = tr("(experimental)")
            choices += [(f"{legacy.NAME[k]} {suffix}", str(k)) for k in sorted(legacy.NAME, reverse=True)]
        return choices

    def _mac_code(self):
        label = self.mac_var.get()
        for text, code in getattr(self, "_mac_choices", []):
            if text == label:
                return code
        return ""

    def _set_mac_code(self, code):
        for text, item_code in getattr(self, "_mac_choices", []):
            if item_code == (code or ""):
                self.mac_var.set(text)
                return
        if self._mac_choices:
            self.mac_var.set(self._mac_choices[0][0])

    def _update_mac_choices(self):
        current = self._mac_code()
        self._mac_choices = self._mac_labels()
        values = [label for label, _code in self._mac_choices]
        self.mac_combo.configure(values=values)
        self._set_mac_code(current)

    def _do_build(self, boot_logs=None):
        if self._busy:
            return
        if not self.report_path or not os.path.isfile(self.report_path):
            messagebox.showwarning("1401", tr("Run Check this PC first."), parent=self)
            return
        macos = self._mac_code()
        if macos and int(macos) < 24 and not self.var_legacy.get():
            messagebox.showwarning("1401", tr("Older macOS releases are experimental. Turn on the experimental older "
                                              "releases checkbox to build one."), parent=self)
            return
        build_dir = _unique_dir(self.builds_dir, "build")
        try:
            p_timeout = int(self.picker_timeout_var.get())
        except (TypeError, ValueError):
            p_timeout = 10
        policy = engine.Policy(macos=macos, legacy=self.var_legacy.get(),
                               experimental_drivers=self.var_exp.get(),
                               boot_logs=list(boot_logs or []),
                               oc_theme=self.oc_theme_var.get() or "NullMothDark",
                               picker_timeout=p_timeout,
                               quiet_boot=self.var_quiet_boot.get())
        self.build_continue.configure(state="disabled")
        self.build_summary_var.set(tr("Building the startup files for this PC…"))
        self._active_log = self.build_log
        self.build_log.configure(state="normal")
        self.build_log.delete("1.0", "end")
        self.build_log.configure(state="disabled")
        self._append_log(tr("Building the startup files for this PC…\n"))
        self.status_var.set(tr("Building the startup files for this PC…"))
        acpi_dir = os.path.join(self.scan_dir, "ACPI")
        report_path = self.report_path

        def work():
            res = engine.build(report_path, acpi_dir, build_dir, policy, echo=False, download=True)
            if getattr(res, "transcript", None):
                print(res.transcript)
            if not res.ok:
                raise RuntimeError(res.error or tr("The engine stopped without a result."))
            return res

        self._start_task(tr("Building the startup files for this PC…"), work,
                         on_done=lambda res: self._build_done(build_dir, res),
                         on_error=lambda e: self.build_summary_var.set(trf("The build stopped: {}", e)),
                         buttons=[self.build_button, self.build_continue, self.save_efi_button], log=self.build_log)

    def _build_summary_text(self, res):
        name = self._macos_name(res.macos_version)
        return trf("Ready: {} · SMBIOS {} · OpenCore validation passed · {} kexts",
                   name, res.smbios, len(res.kexts))

    def _show_build_result(self):
        res = self.build_result
        if not res:
            return
        self.build_summary_var.set(self._build_summary_text(res))
        self.build_button.configure(state="normal")
        self.build_continue.configure(state="normal")
        self.save_efi_button.configure(state="normal")
        self.open_build_btn.configure(state="normal")

    def _build_done(self, build_dir, res):
        self.build_dir = build_dir
        self.build_result = res
        self.guide_steps = None
        self.guide_key = None
        name = self._macos_name(res.macos_version)
        summary = self._build_summary_text(res)
        self.build_summary_var.set(summary)
        self._append_log(f"\nOK {summary}\n")
        if res.notices:
            self._append_log("\n" + tr("Notes:") + "\n" + "\n".join(f"  - {n}" for n in res.notices) + "\n")
        self.build_button.configure(state="normal")
        self.build_continue.configure(state="normal")
        self.save_efi_button.configure(state="normal")
        self.open_build_btn.configure(state="normal")
        self.status_var.set(trf("Built the EFI for {}.", name))

    def _save_efi_zip(self):
        if not self.build_dir or not os.path.isdir(os.path.join(self.build_dir, "EFI")):
            messagebox.showwarning("1401", tr("Build the Mac setup first."), parent=self)
            return
        name = self._macos_name(self.build_result.macos_version) if self.build_result else "macOS"
        default = "1401-EFI-" + name.replace(" ", "-") + ".zip"
        dest = filedialog.asksaveasfilename(parent=self, title=tr("Save EFI as zip"), defaultextension=".zip",
                                            initialfile=default,
                                            filetypes=[(tr("Zip"), "*.zip"), (tr("All files"), "*.*")])
        if not dest:
            return
        try:
            res = efi_export.export(self.build_dir, dest)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", trf("The zip was not saved: {}: {}", type(e).__name__, e), parent=self)
            return
        self.status_var.set(trf("Saved the EFI folder as {} ({} files).", res['zip'], res['files']))
        messagebox.showinfo("1401", trf("Saved the EFI folder as a zip:\n{}\n\n"
                                        "It holds EFI/ only; the macOS installer is not included.", res['zip']), parent=self)

    def _macos_name(self, version):
        try:
            darwin = int(str(version).split(".")[0])
        except (TypeError, ValueError):
            return str(version)
        return guide.macos_name(darwin) or engine.MACOS_NAMES.get(str(darwin), f"Darwin {darwin}")

    # ------------------------------------------------------------------ page 3: BIOS steps
    def _page_guide(self, parent):
        self._header(parent, tr("Step 3 of 5 — Your BIOS steps"), tr("Your BIOS steps"),
                     tr("These BIOS suggestions follow your scan and the startup files 1401 built. Check menu names in "
                        "the exact board manual, then take a photo before restarting. Turn TPM/PTT and SGX off only "
                        "if a later step explicitly asks for it — 1401 never asks for those."))
        wrapper, self.guide_text = self._log_box(parent, height=19)
        self.guide_text.configure(font=("DejaVu Sans", 10), background="#131a21", foreground="#e6edf3",
                                  padx=16, pady=12, spacing1=2, spacing3=3)
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(4, 0))
        ttk.Button(row, text=tr("< Back"), command=lambda: self.show("build")).pack(side="left")
        self.guide_open_btn = ttk.Button(row, text=tr("Open illustrated guide in browser"), command=self._open_guide_html)
        self.guide_open_btn.pack(side="left", padx=(8, 0))
        ttk.Button(row, text=tr("Reboot to BIOS"), command=self._reboot_bios).pack(side="left", padx=(8, 0))
        self.guide_continue = ttk.Button(row, text=tr("Continue to the macOS stick  >"), style="Accent.TButton",
                                         state="disabled", command=lambda: self._go_stick())
        self.guide_continue.pack(side="right")

    def _render_guide(self):
        if not self.build_result or not self.build_dir:
            return
        if self.guide_key != (self.build_dir, loc.language()):
            try:
                rep, cfg = guide.load(self.report_path, os.path.join(self.build_dir, "EFI", "OC", "config.plist"))
                macos_name = self._macos_name(self.build_result.macos_version)
                steps = guide.build_guide(rep, cfg, macos=macos_name,
                                          disabled_devices=self.build_result.disabled_devices, linux=True)
                self.guide_steps = (rep, cfg, steps, macos_name)
                text = guide.render_text(steps)
                self.guide_key = (self.build_dir, loc.language())
            except Exception as e:  # noqa: BLE001
                self.guide_steps = None
                text = trf("The install guide could not be generated ({}: {}).\n\n"
                           "The EFI itself passed validation. You can still continue and write the macOS stick; use the "
                           "OpenCore Install Guide at dortania.github.io for the BIOS steps of your board.",
                           type(e).__name__, e)
            self.guide_text.configure(state="normal")
            self.guide_text.delete("1.0", "end")
            self.guide_text.insert("1.0", text)
            self.guide_text.configure(state="disabled")
        self.guide_continue.configure(state="normal")

    def _go_guide(self):
        if not self.build_result or not self.build_dir:
            return
        self._render_guide()
        self.show("guide")

    def _open_guide_html(self):
        if not self.guide_steps:
            messagebox.showinfo("1401", tr("No illustrated guide is available for this build."), parent=self)
            return
        rep, _cfg, steps, macos_name = self.guide_steps
        try:
            page = guide.render_html(rep, steps, macos=macos_name)
            path = os.path.join(self.build_dir, "guide.html")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(page)
            self.guide_html_path = path
            webbrowser.open("file://" + path)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", trf("Could not open the guide: {}: {}", type(e).__name__, e), parent=self)

    # ------------------------------------------------------------------ page 4: stick
    def _page_stick(self, parent):
        self._header(parent, tr("Step 4 of 5 — Create the macOS stick"), tr("Create the macOS stick"),
                     tr("Plug in the USB stick that will become the macOS installer. EVERYTHING on it is erased. "
                        "1401 downloads macOS from Apple onto the PC first (checking Apple's signed chunklist), then "
                        "erases the stick and writes the recovery image, the startup files and the NullMoth NVIDIA "
                        "driver (if your graphics card needs it). The stick is unmounted when it finishes."))
        top = ttk.Frame(parent)
        top.pack(fill="x")
        ttk.Button(top, text=tr("Refresh USB sticks"), command=self._refresh_disks).pack(side="left")
        self.var_allow_large = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text=tr("Allow a USB drive larger than 256 GiB (confirm it is not a backup drive)"),
                        variable=self.var_allow_large, command=self._refresh_disks).pack(side="left", padx=(12, 0))
        self.apple_reach_lbl = tk.Label(top, text="", background=self._colors["bg"],
                                        foreground=self._colors["muted"], font=("DejaVu Sans", 9, "bold"))
        self.apple_reach_lbl.pack(side="right")

        recovery_row = ttk.Frame(parent)
        recovery_row.pack(fill="x", pady=(8, 0))
        self.var_local_recovery = tk.BooleanVar(value=False)
        ttk.Checkbutton(recovery_row, text=tr("Use a macOS recovery image I downloaded (BaseSystem.dmg + .chunklist):"),
                        variable=self.var_local_recovery).pack(side="left")
        self.local_recovery_path = tk.StringVar(value="")
        ttk.Button(recovery_row, text=tr("Choose folder…"), command=self._choose_recovery_dir).pack(side="left", padx=(8, 0))
        self.var_keep_cache = tk.BooleanVar(value=True)
        ttk.Checkbutton(parent, text=tr("Keep downloaded macOS recovery cache for re-writing sticks"),
                        variable=self.var_keep_cache).pack(anchor="w", pady=(4, 0))
        ttk.Label(parent, textvariable=self.local_recovery_path, style="Sub.TLabel",
                  wraplength=860, justify="left").pack(anchor="w")

        full_row = ttk.Frame(parent)
        full_row.pack(fill="x", pady=(4, 0))
        self.var_full_installer = tk.BooleanVar(value=False)
        ttk.Checkbutton(full_row, text=tr("Offline full macOS installer (InstallAssistant.pkg, ~17–19 GB, 32+ GB stick)"),
                        variable=self.var_full_installer).pack(side="left")
        self.full_pkg_path = tk.StringVar(value="")
        ttk.Button(full_row, text=tr("Choose .pkg…"), command=self._choose_full_pkg).pack(side="left", padx=(8, 0))
        ttk.Label(parent, textvariable=self.full_pkg_path, style="Sub.TLabel",
                  wraplength=860, justify="left").pack(anchor="w")

        columns = ("device", "model", "size", "status")
        tree_outer = ttk.Frame(parent, style="CardBorder.TFrame", padding=1)
        tree_outer.pack(fill="x", pady=(8, 6))
        tree_wrap = tk.Frame(tree_outer, background=self._colors["surface"])
        tree_wrap.pack(fill="x")
        self.disk_tree = ttk.Treeview(tree_wrap, columns=columns, show="headings", height=4, selectmode="browse")
        for col, title, width, anchor, stretch in (
                ("device", tr("Device"), 90, "w", False),
                ("model", tr("Model"), 170, "w", False),
                ("size", tr("Size"), 85, "e", False),
                ("status", tr("Status"), 520, "w", True)):
            self.disk_tree.heading(col, text=title)
            self.disk_tree.column(col, width=width, minwidth=width if not stretch else 320,
                                  anchor=anchor, stretch=stretch)
        dscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.disk_tree.yview)
        self.disk_tree.configure(yscrollcommand=dscroll.set)
        self.disk_tree.pack(side="left", fill="x", expand=True)
        dscroll.pack(side="right", fill="y")
        self.disk_tree.bind("<<TreeviewSelect>>", lambda _e: self._disk_selected())
        self.disk_detail = tk.StringVar(value=tr("Press Refresh to look for USB sticks."))
        ttk.Label(parent, textvariable=self.disk_detail, style="Sub.TLabel",
                  wraplength=920, justify="left").pack(anchor="w", pady=(0, 4))

        tools_card = self._card(parent, padding=(12, 8), pady=(2, 4))
        ttk.Label(tools_card, text=tr("Tools:"), style="CardSub.TLabel").pack(side="left", padx=(0, 8))
        ttk.Button(tools_card, text=tr("Read stick logs"), command=self._read_stick_logs).pack(side="left", padx=(0, 6))
        ttk.Button(tools_card, text=tr("Fix from stick logs"), command=self._rebuild_from_stick_logs).pack(side="left", padx=(0, 6))
        ttk.Button(tools_card, text=tr("Apply theme to stick"), command=self._apply_theme_to_stick).pack(side="left", padx=(0, 6))
        ttk.Button(tools_card, text=tr("Copy EFI to ESP…"), command=self._copy_efi_to_esp).pack(side="left", padx=(0, 6))
        ttk.Button(tools_card, text=tr("Disk advisor…"), command=self._open_disk_advisor).pack(side="left", padx=(0, 6))
        ttk.Button(tools_card, text=tr("Backups…"), command=self._open_backups).pack(side="left")

        log_wrap, self.stick_log = self._log_box(parent, height=9)
        self._append_log_to(self.stick_log, tr("Nothing on the stick is changed until you press Erase and create and "
                                               "confirm the warning.\n"))
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(4, 0))
        ttk.Button(row, text=tr("< Back"), command=lambda: self.show("guide")).pack(side="left")
        self.erase_button = ttk.Button(row, text=tr("Erase and create"), style="Danger.TButton",
                                       state="disabled", command=self._do_write)
        self.erase_button.pack(side="right")

    def _choose_recovery_dir(self):
        start = self.local_recovery_path.get().strip() or os.path.expanduser("~")
        chosen = filedialog.askdirectory(parent=self, initialdir=start if os.path.isdir(start) else os.path.expanduser("~"),
                                         title=tr("Folder with BaseSystem.dmg and BaseSystem.chunklist"))
        if chosen:
            self.local_recovery_path.set(chosen)
            self.var_local_recovery.set(True)

    def _choose_full_pkg(self):
        start = self.full_pkg_path.get().strip() or os.path.expanduser("~")
        chosen = filedialog.askopenfilename(
            parent=self, initialdir=os.path.dirname(start) if os.path.isfile(start) else os.path.expanduser("~"),
            title=tr("Choose InstallAssistant.pkg"),
            filetypes=[("InstallAssistant.pkg", "*.pkg"), (tr("All files"), "*.*")])
        if chosen:
            self.full_pkg_path.set(chosen)
            self.var_full_installer.set(True)

    def _go_stick(self):
        self.show("stick")
        self._refresh_disks()
        self._check_apple_reach()

    def _check_apple_reach(self):
        if not self.build_result or not hasattr(self, "apple_reach_lbl"):
            return
        try:
            darwin = linux_writer.darwin_major(self.build_result.macos_version)
        except Exception:  # noqa: BLE001
            return
        self.apple_reach_lbl.configure(text="● " + tr("Checking Apple…"), foreground=self._colors["muted"])

        def worker():
            res = apple_reach.check(darwin)
            self.q.put(("apple_reach", res))

        threading.Thread(target=worker, daemon=True).start()

    def _show_apple_reach(self, res):
        if not hasattr(self, "apple_reach_lbl"):
            return
        state = (res or {}).get("state")
        if state == "ok":
            self.apple_reach_lbl.configure(text="● " + tr("Apple reachable"), foreground="#2dd4bf")
        else:
            self.apple_reach_lbl.configure(text="● " + tr("Apple slow/blocked"), foreground="#fbbf24")

    def _choose_custom_bg(self):
        path = filedialog.askopenfilename(
            parent=self, title=tr("Choose OpenCore background image"),
            filetypes=[(tr("Images"), "*.png *.jpg *.jpeg *.webp"), (tr("All files"), "*.*")])
        if not path:
            return
        try:
            opencore_theme.build_custom_background(path, opencore_theme.custom_bg_path())
            self.oc_theme_var.set("NullMothDark")
            self.status_var.set(tr("Custom OpenCore background saved."))
            self._preview_theme()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", str(e), parent=self)

    def _open_backups(self):
        items = linux_extras.list_backups(self.data)
        win = tk.Toplevel(self)
        win.title(tr("Saved backups"))
        win.configure(background=self._colors["bg"])
        win.transient(self)
        card = self._card(win, padding=(16, 12), pady=12)
        if not items:
            ttk.Label(card, text=tr("No backups saved yet."), style="Card.TLabel").pack(anchor="w", pady=(0, 8))
        else:
            lb = tk.Listbox(card, width=64, height=10, background=self._colors["log_bg"],
                            foreground=self._colors["text"], selectbackground="#0d9488",
                            borderwidth=0, highlightthickness=0, font=("DejaVu Sans Mono", 9))
            lb.pack(fill="both", expand=True, pady=(0, 8))
            for it in items:
                lb.insert("end", f"[{it['kind']}] {it['name']}")
            ttk.Button(card, text=tr("Open backups folder"),
                       command=lambda: linux_extras.open_folder(os.path.join(self.data, "backups"))).pack(side="left")
        ttk.Button(card, text=tr("Close"), command=win.destroy).pack(side="right")

    def _selected_disk_device(self):
        sel = self.disk_tree.selection() if hasattr(self, "disk_tree") else ()
        if not sel:
            return None
        disk = self.disks_by_iid.get(sel[0]) or {}
        return disk.get("Device")

    def _refresh_disks(self, select_device=None):
        if self._busy:
            return
        prev = select_device or self._selected_disk_iid
        for item in self.disk_tree.get_children():
            self.disk_tree.delete(item)
        self.disks_by_iid = {}
        try:
            disks = linux_usb.list_disks()
        except Exception as e:  # noqa: BLE001
            self.disk_detail.set(trf("Could not list disks: {}", e))
            self.erase_button.configure(state="disabled")
            return
        usb = [d for d in disks if d.get("BusType") == "USB"]
        for d in usb:
            ok, why = linux_usb.eligible(d, self.var_allow_large.get())
            mounts = d.get("Mountpoints") or []
            if ok and mounts:
                status = trf("Ready (mounted at {}; will be unmounted)", ", ".join(mounts))
            elif ok:
                status = tr("Ready")
            else:
                status = "; ".join(why)
            iid = d.get("Device") or f"disk{d.get('Number')}"
            self.disks_by_iid[iid] = d
            self.disk_tree.insert("", "end", iid=iid, values=(
                d.get("Device") or "?", d.get("FriendlyName") or tr("USB disk"),
                f"{(d.get('Size') or 0) / GiB:.1f} GiB", status))
        if usb:
            self.disk_detail.set(trf("Found {} USB disk(s). Pick the stick that will become the macOS installer.", len(usb)))
        else:
            self.disk_detail.set(tr("No USB stick found. Plug in a stick of 4 GB or more (not the disk Linux runs from) "
                                    "and press Refresh USB sticks."))
        # restore selection if possible, else select first ready disk
        children = self.disk_tree.get_children()
        if prev in children:
            self.disk_tree.selection_set(prev)
        else:
            for iid in children:
                d = self.disks_by_iid.get(iid) or {}
                ok, _ = linux_usb.eligible(d, self.var_allow_large.get())
                if ok:
                    self.disk_tree.selection_set(iid)
                    break
        self._disk_selected()

    def _disk_selected(self):
        sel = self.disk_tree.selection()
        self._selected_disk_iid = sel[0] if sel else None
        if not sel:
            self.erase_button.configure(state="disabled")
            return
        disk = self.disks_by_iid.get(sel[0])
        if not disk:
            self.erase_button.configure(state="disabled")
            return
        ok, why = linux_usb.eligible(disk, self.var_allow_large.get())
        mounts = disk.get("Mountpoints") or []
        text = f"{disk.get('Device')} · {disk.get('FriendlyName')} · {(disk.get('Size') or 0) / GiB:.1f} GiB"
        if ok:
            text += " — " + tr("ready to write.") + (" " + tr("Mounted partitions will be unmounted before erasing.") if mounts else "")
        else:
            text += " — " + tr("cannot use: ") + "; ".join(why)
        self.disk_detail.set(text)
        self.erase_button.configure(state="normal" if (ok and not self._busy) else "disabled")

    def _do_write(self):
        if self._busy:
            return
        if not self.build_dir or not self.build_result:
            messagebox.showwarning("1401", tr("Build the Mac setup first."), parent=self)
            return
        iid = self._selected_disk_iid
        disk = self.disks_by_iid.get(iid) if iid else None
        if not disk:
            messagebox.showwarning("1401", tr("Pick a USB stick first."), parent=self)
            return
        ok, why = linux_usb.eligible(disk, self.var_allow_large.get())
        if not ok:
            messagebox.showerror("1401", tr("Cannot use this disk: ") + "; ".join(why), parent=self)
            return
        # Quick EFI sanity before asking the user to erase anything; the writer re-checks completely before formatting.
        try:
            checked = validate.validate(self.build_dir)
            if not checked.get("ok"):
                reasons = checked.get("invariants") or [checked.get("error") or tr("The OpenCore configuration did not pass validation.")]
                messagebox.showerror("1401", tr("The EFI must be rebuilt before erasing the stick: ") + "; ".join(reasons),
                                     parent=self)
                return
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", trf("The EFI could not be checked: {}: {}", type(e).__name__, e), parent=self)
            return
        size = (disk.get("Size") or 0) / GiB
        full_mode = self.var_full_installer.get()
        if full_mode and int(disk.get("Size") or 0) < fullinstaller.MIN_STICK:
            messagebox.showwarning("1401", tr("Offline full installer needs a 32 GB+ USB stick."), parent=self)
            return
        if not messagebox.askyesno(
                tr("1401 - erase this stick?"),
                trf("Erase {} — {} ({:.1f} GiB)\n"
                    "and make it the macOS installer?\n\nEverything on it will be lost.",
                    disk.get('Device'), disk.get('FriendlyName'), size),
                parent=self, icon="warning"):
            return
        recovery_dir = None
        if self.var_local_recovery.get():
            chosen = self.local_recovery_path.get().strip()
            if not chosen:
                messagebox.showwarning("1401", tr("Choose the folder that holds BaseSystem.dmg and its .chunklist, "
                                                  "or untick the local recovery image box."), parent=self)
                return
            recovery_dir = chosen
        pkg_override = self.full_pkg_path.get().strip() if (full_mode and self.full_pkg_path.get().strip()) else None
        darwin = linux_writer.darwin_major(self.build_result.macos_version)
        self._active_log = self.stick_log
        self.stick_log.configure(state="normal")
        self.stick_log.delete("1.0", "end")
        self.stick_log.configure(state="disabled")
        self._append_log(trf("Preparing {} ({}, {:.1f} GiB)…\n", disk.get('Device'), disk.get('FriendlyName'), size))
        self.status_var.set(tr("Preparing the macOS recovery image…"))
        report_path = self.report_path
        build_dir = self.build_dir
        arm_apps = self.var_arm.get()
        allow_large = self.var_allow_large.get()
        keep_cache = self.var_keep_cache.get()
        cache_root = self.recovery_cache
        self._speed.reset()
        self._last_progress_label = ""

        def work():
            local_info, cache_dir = linux_writer.prepare_recovery(
                darwin, cache_root, log=print, progress=self._write_progress,
                recovery_dir=recovery_dir)
            full_pkg = full_prod = None
            if full_mode:
                full_pkg, full_prod = linux_writer.prepare_full_installer(
                    darwin, cache_root, log=print, progress=self._write_progress,
                    pkg_path=pkg_override)
            return linux_writer.write_stick(
                disk, build_dir, report_path, local_info, cache_dir,
                progress=self._write_progress, log=print, arm_apps=arm_apps,
                allow_large=allow_large, cache_root=cache_root, keep_cache=keep_cache,
                full_pkg=full_pkg, full_product=full_prod)

        self._start_task(tr("Writing the macOS installer stick…"), work,
                         on_done=self._write_done,
                         on_error=lambda e: self._refresh_disks(),
                         buttons=[self.erase_button], log=self.stick_log)

    def _write_progress(self, done, total, label=""):
        if not total or total <= 0:
            self._speed.reset()
            self._last_progress_label = label
            self.q.put(("progress", (-1, tr(label) if label else tr("verifying and finishing the stick…"))))
            return
        if label != self._last_progress_label:
            self._speed.reset()
            self._last_progress_label = label
        pct = int(done * 100 / total)
        if pct >= 100:
            self.q.put(("progress", (-1, tr("verifying and finishing the stick…"))))
            return
        mb_s, eta = self._speed.update(done, total)
        base = tr(label) if label else tr("writing the macOS installer stick")
        parts = [base]
        if mb_s >= 0.1:
            parts.append(f"{mb_s:.1f} MB/s")
        eta_s = linux_extras.format_eta(eta)
        if eta_s:
            parts.append(f"ETA {eta_s}")
        self.q.put(("progress", (pct, " · ".join(parts))))

    # ------------------------------------------------------------------ extras
    def _start_update_check(self):
        def check():
            info = linux_extras.check_latest_release(VERSION)
            if info:
                self.q.put(("update", info))
        threading.Thread(target=check, daemon=True).start()

    def _show_update_banner(self, info):
        self._update_info = info
        try:
            self.update_btn.configure(text=trf("Update: {}", info["tag"]))
            if not self.update_btn.winfo_ismapped():
                self.update_btn.pack(side="right")
        except tk.TclError:
            pass

    def _open_update_url(self):
        if self._update_info and self._update_info.get("url"):
            webbrowser.open(self._update_info["url"])

    def _load_latest_scan(self):
        scans = linux_extras.list_scans(self.scans_dir)
        if not scans:
            messagebox.showinfo("1401", tr("No previous scan found."), parent=self)
            return
        self._scan_done(scans[0]["dir"])

    def _load_latest_build(self):
        builds = linux_extras.list_builds(self.builds_dir)
        if not builds:
            messagebox.showinfo("1401", tr("No previous build found."), parent=self)
            return
        try:
            res, scan_dir, report_path = linux_extras.load_saved_build(builds[0]["dir"], self.scans_dir)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", str(e), parent=self)
            return
        if report_path and os.path.isfile(report_path):
            try:
                with open(report_path, encoding="utf-8") as fh:
                    self.raw_report = json.load(fh)
                self.scan_dir = scan_dir
                self.report_path = report_path
                self._populate_hardware(self.raw_report)
                self.check_status.set(tr("This PC was checked. Continue, or check again."))
                self.check_again.configure(state="normal")
                self.check_continue.configure(state="normal")
                self.copy_specs_btn.configure(state="normal")
            except (OSError, ValueError):
                pass
        self._build_done(builds[0]["dir"], res)
        self.show("build")

    def _copy_specs(self):
        if not self.raw_report:
            return
        m_name = self._macos_name(self.build_result.macos_version) if self.build_result else ""
        text = linux_extras.format_hardware_summary(self.raw_report, self.build_result, m_name)
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status_var.set(tr("Hardware summary copied to clipboard."))

    def _open_build_folder(self):
        if not self.build_dir or not linux_extras.open_folder(self.build_dir):
            messagebox.showinfo("1401", tr("Build the Mac setup first."), parent=self)

    def _reboot_bios(self):
        if not messagebox.askyesno(
                tr("Reboot to BIOS"),
                tr("Restart the PC directly into BIOS/UEFI setup now? Save all open work first."),
                parent=self, icon="warning"):
            return
        try:
            linux_extras.reboot_to_firmware()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", trf("Could not reboot to BIOS: {}", e), parent=self)

    def _preview_theme(self):
        theme = self.oc_theme_var.get() or "NullMothDark"
        if theme == "Builtin":
            messagebox.showinfo("1401", tr("Builtin is OpenCore's classic text boot menu (no background image)."), parent=self)
            return
        png = opencore_theme.extract_background_png(theme)
        if not png:
            messagebox.showinfo("1401", tr("GoldenGate uses OpenCore's default OcBinaryData theme icons."), parent=self)
            return
        try:
            import io as _io  # noqa: PLC0415
            from PIL import Image, ImageTk  # noqa: PLC0415
            im = Image.open(_io.BytesIO(png)).resize((800, 450), Image.Resampling.LANCZOS)
            win = tk.Toplevel(self)
            win.title(f"OpenCore Theme — {theme}")
            win.configure(background=self._colors["bg"])
            photo = ImageTk.PhotoImage(im)
            lbl = ttk.Label(win, image=photo)
            lbl.image = photo
            lbl.pack(padx=12, pady=12)
            ttk.Button(win, text=tr("Close"), command=win.destroy).pack(pady=(0, 12))
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", str(e), parent=self)

    def _find_mounted_1401(self):
        disk = self.disks_by_iid.get(self._selected_disk_iid) if self._selected_disk_iid else None
        if disk:
            for mp in disk.get("Mountpoints") or []:
                if os.path.isfile(os.path.join(mp, "EFI", "OC", "config.plist")):
                    return mp
        for d in self.disks_by_iid.values():
            for mp in d.get("Mountpoints") or []:
                if os.path.isfile(os.path.join(mp, "EFI", "OC", "config.plist")):
                    return mp
        return filedialog.askdirectory(parent=self, title=tr("Select mounted 1401 USB stick folder")) or ""

    def _read_stick_logs(self):
        mp = self._find_mounted_1401()
        if not mp:
            return
        data = linux_extras.read_stick_logs(mp)
        self._active_log = self.stick_log
        if not data["files"]:
            self._append_log(trf("No opencore-*.txt or panic logs found in {}\n", mp))
            return
        self._append_log(trf("OK found {} log file(s) in {}\n", len(data["files"]), mp))
        if data["highlights"]:
            self._append_log(tr("Key lines:") + "\n" + "\n".join("  " + x for x in data["highlights"]) + "\n")
        self._append_log(data["text"][-6000:] + "\n")

    def _rebuild_from_stick_logs(self):
        if not self.report_path or not os.path.isfile(self.report_path):
            messagebox.showwarning("1401", tr("Run Check this PC first."), parent=self)
            return
        mp = self._find_mounted_1401()
        if not mp:
            return
        logs = linux_extras.find_boot_logs(mp)
        if not logs:
            messagebox.showinfo("1401", trf("No opencore-*.txt or panic logs found in {}\n", mp), parent=self)
            return
        dest = _unique_dir(os.path.join(self.data, "boot-logs"), "logs")
        copied = []
        for src in logs[:5]:
            dst = os.path.join(dest, os.path.basename(src))
            try:
                shutil.copy2(src, dst)
                copied.append(dst)
            except OSError:
                continue
        if not copied:
            messagebox.showerror("1401", tr("Could not copy boot logs from the stick."), parent=self)
            return
        self.show("build")
        self.build_summary_var.set(trf("Rebuilding EFI with {} boot log(s)…", len(copied)))
        self._do_build(boot_logs=copied)

    def _apply_theme_to_stick(self):
        mp = self._find_mounted_1401()
        if not mp:
            return
        theme = self.oc_theme_var.get() or "NullMothDark"
        try:
            t_val = int(self.picker_timeout_var.get())
        except (TypeError, ValueError):
            t_val = 10
        quiet = self.var_quiet_boot.get()
        try:
            res = opencore_theme.apply_to_existing(
                mp, theme=theme, timeout=t_val, quiet_boot=quiet,
                backup_dir=os.path.join(self.data, "backups"))
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", str(e), parent=self)
            return
        self._active_log = self.stick_log
        if res["ok"]:
            self._append_log(trf("OK applied theme {} to {} (backup saved, ocvalidate passed)\n", theme, mp))
            self.status_var.set(trf("Applied theme {} to stick.", theme))
        else:
            self._append_log(trf("WARN theme validation failed; original config.plist restored: {}\n",
                                 res.get("validation") or ""))
            messagebox.showerror("1401", tr("ocvalidate failed; original config.plist was restored."), parent=self)

    def _copy_efi_to_esp(self):
        efi_src = os.path.join(self.build_dir, "EFI") if self.build_dir else ""
        if not efi_src or not os.path.isfile(os.path.join(efi_src, "OC", "config.plist")):
            mp = self._find_mounted_1401()
            if not mp:
                return
            efi_src = os.path.join(mp, "EFI")
        if not os.path.isfile(os.path.join(efi_src, "OC", "config.plist")):
            messagebox.showwarning("1401", tr("Build the Mac setup first."), parent=self)
            return
        esps = linux_usb.list_esp_partitions()
        if not esps:
            messagebox.showinfo("1401", tr("No FAT32 EFI System Partition found."), parent=self)
            return
        win = tk.Toplevel(self)
        win.title(tr("Copy EFI to internal ESP"))
        win.configure(background=self._colors["bg"])
        win.transient(self)
        win.grab_set()
        card = self._card(win, padding=(16, 14), pady=12)
        ttk.Label(card, text=tr("Pick the target EFI System Partition. Existing EFI/ will be backed up first; "
                                "Windows/Linux bootloaders are kept untouched."),
                  style="Card.TLabel", wraplength=520, justify="left").pack(anchor="w", pady=(0, 8))
        labels = [f"{e['Device']} ({e['Size'] / (1 << 20):.0f} MiB)" +
                  (f" · {', '.join(e['Mountpoints'])}" if e["Mountpoints"] else "") for e in esps]
        choice_var = tk.StringVar(value=labels[0])
        ttk.Combobox(card, textvariable=choice_var, state="readonly", width=52, values=labels).pack(anchor="w", pady=(0, 8))
        replace_boot_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(card, text=tr("Also copy EFI/BOOT/BOOTx64.efi (only if you want OpenCore as fallback)"),
                        variable=replace_boot_var, style="Card.TCheckbutton").pack(anchor="w", pady=(0, 6))
        reg_uefi_var = tk.BooleanVar(value=os.path.isdir("/sys/firmware/efi"))
        ttk.Checkbutton(card, text=tr("Register OpenCore in UEFI boot menu (efibootmgr)"),
                        variable=reg_uefi_var, style="Card.TCheckbutton").pack(anchor="w", pady=(0, 10))

        def do_copy():
            idx = labels.index(choice_var.get()) if choice_var.get() in labels else 0
            target = esps[idx]["Device"]
            if not messagebox.askyesno(
                    tr("Copy EFI to ESP…"),
                    trf("Copy EFI/OC to {}?\n\nA full backup of the existing EFI/ folder will be saved in "
                        "~/.local/share/1401/esp-backups/.", target),
                    parent=win, icon="warning"):
                return
            win.destroy()
            backup_dir = os.path.join(self.data, "esp-backups")
            replace_boot = replace_boot_var.get()
            reg_uefi = reg_uefi_var.get()
            self._active_log = self.stick_log

            def after_copy(res):
                self._append_log(trf("OK copied EFI/OC to {} (backup: {})\n",
                                     res.get("partition"), res.get("backup") or "none"))
                uefi = res.get("uefi") or {}
                if uefi.get("note"):
                    self._append_log(f"UEFI: {uefi['note']}\n")
                self.status_var.set(trf("Copied EFI/OC to {}.", res.get("partition")))

            self._start_task(
                tr("Copying EFI to internal ESP…"),
                lambda: linux_usb.install_esp(target, efi_src, backup_dir,
                                              replace_boot=replace_boot, register_uefi=reg_uefi),
                on_done=after_copy,
                log=self.stick_log)

        btns = ttk.Frame(card, style="Card.TFrame")
        btns.pack(fill="x")
        ttk.Button(btns, text=tr("Close"), command=win.destroy).pack(side="left")
        ttk.Button(btns, text=tr("Copy EFI to ESP…"), style="Accent.TButton", command=do_copy).pack(side="right")

    def _open_disk_advisor(self):
        try:
            info = linux_extras.analyze_dualboot_disk()
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("1401", str(e), parent=self)
            return
        win = tk.Toplevel(self)
        win.title(tr("Dual-Boot Disk Advisor"))
        win.configure(background=self._colors["bg"])
        win.transient(self)
        card = self._card(win, padding=(16, 14), pady=12)
        dev_line = f"{info['root_device'] or '/'} · {info['root_fs']}" + (f" · {info['root_model']}" if info["root_model"] else "")
        ttk.Label(card, text=f"{tr('Linux root disk')}: {dev_line}", style="Card.TLabel",
                  font=("DejaVu Sans", 10, "bold")).pack(anchor="w")
        ttk.Label(card, text=f"{info['total_gib']:.1f} GiB total · {info['used_gib']:.1f} GiB used · {info['free_gib']:.1f} GiB free",
                  style="CardSub.TLabel").pack(anchor="w", pady=(0, 6))
        esp = info.get("esp")
        if esp:
            esp_status = "OK" if esp["ok"] else tr("Low free space")
            ttk.Label(card, text=f"EFI ({esp['path']}): {esp['free_mib']} MiB / {esp['total_mib']} MiB ({esp_status})",
                      style="CardSub.TLabel").pack(anchor="w", pady=(0, 8))
        rec = info["recommended_macos_gb"]
        rec_text = (trf("Recommended for macOS: {} GB (max safe: {} GB). Linux will keep ~{} GB total (~{} GB free).",
                        rec, info["max_safe_macos_gb"], info["linux_after_gb"], info["linux_free_after_gb"])
                    if rec > 0 else
                    tr("Not enough free space to shrink safely (keep at least 25 GiB free on Linux). Move large files to another drive first."))
        ttk.Label(card, text=rec_text, style="Card.TLabel", wraplength=560, justify="left").pack(anchor="w", pady=(0, 8))
        cmds_text = "\n".join(info["commands"])
        if cmds_text:
            txt = tk.Text(card, width=72, height=7, background=self._colors["log_bg"],
                          foreground=self._colors["text"], font=("DejaVu Sans Mono", 9),
                          relief="flat", highlightthickness=0)
            txt.insert("1.0", cmds_text)
            txt.configure(state="disabled")
            txt.pack(fill="x", pady=(0, 8))
        btns = ttk.Frame(card, style="Card.TFrame")
        btns.pack(fill="x")
        if cmds_text:
            ttk.Button(btns, text=tr("Copy commands"),
                       command=lambda: (self.clipboard_clear(), self.clipboard_append(cmds_text),
                                        self.status_var.set(tr("Commands copied to clipboard.")))).pack(side="left")
        ttk.Button(btns, text=tr("Close"), command=win.destroy).pack(side="right")

    def _write_done(self, res):
        self.write_result = res
        self.status_var.set(tr("The macOS stick is ready."))
        self._display_name = self._macos_name(self.build_result.macos_version) if self.build_result else "macOS"
        self._fill_done()
        self.show("done")

    # ------------------------------------------------------------------ page 5: done
    def _page_done(self, parent):
        self._header(parent, tr("Step 5 of 5 — Done"), tr("The macOS stick is ready."),
                     tr("The stick is unmounted and safe to remove. Restart the PC and boot from it to install macOS."))
        card = self._card(parent, padding=(22, 18), pady=(6, 14))
        self.done_name_var = tk.StringVar(value="")
        ttk.Label(card, textvariable=self.done_name_var, style="Summary.TLabel",
                  font=("DejaVu Sans", 12, "bold")).pack(anchor="w", pady=(0, 12))
        steps = tr(
            "1. Restart and open your board's boot menu (the key is in your BIOS steps), then choose the stick.\n\n"
            "2. In the 1401 boot menu choose \"Install macOS\" and follow Apple's installer. The screen can stay still "
            "for up to two minutes while macOS is read from the stick: do not restart.\n\n"
            "3. When macOS is running, open the NullMoth folder on the stick and run install-all.command (or 1401.app) "
            "to install the NVIDIA driver, copy EFI to the internal disk, and optionally enable quiet boot."
        )
        self.done_steps_var = tk.StringVar(value=steps)
        ttk.Label(card, textvariable=self.done_steps_var, style="Card.TLabel", wraplength=880, justify="left").pack(anchor="w")
        ttk.Label(parent, text=tr("Keep the stick plugged in until the installation finishes. The installer erases the "
                                  "destination disk you choose in Disk Utility, not this USB stick."),
                  style="Sub.TLabel", wraplength=900, justify="left").pack(anchor="w", pady=(4, 0))
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(18, 0), side="bottom")
        ttk.Button(row, text=tr("Write another stick"), command=lambda: self._go_stick()).pack(side="left")
        ttk.Button(row, text=tr("Copy EFI to ESP…"), command=self._copy_efi_to_esp).pack(side="left", padx=(8, 0))
        ttk.Button(row, text=tr("Close"), style="Accent.TButton", command=self._on_close).pack(side="right")

    def _fill_done(self):
        res = self.write_result or {}
        name = getattr(self, "_display_name", "macOS")
        detail = res.get("stick") or ""
        self.done_name_var.set(trf("{} installer written to {}", name, detail) if detail
                               else trf("{} installer ready", name))
        base = tr(
            "1. Restart and open your board's boot menu (the key is in your BIOS steps), then choose the stick.\n\n"
            "2. In the 1401 boot menu choose \"Install macOS\" and follow Apple's installer. The screen can stay still "
            "for up to two minutes while macOS is read from the stick: do not restart.\n\n"
            "3. When macOS is running, open the NullMoth folder on the stick and run install-all.command (or 1401.app) "
            "to install the NVIDIA driver, copy EFI to the internal disk, and optionally enable quiet boot."
        )
        if res.get("full_installer"):
            base += (
                "\n\n" + tr("Offline full installer (NMINSTALL) is included! In Recovery > Utilities > Terminal run:") + "\n"
                + f"  {fullinstaller.MOUNT_LINE}\n"
                + f'  bash /Volumes/{fullinstaller.LABEL}/{fullinstaller.SCRIPT_NAME} "Macintosh HD"'
            )
        self.done_steps_var.set(base)


def main(argv=None):
    app = Linux1401App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
