"""Modern native GTK4 + libadwaita front end for 1401 Linux edition.

Runs directly over the existing p1401 Python engine (engine, scan, apple, apple_reach,
fullinstaller, guide, linux_usb, linux_writer, linux_extras, opencore_theme, loc).
Falls back cleanly to Tkinter (p1401.linux_app) when PyGObject/GTK4/libadwaita are absent
or when A1401_UI=tk is set.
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

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import (  # noqa: E402
    apple_reach,
    efi_export,
    engine,
    fullinstaller,
    guide,
    legacy,
    linux_extras,
    linux_usb,
    linux_writer,
    loc,
    opencore_theme,
    validate,
)
from .linux_app import (  # noqa: E402
    ICON_JPG,
    VERSION,
    _unique_dir,
    data_home,
    detect_language,
    load_settings,
    save_settings,
)
from .linux_usb import GiB, UsbError  # noqa: E402


def tr(text):
    return loc.t(text)


def trf(text, *args):
    return loc.t(text).format(*args)


CUSTOM_CSS = b"""
window, .background {
  background-color: #0f1419;
  color: #e6edf3;
}
headerbar {
  background-color: #131a21;
  border-bottom: 1px solid #24303c;
  box-shadow: none;
}
.step-pill {
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  color: #64748b;
  background-color: transparent;
}
.step-pill-active {
  color: #0b1414;
  background-color: #14b8a6;
}
.step-pill-done {
  color: #5eead4;
  background-color: rgba(20, 184, 166, 0.14);
}
.hero-card {
  background-color: #161d24;
  border: 1px solid #263340;
  border-radius: 16px;
  padding: 24px;
}
.log-card {
  background-color: #0b1015;
  border: 1px solid #24303c;
  border-radius: 12px;
}
.log-view, .log-view text {
  background-color: #0b1015;
  color: #cbd5e1;
  font-family: "DejaVu Sans Mono", monospace;
  font-size: 12px;
}
.guide-view, .guide-view text {
  background-color: #131a21;
  color: #e6edf3;
  font-size: 13px;
}
.badge {
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  background-color: #1d2630;
}
.badge-ok { color: #2dd4bf; }
.badge-warn { color: #fbbf24; }
.badge-bad { color: #f87171; }
button.suggested-action {
  background-color: #0d9488;
  color: #ffffff;
  font-weight: 700;
}
button.suggested-action:hover {
  background-color: #14b8a6;
  color: #081212;
}
button.destructive-action {
  background-color: #dc2626;
  color: #ffffff;
  font-weight: 700;
}
button.destructive-action:hover {
  background-color: #ef4444;
}
progressbar trough {
  background-color: #1f2933;
  min-height: 7px;
  border-radius: 999px;
}
progressbar progress {
  background-color: #14b8a6;
  min-height: 7px;
  border-radius: 999px;
}
.moth-avatar {
  border-radius: 18px;
}
.footer-bar {
  background-color: #131a21;
  border-top: 1px solid #24303c;
}
.step-bar {
  background-color: #11181f;
  border-bottom: 1px solid #24303c;
}
.nav-bar {
  background-color: #11181f;
  border-top: 1px solid #24303c;
}
"""

STEPS = (
    ("check", "1. Check"),
    ("build", "2. Build"),
    ("guide", "3. BIOS"),
    ("stick", "4. USB stick"),
    ("done", "5. Done"),
)


def _rounded_icon_picture(path, size=84):
    if not os.path.isfile(path):
        return None
    try:
        pic = Gtk.Picture.new_for_filename(path)
        pic.set_size_request(size, size)
        pic.set_can_shrink(True)
        pic.set_content_fit(Gtk.ContentFit.COVER)
        pic.add_css_class("moth-avatar")
        return pic
    except Exception:  # noqa: BLE001
        return None


def _clear_box(box):
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


class Gtk1401Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app)
        self.language = detect_language()
        loc.set_language(self.language)
        os.environ["A1401_LANG"] = self.language

        self.set_title(trf("1401 {} — macOS on the PC you already own", VERSION))
        self.set_default_size(1040, 820)
        self.set_size_request(820, 580)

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
        self._speed = linux_extras.SpeedMeter()
        self._last_progress_label = ""
        self._update_info = None
        self._apple_reach_state = None

        # Session state
        self.current_page = "intro"
        self.scan_dir = None
        self.report_path = None
        self.raw_report = None
        self.build_dir = None
        self.build_result = None
        self.guide_steps = None
        self.guide_key = None
        self.write_result = None
        self.disks = []
        self.selected_device = None

        # Persistent option state across language switches
        self.opt_legacy = False
        self.opt_exp = False
        self.opt_arm = False
        self.opt_mac_code = ""
        self.opt_theme = "NullMothDark"
        self.opt_timeout = "10"
        self.opt_quiet_boot = False
        self.opt_allow_large = False
        self.opt_local_recovery = False
        self.opt_local_recovery_dir = ""
        self.opt_keep_cache = True
        self.opt_full_installer = False
        self.opt_full_pkg_path = ""

        # Saved log buffers so switching language keeps logs
        self._log_buffers_text = {"check": "", "build": "", "stick": ""}
        self._suppress_signals = False

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self._poll_id = GLib.timeout_add(80, self._poll_queue)
        self._show_page("intro")
        self._start_update_check()

    # ------------------------------------------------------------------ UI shell
    def _toast(self, msg):
        try:
            self.toast_overlay.add_toast(Adw.Toast.new(str(msg)))
        except Exception:  # noqa: BLE001
            pass

    def _build_ui(self):
        self._suppress_signals = True
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.toast_overlay.set_child(root)

        header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        lbl_title = Gtk.Label(label=tr("1401 Assistant"))
        lbl_title.add_css_class("heading")
        title_box.append(lbl_title)
        lbl_ver = Gtk.Label(label=f"v{VERSION} · Linux · GTK4")
        lbl_ver.add_css_class("caption")
        lbl_ver.add_css_class("dim-label")
        title_box.append(lbl_ver)
        header.set_title_widget(title_box)

        # Language dropdown on the right of the header bar
        lang_model = Gtk.StringList.new(["English", "Русский"])
        self.lang_dd = Gtk.DropDown(model=lang_model)
        self.lang_dd.set_selected(1 if self.language == "ru" else 0)
        self.lang_dd.set_tooltip_text(tr("Language:"))
        self.lang_dd.connect("notify::selected", self._on_lang_changed)
        header.pack_end(self.lang_dd)
        root.append(header)

        # Update notification banner
        self.update_banner = Adw.Banner()
        self.update_banner.set_button_label("GitHub")
        self.update_banner.set_revealed(False)
        self.update_banner.connect("button-clicked", self._open_update_url)
        root.append(self.update_banner)
        if self._update_info:
            self._show_update_banner(self._update_info)

        # Step indicator bar
        step_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        step_wrap.add_css_class("step-bar")
        step_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        step_bar.set_halign(Gtk.Align.CENTER)
        step_bar.set_hexpand(True)
        step_bar.set_margin_top(8)
        step_bar.set_margin_bottom(8)
        self._step_pills = {}
        for idx, (key, label) in enumerate(STEPS):
            if idx > 0:
                sep = Gtk.Label(label="›")
                sep.add_css_class("dim-label")
                step_bar.append(sep)
            pill = Gtk.Label(label=tr(label))
            pill.add_css_class("step-pill")
            step_bar.append(pill)
            self._step_pills[key] = (pill, tr(label))
        step_wrap.append(step_bar)
        root.append(step_wrap)

        # Main animated view stack inside a clamp for comfortable reading width,
        # with pinned navigation bars outside ScrolledWindow on wizard pages.
        self.stack = Adw.ViewStack()
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)

        pages = (
            ("intro", self._page_intro),
            ("check", self._page_check),
            ("build", self._page_build),
            ("guide", self._page_guide),
            ("stick", self._page_stick),
            ("done", self._page_done),
        )
        for name, builder in pages:
            page_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scrolled.set_vexpand(True)
            clamp = Adw.Clamp()
            clamp.set_maximum_size(940)
            clamp.set_tightening_threshold(760)
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            inner.set_margin_start(20)
            inner.set_margin_end(20)
            inner.set_margin_top(14)
            inner.set_margin_bottom(14)
            nav_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            nav_wrap.add_css_class("nav-bar")
            nav_clamp = Adw.Clamp()
            nav_clamp.set_maximum_size(940)
            nav_clamp.set_tightening_threshold(760)
            nav_clamp.set_hexpand(True)
            nav_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            nav_slot.set_margin_start(20)
            nav_slot.set_margin_end(20)
            nav_slot.set_margin_top(10)
            nav_slot.set_margin_bottom(10)
            self._cur_nav = nav_slot
            builder(inner)
            clamp.set_child(inner)
            scrolled.set_child(clamp)
            page_box.append(scrolled)
            if name != "intro":
                nav_clamp.set_child(nav_slot)
                nav_wrap.append(nav_clamp)
                page_box.append(nav_wrap)
            self.stack.add_named(page_box, name)
        root.append(self.stack)

        # Footer status + progress bar
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.add_css_class("footer-bar")
        footer.set_margin_top(0)
        footer.set_margin_bottom(0)
        f_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        f_inner.set_margin_start(20)
        f_inner.set_margin_end(20)
        f_inner.set_margin_top(9)
        f_inner.set_margin_bottom(9)
        f_inner.set_hexpand(True)
        self.status_lbl = Gtk.Label(label=tr("Ready."), xalign=0)
        self.status_lbl.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        self.status_lbl.set_hexpand(True)
        self.status_lbl.add_css_class("caption")
        f_inner.append(self.status_lbl)
        self.progress = Gtk.ProgressBar()
        self.progress.set_size_request(220, -1)
        self.progress.set_valign(Gtk.Align.CENTER)
        self.progress.set_visible(False)
        f_inner.append(self.progress)
        footer.append(f_inner)
        root.append(footer)

        self._suppress_signals = False
        self._restore_state_into_ui()

    def _section_header(self, parent, step, title, subtitle):
        s_lbl = Gtk.Label(label=step.upper(), xalign=0)
        s_lbl.add_css_class("caption")
        s_lbl.set_markup(f'<span foreground="#14b8a6" weight="bold">{GLib.markup_escape_text(step.upper())}</span>')
        parent.append(s_lbl)
        t_lbl = Gtk.Label(label=title, xalign=0)
        t_lbl.add_css_class("title-1")
        parent.append(t_lbl)
        sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
        sub.add_css_class("dim-label")
        parent.append(sub)

    def _make_log_box(self, parent, height=180, is_guide=False):
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        frame.add_css_class("log-card")
        sw = Gtk.ScrolledWindow()
        sw.set_min_content_height(height)
        sw.set_vexpand(True)
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_cursor_visible(False)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.set_left_margin(12)
        tv.set_right_margin(12)
        tv.set_top_margin(10)
        tv.set_bottom_margin(10)
        tv.add_css_class("guide-view" if is_guide else "log-view")
        sw.set_child(tv)
        frame.append(sw)
        parent.append(frame)
        return tv

    def _show_page(self, name):
        self.stack.set_visible_child_name(name)
        self.current_page = name
        order = [k for k, _ in STEPS]
        cur = order.index(name) if name in order else -1
        for i, key in enumerate(order):
            pill, base = self._step_pills[key]
            pill.remove_css_class("step-pill-active")
            pill.remove_css_class("step-pill-done")
            if cur >= 0 and i < cur:
                pill.set_text(f"✓ {base}")
                pill.add_css_class("step-pill-done")
            elif i == cur:
                pill.set_text(base)
                pill.add_css_class("step-pill-active")
            else:
                pill.set_text(base)

    # ------------------------------------------------------------------ Page 0: Intro
    def _page_intro(self, parent):
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        hero.add_css_class("hero-card")
        pic = _rounded_icon_picture(ICON_JPG, 84)
        if pic:
            pic.set_valign(Gtk.Align.CENTER)
            hero.append(pic)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        titles.set_valign(Gtk.Align.CENTER)
        t = Gtk.Label(label=tr("1401 Assistant"), xalign=0)
        t.add_css_class("title-1")
        titles.append(t)
        s = Gtk.Label(label=tr("macOS on the PC you already own — Linux edition"), xalign=0, wrap=True)
        s.add_css_class("dim-label")
        titles.append(s)
        hero.append(titles)
        parent.append(hero)

        desc_group = Adw.PreferencesGroup()
        desc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        desc_box.add_css_class("hero-card")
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
        body = Gtk.Label(label=text, xalign=0, wrap=True)
        desc_box.append(body)
        desc_group.add(desc_box)
        parent.append(desc_group)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        guide_btn = Gtk.Button(label=tr("OpenCore Install Guide (dortania.github.io)"))
        guide_btn.connect("clicked", lambda *_: webbrowser.open("https://dortania.github.io/OpenCore-Install-Guide/"))
        btn_row.append(guide_btn)

        if linux_extras.list_builds(self.builds_dir):
            load_btn = Gtk.Button(label=tr("Load previous build"))
            load_btn.connect("clicked", lambda *_: self._load_latest_build())
            btn_row.append(load_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        btn_row.append(spacer)

        quit_btn = Gtk.Button(label=tr("Quit"))
        quit_btn.connect("clicked", lambda *_: self.close())
        btn_row.append(quit_btn)

        start_btn = Gtk.Button(label=tr("Check this PC  >"))
        start_btn.add_css_class("suggested-action")
        start_btn.add_css_class("pill")
        start_btn.connect("clicked", lambda *_: self._go_check())
        btn_row.append(start_btn)
        parent.append(btn_row)

        credits_lbl = Gtk.Label(
            label=tr("Credits: NullMoth Systems · engine based on OpCore Simplify and Hardware Sniffer "
                     "· OpenCorePkg · ACPICA. This is a PolyForm Noncommercial 1.0.0 project; "
                     "see LICENSE.txt and NOTICE.md."),
            xalign=0, wrap=True)
        credits_lbl.add_css_class("caption")
        credits_lbl.add_css_class("dim-label")
        parent.append(credits_lbl)

    def _go_check(self):
        self._show_page("check")
        self._do_scan()

    # ------------------------------------------------------------------ Page 1: Check
    def _page_check(self, parent):
        self._section_header(
            parent, tr("Step 1 of 5 — Check this PC"), tr("Check this PC"),
            tr("1401 reads this PC's hardware (processor, board, graphics, network, storage) and its ACPI "
               "firmware tables. Scanning takes about a minute. Linux asks for your administrator password "
               "through the system prompt because reading the ACPI tables needs root."))

        self.check_status_lbl = Gtk.Label(label=tr("This PC has not been checked yet."), xalign=0, wrap=True)
        parent.append(self.check_status_lbl)

        hw_group = Adw.PreferencesGroup(title=tr("This PC"))
        hdr_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if linux_extras.list_scans(self.scans_dir):
            prev_btn = Gtk.Button(label=tr("Load previous scan"))
            prev_btn.connect("clicked", lambda *_: self._load_latest_scan())
            hdr_btns.append(prev_btn)
        self.copy_specs_btn = Gtk.Button(label=tr("Copy specs"))
        self.copy_specs_btn.set_sensitive(False)
        self.copy_specs_btn.connect("clicked", lambda *_: self._copy_specs())
        hdr_btns.append(self.copy_specs_btn)
        hw_group.set_header_suffix(hdr_btns)

        self._hw_rows = {}
        for key, label in (
            ("Motherboard", tr("Board")),
            ("Processor", tr("Processor")),
            ("Graphics", tr("Graphics")),
            ("Network", tr("Network")),
            ("Storage", tr("Storage")),
            ("BIOS", "BIOS"),
        ):
            row = Adw.ActionRow(title=label, subtitle="—")
            hw_group.add(row)
            self._hw_rows[key] = row
        parent.append(hw_group)

        self.compat_box = Gtk.FlowBox()
        self.compat_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.compat_box.set_column_spacing(6)
        self.compat_box.set_row_spacing(6)
        parent.append(self.compat_box)

        self.check_log = self._make_log_box(parent, height=150)
        self._set_log_text("check", self.check_log,
                           self._log_buffers_text["check"] or tr("Nothing is sent anywhere. Press Check this PC to start.\n"))

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        back = Gtk.Button(label=tr("< Back"))
        back.connect("clicked", lambda *_: self._show_page("intro"))
        nav.append(back)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav.append(spacer)
        self.check_again_btn = Gtk.Button(label=tr("Check this PC again"))
        self.check_again_btn.connect("clicked", lambda *_: self._do_scan())
        nav.append(self.check_again_btn)
        self.check_continue_btn = Gtk.Button(label=tr("Continue to Build  >"))
        self.check_continue_btn.add_css_class("suggested-action")
        self.check_continue_btn.add_css_class("pill")
        self.check_continue_btn.set_sensitive(False)
        self.check_continue_btn.connect("clicked", lambda *_: self._show_page("build"))
        nav.append(self.check_continue_btn)
        self._cur_nav.append(nav)

    # ------------------------------------------------------------------ Page 2: Build
    def _page_build(self, parent):
        self._section_header(
            parent, tr("Step 2 of 5 — Build the Mac setup"), tr("Build the Mac setup"),
            tr("1401 picks the newest macOS your hardware runs, builds the startup files (OpenCore EFI) for "
               "it, and checks them with OpenCore's own validator. It downloads OpenCore and the needed drivers."))

        opts = Adw.PreferencesGroup(title=tr("Build options"))
        self._mac_choices = self._mac_labels()
        self.mac_row = Adw.ComboRow(title=tr("macOS version:"))
        self.mac_row.set_model(Gtk.StringList.new([lbl for lbl, _ in self._mac_choices]))
        self.mac_row.connect("notify::selected", self._on_mac_changed)
        opts.add(self.mac_row)

        self.legacy_row = Adw.SwitchRow(
            title=tr("Experimental: older macOS releases (Mac OS X 10.7 – macOS 14 Sonoma)"))
        self.legacy_row.set_active(self.opt_legacy)
        self.legacy_row.connect("notify::active", self._on_legacy_toggled)
        opts.add(self.legacy_row)

        self.exp_row = Adw.SwitchRow(
            title=tr("Include experimental drivers (Wi-Fi, AMD RDNA 4 graphics, USB and power fixes)"))
        self.exp_row.set_active(self.opt_exp)
        self.exp_row.connect("notify::active", lambda r, _: setattr(self, "opt_exp", r.get_active()))
        opts.add(self.exp_row)

        self.arm_row = Adw.SwitchRow(
            title=tr("Also set up ARM apps (opt-in): after macOS starts, 1401 offers to finish setting up ARM app support with one click"))
        self.arm_row.set_active(self.opt_arm)
        self.arm_row.connect("notify::active", lambda r, _: setattr(self, "opt_arm", r.get_active()))
        opts.add(self.arm_row)

        self.theme_row = Adw.ComboRow(title=tr("OpenCore theme:"))
        self.theme_row.set_model(Gtk.StringList.new(list(opencore_theme.THEMES)))
        if self.opt_theme in opencore_theme.THEMES:
            self.theme_row.set_selected(opencore_theme.THEMES.index(self.opt_theme))
        self.theme_row.connect("notify::selected", self._on_theme_changed)
        t_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        t_btns.set_valign(Gtk.Align.CENTER)
        prev_t = Gtk.Button(label=tr("Preview"))
        prev_t.connect("clicked", lambda *_: self._preview_theme())
        t_btns.append(prev_t)
        cbg_btn = Gtk.Button(label=tr("Custom bg…"))
        cbg_btn.connect("clicked", lambda *_: self._choose_custom_bg())
        t_btns.append(cbg_btn)
        self.theme_row.add_suffix(t_btns)
        opts.add(self.theme_row)

        self._timeout_values = ["3", "5", "10", "20"]
        self.timeout_row = Adw.ComboRow(title=tr("Timeout (s):"))
        self.timeout_row.set_model(Gtk.StringList.new(self._timeout_values))
        if self.opt_timeout in self._timeout_values:
            self.timeout_row.set_selected(self._timeout_values.index(self.opt_timeout))
        self.timeout_row.connect("notify::selected", lambda r, _: setattr(
            self, "opt_timeout", self._timeout_values[r.get_selected()]))
        opts.add(self.timeout_row)

        self.quiet_row = Adw.SwitchRow(
            title=tr("Quiet boot (remove -v — enable only after macOS already boots stably)"))
        self.quiet_row.set_active(self.opt_quiet_boot)
        self.quiet_row.connect("notify::active", lambda r, _: setattr(self, "opt_quiet_boot", r.get_active()))
        opts.add(self.quiet_row)
        parent.append(opts)

        res_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.build_summary_lbl = Gtk.Label(
            label=tr("No build yet. Choose a macOS version and press Build."), xalign=0, wrap=True)
        self.build_summary_lbl.set_hexpand(True)
        res_box.append(self.build_summary_lbl)
        self.save_zip_btn = Gtk.Button(label=tr("Save EFI as zip…"))
        self.save_zip_btn.set_sensitive(False)
        self.save_zip_btn.connect("clicked", lambda *_: self._save_efi_zip())
        res_box.append(self.save_zip_btn)
        self.open_build_btn = Gtk.Button(label=tr("Open folder"))
        self.open_build_btn.set_sensitive(False)
        self.open_build_btn.connect("clicked", lambda *_: self._open_build_folder())
        res_box.append(self.open_build_btn)
        parent.append(res_box)

        self.build_log = self._make_log_box(parent, height=160)
        self._set_log_text("build", self.build_log,
                           self._log_buffers_text["build"] or tr(
                               "The build downloads OpenCore and kexts once into ~/.cache/1401, "
                               "then creates the EFI in ~/.local/share/1401/builds/.\n"))

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        back = Gtk.Button(label=tr("< Back"))
        back.connect("clicked", lambda *_: self._show_page("check"))
        nav.append(back)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav.append(spacer)
        self.build_btn = Gtk.Button(label=tr("Build"))
        self.build_btn.add_css_class("suggested-action")
        self.build_btn.connect("clicked", lambda *_: self._do_build())
        nav.append(self.build_btn)
        self.build_continue_btn = Gtk.Button(label=tr("Continue to BIOS steps  >"))
        self.build_continue_btn.add_css_class("suggested-action")
        self.build_continue_btn.add_css_class("pill")
        self.build_continue_btn.set_sensitive(False)
        self.build_continue_btn.connect("clicked", lambda *_: self._go_guide())
        nav.append(self.build_continue_btn)
        self._cur_nav.append(nav)

    # ------------------------------------------------------------------ Page 3: Guide
    def _page_guide(self, parent):
        self._section_header(
            parent, tr("Step 3 of 5 — Your BIOS steps"), tr("Your BIOS steps"),
            tr("These BIOS suggestions follow your scan and the startup files 1401 built. Check menu names in "
               "the exact board manual, then take a photo before restarting. Turn TPM/PTT and SGX off only "
               "if a later step explicitly asks for it — 1401 never asks for those."))

        self.guide_tv = self._make_log_box(parent, height=400, is_guide=True)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        back = Gtk.Button(label=tr("< Back"))
        back.connect("clicked", lambda *_: self._show_page("build"))
        nav.append(back)
        html_btn = Gtk.Button(label=tr("Open illustrated guide in browser"))
        html_btn.connect("clicked", lambda *_: self._open_guide_html())
        nav.append(html_btn)
        bios_btn = Gtk.Button(label=tr("Reboot to BIOS"))
        bios_btn.connect("clicked", lambda *_: self._reboot_bios())
        nav.append(bios_btn)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav.append(spacer)
        self.guide_continue_btn = Gtk.Button(label=tr("Continue to the macOS stick  >"))
        self.guide_continue_btn.add_css_class("suggested-action")
        self.guide_continue_btn.add_css_class("pill")
        self.guide_continue_btn.set_sensitive(False)
        self.guide_continue_btn.connect("clicked", lambda *_: self._go_stick())
        nav.append(self.guide_continue_btn)
        self._cur_nav.append(nav)

    # ------------------------------------------------------------------ Page 4: Stick
    def _page_stick(self, parent):
        self._section_header(
            parent, tr("Step 4 of 5 — Create the macOS stick"), tr("Create the macOS stick"),
            tr("Plug in the USB stick that will become the macOS installer. EVERYTHING on it is erased. "
               "1401 downloads macOS from Apple onto the PC first (checking Apple's signed chunklist), then "
               "erases the stick and writes the recovery image, the startup files and the NullMoth NVIDIA "
               "driver (if your graphics card needs it). The stick is unmounted when it finishes."))

        opts = Adw.PreferencesGroup(title=tr("Installer options"))
        self.apple_pill = Gtk.Label(label="")
        self.apple_pill.add_css_class("badge")
        opts.set_header_suffix(self.apple_pill)

        self.full_row = Adw.SwitchRow(
            title=tr("Offline full macOS installer (InstallAssistant.pkg, ~17–19 GB, 32+ GB stick)"),
            subtitle=tr("Installs macOS directly from the stick without downloading 18 GB inside Recovery."))
        self.full_row.set_active(self.opt_full_installer)
        self.full_row.connect("notify::active", self._on_full_toggled)
        full_pick = Gtk.Button(label=tr("Choose .pkg…"))
        full_pick.set_valign(Gtk.Align.CENTER)
        full_pick.connect("clicked", lambda *_: self._choose_full_pkg())
        self.full_row.add_suffix(full_pick)
        opts.add(self.full_row)

        self.local_rec_row = Adw.SwitchRow(
            title=tr("Use a macOS recovery image I downloaded (BaseSystem.dmg + .chunklist):"))
        self.local_rec_row.set_active(self.opt_local_recovery)
        self.local_rec_row.connect("notify::active", lambda r, _: setattr(self, "opt_local_recovery", r.get_active()))
        rec_pick = Gtk.Button(label=tr("Choose folder…"))
        rec_pick.set_valign(Gtk.Align.CENTER)
        rec_pick.connect("clicked", lambda *_: self._choose_recovery_dir())
        self.local_rec_row.add_suffix(rec_pick)
        opts.add(self.local_rec_row)

        self.keep_cache_row = Adw.SwitchRow(
            title=tr("Keep downloaded macOS recovery cache for re-writing sticks"))
        self.keep_cache_row.set_active(self.opt_keep_cache)
        self.keep_cache_row.connect("notify::active", lambda r, _: setattr(self, "opt_keep_cache", r.get_active()))
        opts.add(self.keep_cache_row)

        self.large_row = Adw.SwitchRow(
            title=tr("Allow a USB drive larger than 256 GiB (confirm it is not a backup drive)"))
        self.large_row.set_active(self.opt_allow_large)
        self.large_row.connect("notify::active", self._on_large_toggled)
        opts.add(self.large_row)
        parent.append(opts)

        self.disk_group = Adw.PreferencesGroup(title=tr("Device"))
        refresh_btn = Gtk.Button(label=tr("Refresh USB sticks"))
        refresh_btn.connect("clicked", lambda *_: self._refresh_disks())
        self.disk_group.set_header_suffix(refresh_btn)
        parent.append(self.disk_group)
        self._disk_rows_refs = []

        self.disk_detail_lbl = Gtk.Label(label=tr("Press Refresh to look for USB sticks."), xalign=0, wrap=True)
        self.disk_detail_lbl.add_css_class("caption")
        self.disk_detail_lbl.add_css_class("dim-label")
        parent.append(self.disk_detail_lbl)

        tools_row = Gtk.FlowBox()
        tools_row.set_selection_mode(Gtk.SelectionMode.NONE)
        tools_row.set_column_spacing(6)
        tools_row.set_row_spacing(6)
        tools_row.set_max_children_per_line(8)
        tl = Gtk.Label(label=tr("Tools:"))
        tl.add_css_class("dim-label")
        tools_row.append(tl)
        for text, cb in (
            (tr("Read stick logs"), self._read_stick_logs),
            (tr("Fix from stick logs"), self._rebuild_from_stick_logs),
            (tr("Apply theme to stick"), self._apply_theme_to_stick),
            (tr("Copy EFI to ESP…"), self._copy_efi_to_esp),
            (tr("Disk advisor…"), self._open_disk_advisor),
            (tr("Backups…"), self._open_backups),
        ):
            b = Gtk.Button(label=text)
            b.connect("clicked", lambda _btn, fn=cb: fn())
            tools_row.append(b)
        parent.append(tools_row)

        self.stick_log = self._make_log_box(parent, height=110)
        self._set_log_text("stick", self.stick_log,
                           self._log_buffers_text["stick"] or tr(
                               "Nothing on the stick is changed until you press Erase and create and "
                               "confirm the warning.\n"))

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        back = Gtk.Button(label=tr("< Back"))
        back.connect("clicked", lambda *_: self._show_page("guide"))
        nav.append(back)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav.append(spacer)
        self.erase_btn = Gtk.Button(label=tr("Erase and create"))
        self.erase_btn.add_css_class("destructive-action")
        self.erase_btn.add_css_class("pill")
        self.erase_btn.set_sensitive(False)
        self.erase_btn.connect("clicked", lambda *_: self._do_write())
        nav.append(self.erase_btn)
        self._cur_nav.append(nav)

    # ------------------------------------------------------------------ Page 5: Done
    def _page_done(self, parent):
        sp = Adw.StatusPage()
        sp.set_icon_name("emblem-ok-symbolic")
        sp.set_title(tr("The macOS stick is ready."))
        sp.set_description(tr("The stick is unmounted and safe to remove. Restart the PC and boot from it to install macOS."))
        parent.append(sp)

        self.done_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.done_card.add_css_class("hero-card")
        self.done_name_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.done_name_lbl.add_css_class("title-3")
        self.done_card.append(self.done_name_lbl)
        self.done_steps_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        self.done_card.append(self.done_steps_lbl)
        parent.append(self.done_card)
        self._fill_done()

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        again = Gtk.Button(label=tr("Write another stick"))
        again.connect("clicked", lambda *_: self._go_stick())
        nav.append(again)
        esp_btn = Gtk.Button(label=tr("Copy EFI to ESP…"))
        esp_btn.connect("clicked", lambda *_: self._copy_efi_to_esp())
        nav.append(esp_btn)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav.append(spacer)
        close_btn = Gtk.Button(label=tr("Close"))
        close_btn.add_css_class("suggested-action")
        close_btn.add_css_class("pill")
        close_btn.connect("clicked", lambda *_: self.close())
        nav.append(close_btn)
        self._cur_nav.append(nav)

    # ------------------------------------------------------------------ State & helpers
    def _restore_state_into_ui(self):
        self._update_mac_choices()
        if self.raw_report:
            self._populate_hardware(self.raw_report)
            self.check_status_lbl.set_text(tr("This PC was checked. Continue, or check again."))
            self.check_continue_btn.set_sensitive(True)
            self.copy_specs_btn.set_sensitive(True)
        if self.build_result:
            self._show_build_result()
        if self.guide_steps:
            self.guide_key = None
            self._render_guide()
        if self._apple_reach_state:
            self._show_apple_reach(self._apple_reach_state)
        self._refresh_disks()

    def _on_lang_changed(self, dd, _param):
        if self._suppress_signals:
            return
        new_lang = "ru" if dd.get_selected() == 1 else "en"
        if new_lang == self.language:
            return
        if self._busy:
            self._suppress_signals = True
            dd.set_selected(1 if self.language == "ru" else 0)
            self._suppress_signals = False
            self._toast(tr("Wait for the current task to finish before changing the language."))
            return
        self.language = new_lang
        loc.set_language(new_lang)
        os.environ["A1401_LANG"] = new_lang
        save_settings(language=new_lang)
        page = self.current_page
        self.set_title(trf("1401 {} — macOS on the PC you already own", VERSION))
        self._build_ui()
        self._show_page(page)

    def _set_log_text(self, key, tv, text):
        self._log_buffers_text[key] = text
        buf = tv.get_buffer()
        buf.set_text(text)

    def _append_log(self, tv, text, key=None):
        s = str(text)
        if key:
            self._log_buffers_text[key] = (self._log_buffers_text.get(key, "") + s)[-120000:]
        buf = tv.get_buffer()
        end = buf.get_end_iter()
        buf.insert(end, s if s.endswith("\n") else s + "\n")
        if buf.get_line_count() > 4000:
            buf.delete(buf.get_start_iter(), buf.get_iter_at_line(1000))
        mark = buf.create_mark(None, buf.get_end_iter(), False)
        tv.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)
        buf.delete_mark(mark)

    def _alert(self, heading, body, ok_label="OK", destructive=False, on_confirm=None):
        dlg = Adw.AlertDialog(heading=str(heading), body=str(body))
        if on_confirm:
            dlg.add_response("cancel", tr("Close"))
            dlg.add_response("ok", ok_label)
            dlg.set_response_appearance(
                "ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.connect("response", lambda _d, resp: on_confirm() if resp == "ok" else None)
        else:
            dlg.add_response("ok", ok_label)
            dlg.set_default_response("ok")
        dlg.present(self)

    def _on_close_request(self, _win):
        if not self._busy:
            return False
        self._alert(
            "1401",
            tr("A task is still running. Close the window and stop waiting? "
               "For a stick write, wait until it finishes to avoid leaving it half written."),
            ok_label=tr("Quit"), destructive=True,
            on_confirm=lambda: (setattr(self, "_busy", False), self.close()))
        return True

    # ------------------------------------------------------------------ Queue / worker
    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    key, tv = self._active_log or (None, None)
                    if tv:
                        self._append_log(tv, payload, key=key)
                elif kind == "status":
                    self.status_lbl.set_text(str(payload))
                elif kind == "update":
                    self._show_update_banner(payload)
                elif kind == "apple_reach":
                    self._show_apple_reach(payload)
                elif kind == "progress":
                    pct, text = payload
                    self.progress.set_visible(True)
                    if pct < 0 or pct >= 100:
                        self.progress.pulse()
                        self.status_lbl.set_text(str(text))
                    else:
                        self.progress.set_fraction(max(0.0, min(1.0, pct / 100.0)))
                        self.status_lbl.set_text(f"{text} — {pct}%")
                elif kind == "done":
                    self._finish_task(True, payload)
                elif kind == "error":
                    self._finish_task(False, payload)
        except queue.Empty:
            pass
        if self._busy and self.progress.get_visible() and self._indeterminate:
            self.progress.pulse()
        return True

    _indeterminate = False

    def _start_task(self, label, fn, on_done=None, on_error=None, buttons=(), log=None):
        if self._busy:
            return
        self._busy = True
        self._indeterminate = True
        self._on_done = on_done
        self._on_error = on_error
        self._task_buttons = list(buttons)
        for b in self._task_buttons:
            b.set_sensitive(False)
        self.lang_dd.set_sensitive(False)
        self.status_lbl.set_text(label)
        self.progress.set_visible(True)
        self.progress.pulse()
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
            except BaseException as e:  # noqa: BLE001
                self.q.put(("error", (e, traceback.format_exc())))
            else:
                self.q.put(("done", result))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_task(self, ok, payload):
        self._busy = False
        self._indeterminate = False
        self.progress.set_visible(False)
        self.lang_dd.set_sensitive(True)
        for b in self._task_buttons:
            b.set_sensitive(True)
        self._task_buttons = []
        if ok:
            cb, self._on_done, self._on_error = self._on_done, None, None
            if cb:
                cb(payload)
        else:
            error, tb = payload
            key, tv = self._active_log or (None, None)
            if tv:
                self._append_log(tv, tb, key=key)
            self.status_lbl.set_text(trf("Stopped: {}", error))
            self._on_done = None
            err_cb, self._on_error = self._on_error, None
            if err_cb:
                try:
                    err_cb(error)
                except Exception:  # noqa: BLE001
                    pass
            msg = str(error) if isinstance(error, UsbError) else f"{type(error).__name__}: {error}"
            self._alert("1401", msg)

    # ------------------------------------------------------------------ Actions: Scan
    def _do_scan(self):
        if self._busy:
            return
        self.check_status_lbl.set_text(
            tr("Checking this PC… waiting for administrator authorisation to read the ACPI tables."))
        self._set_log_text("check", self.check_log, tr("Starting hardware scan (lsblk/sysfs/ACPI via sysfs)…\n"))
        scan_dir = _unique_dir(self.scans_dir, "scan")
        self._start_task(
            tr("Checking this PC…"), lambda: linux_usb.scan_to(scan_dir),
            on_done=lambda _res: self._scan_done(scan_dir),
            on_error=lambda e: self.check_status_lbl.set_text(trf("The check failed: {}", e)),
            buttons=[self.check_again_btn, self.check_continue_btn],
            log=("check", self.check_log))

    def _scan_done(self, scan_dir):
        report_path = os.path.join(scan_dir, "Report.json")
        try:
            with open(report_path, encoding="utf-8") as fh:
                rep = json.load(fh)
        except (OSError, ValueError) as e:
            self.check_status_lbl.set_text(trf("The scan finished but Report.json could not be read: {}", e))
            return
        self.scan_dir = scan_dir
        self.report_path = report_path
        self.raw_report = rep
        self.build_dir = None
        self.build_result = None
        self.guide_steps = None
        self.guide_key = None
        self.build_summary_lbl.set_text(tr("No build yet. Choose a macOS version and press Build."))
        self.build_continue_btn.set_sensitive(False)
        self.save_zip_btn.set_sensitive(False)
        self.open_build_btn.set_sensitive(False)
        self.guide_continue_btn.set_sensitive(False)
        self._populate_hardware(rep)
        acpi_dir = os.path.join(scan_dir, "ACPI")
        tables = len(os.listdir(acpi_dir)) if os.path.isdir(acpi_dir) else 0
        self._append_log(self.check_log, trf("OK scan saved to {}\n", scan_dir), key="check")
        self._append_log(self.check_log, trf("OK {} ACPI table(s) saved; Report.json bound by SHA-256 for the build.\n", tables), key="check")
        self.check_status_lbl.set_text(tr("This PC was checked. Continue, or check again."))
        self.check_again_btn.set_sensitive(True)
        self.check_continue_btn.set_sensitive(True)
        self.copy_specs_btn.set_sensitive(True)
        self.status_lbl.set_text(tr("This PC was checked."))

    def _populate_hardware(self, rep):
        mb = rep.get("Motherboard") or {}
        bios = rep.get("BIOS") or {}
        cpu = rep.get("CPU") or {}
        gpus = rep.get("GPU") or {}
        nets = rep.get("Network") or {}
        storage = rep.get("Storage Controllers") or rep.get("Storage") or {}
        board = " · ".join(str(x) for x in (mb.get("Name") or tr("Unknown board"), mb.get("Chipset"), mb.get("Platform")) if x)
        self._hw_rows["Motherboard"].set_subtitle(board)
        self._hw_rows["Processor"].set_subtitle(cpu.get("Processor Name") or tr("Unknown processor"))
        self._hw_rows["Graphics"].set_subtitle(", ".join(gpus.keys()) or tr("Unknown graphics"))
        self._hw_rows["Network"].set_subtitle(", ".join(nets.keys()) or tr("None found"))
        self._hw_rows["Storage"].set_subtitle(", ".join(storage.keys()) or tr("None found"))
        bios_bits = []
        if bios.get("Version"):
            bios_bits.append("BIOS " + str(bios["Version"]))
        if bios.get("Firmware Type"):
            bios_bits.append(str(bios["Firmware Type"]))
        if bios.get("Secure Boot"):
            bios_bits.append("Secure Boot " + str(bios["Secure Boot"]))
        if bios.get("Above 4G Decoding"):
            bios_bits.append("Above 4G " + str(bios["Above 4G Decoding"]))
        self._hw_rows["BIOS"].set_subtitle(" · ".join(bios_bits) or tr("Unknown"))

        _clear_box(self.compat_box)
        data = linux_extras.assess_hardware(rep)
        score = data["score"]
        sc = Gtk.Label(label=trf("Readiness: {}%", score))
        sc.add_css_class("badge")
        sc.add_css_class("badge-ok" if score >= 80 else ("badge-warn" if score >= 55 else "badge-bad"))
        self.compat_box.append(sc)
        for key, status, detail in data["items"]:
            lbl = Gtk.Label(label=f"● {key}: {detail}")
            lbl.add_css_class("badge")
            lbl.add_css_class(f"badge-{status}" if status in ("ok", "warn", "bad") else "badge-warn")
            self.compat_box.append(lbl)

    # ------------------------------------------------------------------ Actions: Build
    def _mac_labels(self):
        choices = [(tr("Automatic (newest supported)"), ""), ("macOS 26 Tahoe", "25"), ("macOS 15 Sequoia", "24")]
        if self.opt_legacy:
            suffix = tr("(experimental)")
            choices += [(f"{legacy.NAME[k]} {suffix}", str(k)) for k in sorted(legacy.NAME, reverse=True)]
        return choices

    def _update_mac_choices(self):
        self._suppress_signals = True
        self._mac_choices = self._mac_labels()
        self.mac_row.set_model(Gtk.StringList.new([lbl for lbl, _ in self._mac_choices]))
        idx = next((i for i, (_, c) in enumerate(self._mac_choices) if c == self.opt_mac_code), 0)
        self.mac_row.set_selected(idx)
        self._suppress_signals = False

    def _on_mac_changed(self, row, _param):
        if self._suppress_signals:
            return
        idx = row.get_selected()
        if 0 <= idx < len(self._mac_choices):
            self.opt_mac_code = self._mac_choices[idx][1]

    def _on_legacy_toggled(self, row, _param):
        if self._suppress_signals:
            return
        self.opt_legacy = row.get_active()
        self._update_mac_choices()

    def _on_theme_changed(self, row, _param):
        if self._suppress_signals:
            return
        idx = row.get_selected()
        if 0 <= idx < len(opencore_theme.THEMES):
            self.opt_theme = opencore_theme.THEMES[idx]

    def _macos_name(self, version):
        try:
            darwin = int(str(version).split(".")[0])
        except (TypeError, ValueError):
            return str(version)
        return guide.macos_name(darwin) or engine.MACOS_NAMES.get(str(darwin), f"Darwin {darwin}")

    def _do_build(self, boot_logs=None):
        if self._busy:
            return
        if not self.report_path or not os.path.isfile(self.report_path):
            self._alert("1401", tr("Run Check this PC first."))
            return
        macos = self.opt_mac_code
        if macos and int(macos) < 24 and not self.opt_legacy:
            self._alert("1401", tr("Older macOS releases are experimental. Turn on the experimental older releases checkbox to build one."))
            return
        build_dir = _unique_dir(self.builds_dir, "build")
        try:
            p_timeout = int(self.opt_timeout)
        except (TypeError, ValueError):
            p_timeout = 10
        policy = engine.Policy(
            macos=macos, legacy=self.opt_legacy, experimental_drivers=self.opt_exp,
            boot_logs=list(boot_logs or []), oc_theme=self.opt_theme,
            picker_timeout=p_timeout, quiet_boot=self.opt_quiet_boot)
        self.build_continue_btn.set_sensitive(False)
        self.build_summary_lbl.set_text(tr("Building the startup files for this PC…"))
        self._set_log_text("build", self.build_log, tr("Building the startup files for this PC…\n"))
        acpi_dir = os.path.join(self.scan_dir, "ACPI")
        report_path = self.report_path

        def work():
            res = engine.build(report_path, acpi_dir, build_dir, policy, echo=False, download=True)
            if getattr(res, "transcript", None):
                print(res.transcript)
            if not res.ok:
                raise RuntimeError(res.error or tr("The engine stopped without a result."))
            return res

        self._start_task(
            tr("Building the startup files for this PC…"), work,
            on_done=lambda res: self._build_done(build_dir, res),
            on_error=lambda e: self.build_summary_lbl.set_text(trf("The build stopped: {}", e)),
            buttons=[self.build_btn, self.build_continue_btn, self.save_zip_btn, self.open_build_btn],
            log=("build", self.build_log))

    def _show_build_result(self):
        res = self.build_result
        if not res:
            return
        name = self._macos_name(res.macos_version)
        self.build_summary_lbl.set_text(
            trf("Ready: {} · SMBIOS {} · OpenCore validation passed · {} kexts",
                name, res.smbios, len(res.kexts)))
        self.build_btn.set_sensitive(True)
        self.build_continue_btn.set_sensitive(True)
        self.save_zip_btn.set_sensitive(True)
        self.open_build_btn.set_sensitive(True)

    def _build_done(self, build_dir, res):
        self.build_dir = build_dir
        self.build_result = res
        self.guide_steps = None
        self.guide_key = None
        self._show_build_result()
        self._append_log(self.build_log, f"\nOK {self.build_summary_lbl.get_text()}\n", key="build")
        if getattr(res, "notices", None):
            self._append_log(self.build_log, "\n" + tr("Notes:") + "\n" + "\n".join(f"  - {n}" for n in res.notices) + "\n", key="build")
        self.status_lbl.set_text(trf("Built the EFI for {}.", self._macos_name(res.macos_version)))

    def _save_efi_zip(self):
        if not self.build_dir or not os.path.isdir(os.path.join(self.build_dir, "EFI")):
            self._alert("1401", tr("Build the Mac setup first."))
            return
        name = self._macos_name(self.build_result.macos_version) if self.build_result else "macOS"
        dlg = Gtk.FileDialog(title=tr("Save EFI as zip"))
        dlg.set_initial_name("1401-EFI-" + name.replace(" ", "-") + ".zip")

        def done(d, result):
            try:
                f = d.save_finish(result)
                dest = f.get_path()
                if dest:
                    res = efi_export.export(self.build_dir, dest)
                    self._toast(trf("Saved the EFI folder as {} ({} files).", res["zip"], res["files"]))
            except GLib.Error:
                pass
            except Exception as e:  # noqa: BLE001
                self._alert("1401", trf("The zip was not saved: {}: {}", type(e).__name__, e))

        dlg.save(self, None, done)

    # ------------------------------------------------------------------ Actions: Guide
    def _render_guide(self):
        if not self.build_result or not self.build_dir:
            return
        if self.guide_key != (self.build_dir, loc.language()):
            try:
                rep, cfg = guide.load(self.report_path, os.path.join(self.build_dir, "EFI", "OC", "config.plist"))
                macos_name = self._macos_name(self.build_result.macos_version)
                steps = guide.build_guide(rep, cfg, macos=macos_name,
                                          disabled_devices=getattr(self.build_result, "disabled_devices", None),
                                          linux=True)
                self.guide_steps = (rep, cfg, steps, macos_name)
                text = guide.render_text(steps)
                self.guide_key = (self.build_dir, loc.language())
            except Exception as e:  # noqa: BLE001
                self.guide_steps = None
                text = trf("The install guide could not be generated ({}: {}).\n\n"
                           "The EFI itself passed validation. You can still continue and write the macOS stick; use the "
                           "OpenCore Install Guide at dortania.github.io for the BIOS steps of your board.",
                           type(e).__name__, e)
            self.guide_tv.get_buffer().set_text(text)
        self.guide_continue_btn.set_sensitive(True)

    def _go_guide(self):
        if not self.build_result or not self.build_dir:
            return
        self._render_guide()
        self._show_page("guide")

    def _open_guide_html(self):
        if not self.guide_steps:
            self._alert("1401", tr("No illustrated guide is available for this build."))
            return
        rep, _cfg, steps, macos_name = self.guide_steps
        try:
            page = guide.render_html(rep, steps, macos=macos_name)
            path = os.path.join(self.build_dir, "guide.html")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(page)
            webbrowser.open("file://" + path)
        except Exception as e:  # noqa: BLE001
            self._alert("1401", trf("Could not open the guide: {}: {}", type(e).__name__, e))

    def _reboot_bios(self):
        def do_it():
            try:
                linux_extras.reboot_to_firmware()
            except Exception as e:  # noqa: BLE001
                self._alert("1401", trf("Could not reboot to BIOS: {}", e))

        self._alert(tr("Reboot to BIOS"),
                    tr("Restart the PC directly into BIOS/UEFI setup now? Save all open work first."),
                    ok_label=tr("Reboot to BIOS"), destructive=True, on_confirm=do_it)

    # ------------------------------------------------------------------ Actions: Stick
    def _on_full_toggled(self, row, _param):
        if self._suppress_signals:
            return
        self.opt_full_installer = row.get_active()
        self._refresh_disks()

    def _on_large_toggled(self, row, _param):
        if self._suppress_signals:
            return
        self.opt_allow_large = row.get_active()
        self._refresh_disks()

    def _choose_recovery_dir(self):
        dlg = Gtk.FileDialog(title=tr("Folder with BaseSystem.dmg and BaseSystem.chunklist"))

        def done(d, result):
            try:
                f = d.select_folder_finish(result)
                p = f.get_path()
                if p:
                    self.opt_local_recovery_dir = p
                    self.opt_local_recovery = True
                    self.local_rec_row.set_active(True)
                    self.local_rec_row.set_subtitle(p)
            except GLib.Error:
                pass

        dlg.select_folder(self, None, done)

    def _choose_full_pkg(self):
        dlg = Gtk.FileDialog(title=tr("Choose InstallAssistant.pkg"))

        def done(d, result):
            try:
                f = d.open_finish(result)
                p = f.get_path()
                if p:
                    self.opt_full_pkg_path = p
                    self.opt_full_installer = True
                    self.full_row.set_active(True)
                    self.full_row.set_subtitle(p)
            except GLib.Error:
                pass

        dlg.open(self, None, done)

    def _go_stick(self):
        self._show_page("stick")
        self._refresh_disks()
        self._check_apple_reach()

    def _refresh_disks(self):
        for r in getattr(self, "_disk_rows_refs", []):
            self.disk_group.remove(r)
        self._disk_rows_refs = []
        try:
            disks = [d for d in linux_usb.list_disks() if d.get("BusType") == "USB"]
        except Exception as e:  # noqa: BLE001
            self.disk_detail_lbl.set_text(trf("Could not list disks: {}", e))
            self.erase_btn.set_sensitive(False)
            return
        self.disks = disks
        if not disks:
            self.disk_detail_lbl.set_text(tr("No USB stick found. Plug in a stick of 4 GB or more (not the disk Linux runs from) and press Refresh USB sticks."))
            self.erase_btn.set_sensitive(False)
            return
        first_check = None
        selected_ok = False
        for d in disks:
            ok, why = linux_usb.eligible(d, self.opt_allow_large)
            if ok and self.opt_full_installer and int(d.get("Size") or 0) < fullinstaller.MIN_STICK:
                ok = False
                why = [tr("Offline full installer needs a 32 GB+ USB stick.")]
            mounts = d.get("Mountpoints") or []
            dev = d.get("Device") or "?"
            size_gb = (d.get("Size") or 0) / GiB
            sub = f"{dev} · {size_gb:.1f} GiB · " + (
                trf("Ready (mounted at {}; will be unmounted)", ", ".join(mounts)) if (ok and mounts)
                else (tr("Ready") if ok else "; ".join(why)))
            row = Adw.ActionRow(title=d.get("FriendlyName") or tr("USB disk"), subtitle=sub)
            chk = Gtk.CheckButton()
            chk.set_valign(Gtk.Align.CENTER)
            if first_check is None:
                first_check = chk
            else:
                chk.set_group(first_check)
            chk.connect("toggled", lambda c, dev_path=dev: self._on_disk_toggled(c, dev_path))
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            self.disk_group.add(row)
            self._disk_rows_refs.append(row)
            if self.selected_device == dev or (self.selected_device is None and ok and not selected_ok):
                self.selected_device = dev
                chk.set_active(True)
                selected_ok = ok
        self._update_disk_detail()

    def _on_disk_toggled(self, chk, dev):
        if chk.get_active():
            self.selected_device = dev
            self._update_disk_detail()

    def _selected_disk(self):
        return next((d for d in self.disks if d.get("Device") == self.selected_device), None)

    def _update_disk_detail(self):
        d = self._selected_disk()
        if not d:
            self.erase_btn.set_sensitive(False)
            return
        ok, why = linux_usb.eligible(d, self.opt_allow_large)
        if ok and self.opt_full_installer and int(d.get("Size") or 0) < fullinstaller.MIN_STICK:
            ok = False
            why = [tr("Offline full installer needs a 32 GB+ USB stick.")]
        text = f"{d.get('Device')} · {d.get('FriendlyName')} · {(d.get('Size') or 0) / GiB:.1f} GiB"
        if ok:
            text += " — " + tr("ready to write.")
        else:
            text += " — " + tr("cannot use: ") + "; ".join(why)
        self.disk_detail_lbl.set_text(text)
        self.erase_btn.set_sensitive(ok and not self._busy)

    def _do_write(self):
        if self._busy:
            return
        if not self.build_dir or not self.build_result:
            self._alert("1401", tr("Build the Mac setup first."))
            return
        disk = self._selected_disk()
        if not disk:
            self._alert("1401", tr("Pick a USB stick first."))
            return
        size = (disk.get("Size") or 0) / GiB
        full_mode = self.opt_full_installer
        if full_mode and int(disk.get("Size") or 0) < fullinstaller.MIN_STICK:
            self._alert("1401", tr("Offline full installer needs a 32 GB+ USB stick."))
            return

        def confirmed():
            darwin = linux_writer.darwin_major(self.build_result.macos_version)
            recovery_dir = self.opt_local_recovery_dir if self.opt_local_recovery else None
            pkg_override = self.opt_full_pkg_path if (full_mode and self.opt_full_pkg_path) else None
            build_dir = self.build_dir
            report_path = self.report_path
            arm_apps = self.opt_arm
            allow_large = self.opt_allow_large
            keep_cache = self.opt_keep_cache
            cache_root = self.recovery_cache
            self._speed.reset()
            self._last_progress_label = ""
            self._set_log_text("stick", self.stick_log,
                               trf("Preparing {} ({}, {:.1f} GiB)…\n", disk.get("Device"), disk.get("FriendlyName"), size))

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

            self._start_task(
                tr("Writing the macOS installer stick…"), work,
                on_done=self._write_done,
                on_error=lambda _e: self._refresh_disks(),
                buttons=[self.erase_btn], log=("stick", self.stick_log))

        self._alert(
            tr("1401 - erase this stick?"),
            trf("Erase {} — {} ({:.1f} GiB)\nand make it the macOS installer?\n\nEverything on it will be lost.",
                disk.get("Device"), disk.get("FriendlyName"), size),
            ok_label=tr("Erase and create"), destructive=True, on_confirm=confirmed)

    def _write_progress(self, done, total, label=""):
        if not total or total <= 0:
            self._indeterminate = True
            self._speed.reset()
            self._last_progress_label = label
            self.q.put(("progress", (-1, tr(label) if label else tr("verifying and finishing the stick…"))))
            return
        self._indeterminate = False
        if label != self._last_progress_label:
            self._speed.reset()
            self._last_progress_label = label
        pct = int(done * 100 / total)
        if pct >= 100:
            self._indeterminate = True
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

    def _write_done(self, res):
        self.write_result = res
        self._fill_done()
        self.status_lbl.set_text(tr("The macOS stick is ready."))
        self._show_page("done")

    def _fill_done(self):
        res = self.write_result or {}
        name = self._macos_name(self.build_result.macos_version) if self.build_result else "macOS"
        detail = res.get("stick") or ""
        self.done_name_lbl.set_text(
            trf("{} installer written to {}", name, detail) if detail else trf("{} installer ready", name))
        if res.get("full_installer"):
            extra = (
                "\n\n" + tr("Offline full installer (NMINSTALL) is included! In Recovery > Utilities > Terminal run:") + "\n"
                + f"  {fullinstaller.MOUNT_LINE}\n"
                + f'  bash /Volumes/{fullinstaller.LABEL}/{fullinstaller.SCRIPT_NAME} "Macintosh HD"'
            )
        else:
            extra = ""
        steps = tr(
            "1. Restart and open your board's boot menu (the key is in your BIOS steps), then choose the stick.\n\n"
            "2. In the 1401 boot menu choose \"Install macOS\" and follow Apple's installer. The screen can stay still "
            "for up to two minutes while macOS is read from the stick: do not restart.\n\n"
            "3. When macOS is running, open the NullMoth folder on the stick and run install-all.command (or 1401.app) "
            "to install the NVIDIA driver, copy EFI to the internal disk, and optionally enable quiet boot."
        ) + extra
        self.done_steps_lbl.set_text(steps)

    # ------------------------------------------------------------------ Extras
    def _start_update_check(self):
        def check():
            info = linux_extras.check_latest_release(VERSION)
            if info:
                self.q.put(("update", info))
        threading.Thread(target=check, daemon=True).start()

    def _show_update_banner(self, info):
        self._update_info = info
        self.update_banner.set_title(trf("Update: {}", info["tag"]))
        self.update_banner.set_revealed(True)

    def _open_update_url(self, _banner):
        if self._update_info and self._update_info.get("url"):
            webbrowser.open(self._update_info["url"])

    def _check_apple_reach(self):
        if not self.build_result:
            return
        try:
            darwin = linux_writer.darwin_major(self.build_result.macos_version)
        except Exception:  # noqa: BLE001
            return
        self.apple_pill.set_text("● " + tr("Checking Apple…"))
        threading.Thread(target=lambda: self.q.put(("apple_reach", apple_reach.check(darwin))), daemon=True).start()

    def _show_apple_reach(self, res):
        self._apple_reach_state = res
        self.apple_pill.remove_css_class("badge-ok")
        self.apple_pill.remove_css_class("badge-warn")
        if (res or {}).get("state") == "ok":
            self.apple_pill.set_text("● " + tr("Apple reachable"))
            self.apple_pill.add_css_class("badge-ok")
        else:
            self.apple_pill.set_text("● " + tr("Apple slow/blocked"))
            self.apple_pill.add_css_class("badge-warn")

    def _load_latest_scan(self):
        scans = linux_extras.list_scans(self.scans_dir)
        if not scans:
            self._toast(tr("No previous scan found."))
            return
        self._scan_done(scans[0]["dir"])

    def _load_latest_build(self):
        builds = linux_extras.list_builds(self.builds_dir)
        if not builds:
            self._toast(tr("No previous build found."))
            return
        try:
            res, scan_dir, report_path = linux_extras.load_saved_build(builds[0]["dir"], self.scans_dir)
        except Exception as e:  # noqa: BLE001
            self._alert("1401", str(e))
            return
        if report_path and os.path.isfile(report_path):
            try:
                with open(report_path, encoding="utf-8") as fh:
                    self.raw_report = json.load(fh)
                self.scan_dir = scan_dir
                self.report_path = report_path
                self._populate_hardware(self.raw_report)
                self.check_status_lbl.set_text(tr("This PC was checked. Continue, or check again."))
                self.check_continue_btn.set_sensitive(True)
                self.copy_specs_btn.set_sensitive(True)
            except (OSError, ValueError):
                pass
        self._build_done(builds[0]["dir"], res)
        self._show_page("build")

    def _copy_specs(self):
        if not self.raw_report:
            return
        m_name = self._macos_name(self.build_result.macos_version) if self.build_result else ""
        text = linux_extras.format_hardware_summary(self.raw_report, self.build_result, m_name)
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)
        self._toast(tr("Hardware summary copied to clipboard."))

    def _open_build_folder(self):
        if not self.build_dir or not linux_extras.open_folder(self.build_dir):
            self._alert("1401", tr("Build the Mac setup first."))

    def _preview_theme(self):
        theme = self.opt_theme
        if theme == "Builtin":
            self._alert("1401", tr("Builtin is OpenCore's classic text boot menu (no background image)."))
            return
        png = opencore_theme.extract_background_png(theme)
        if not png:
            self._alert("1401", tr("GoldenGate uses OpenCore's default OcBinaryData theme icons."))
            return
        try:
            tmp_png = os.path.join(self.data, "preview-bg.png")
            with open(tmp_png, "wb") as fh:
                fh.write(png)
            win = Adw.Window(title=f"OpenCore Theme — {theme}", transient_for=self, modal=True)
            win.set_default_size(820, 490)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_margin_start(12)
            box.set_margin_end(12)
            box.set_margin_top(12)
            box.set_margin_bottom(12)
            pic = Gtk.Picture.new_for_filename(tmp_png)
            pic.set_vexpand(True)
            pic.set_can_shrink(True)
            box.append(pic)
            btn = Gtk.Button(label=tr("Close"))
            btn.set_halign(Gtk.Align.END)
            btn.connect("clicked", lambda *_: win.close())
            box.append(btn)
            win.set_content(box)
            win.present()
        except Exception as e:  # noqa: BLE001
            self._alert("1401", str(e))

    def _choose_custom_bg(self):
        dlg = Gtk.FileDialog(title=tr("Choose OpenCore background image"))

        def done(d, result):
            try:
                f = d.open_finish(result)
                p = f.get_path()
                if p:
                    opencore_theme.build_custom_background(p, opencore_theme.custom_bg_path())
                    self.opt_theme = "NullMothDark"
                    self.theme_row.set_selected(0)
                    self._toast(tr("Custom OpenCore background saved."))
                    self._preview_theme()
            except GLib.Error:
                pass
            except Exception as e:  # noqa: BLE001
                self._alert("1401", str(e))

        dlg.open(self, None, done)

    def _with_mounted_1401(self, callback):
        d = self._selected_disk()
        if d:
            for mp in d.get("Mountpoints") or []:
                if os.path.isfile(os.path.join(mp, "EFI", "OC", "config.plist")):
                    callback(mp)
                    return
        for disk in self.disks:
            for mp in disk.get("Mountpoints") or []:
                if os.path.isfile(os.path.join(mp, "EFI", "OC", "config.plist")):
                    callback(mp)
                    return
        dlg = Gtk.FileDialog(title=tr("Select mounted 1401 USB stick folder"))

        def done(dialog, result):
            try:
                f = dialog.select_folder_finish(result)
                p = f.get_path()
                if p:
                    callback(p)
            except GLib.Error:
                pass

        dlg.select_folder(self, None, done)

    def _read_stick_logs(self):
        def run(mp):
            data = linux_extras.read_stick_logs(mp)
            if not data["files"]:
                self._append_log(self.stick_log, trf("No opencore-*.txt or panic logs found in {}\n", mp), key="stick")
                return
            self._append_log(self.stick_log, trf("OK found {} log file(s) in {}\n", len(data["files"]), mp), key="stick")
            if data["highlights"]:
                self._append_log(self.stick_log, tr("Key lines:") + "\n" + "\n".join("  " + x for x in data["highlights"]) + "\n", key="stick")
            self._append_log(self.stick_log, data["text"][-6000:] + "\n", key="stick")

        self._with_mounted_1401(run)

    def _rebuild_from_stick_logs(self):
        if not self.report_path or not os.path.isfile(self.report_path):
            self._alert("1401", tr("Run Check this PC first."))
            return

        def run(mp):
            logs = linux_extras.find_boot_logs(mp)
            if not logs:
                self._alert("1401", trf("No opencore-*.txt or panic logs found in {}\n", mp))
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
                self._alert("1401", tr("Could not copy boot logs from the stick."))
                return
            self._show_page("build")
            self.build_summary_lbl.set_text(trf("Rebuilding EFI with {} boot log(s)…", len(copied)))
            self._do_build(boot_logs=copied)

        self._with_mounted_1401(run)

    def _apply_theme_to_stick(self):
        def run(mp):
            try:
                t_val = int(self.opt_timeout)
            except (TypeError, ValueError):
                t_val = 10
            try:
                res = opencore_theme.apply_to_existing(
                    mp, theme=self.opt_theme, timeout=t_val, quiet_boot=self.opt_quiet_boot,
                    backup_dir=os.path.join(self.data, "backups"))
            except Exception as e:  # noqa: BLE001
                self._alert("1401", str(e))
                return
            if res["ok"]:
                self._append_log(self.stick_log, trf("OK applied theme {} to {} (backup saved, ocvalidate passed)\n", self.opt_theme, mp), key="stick")
                self._toast(trf("Applied theme {} to stick.", self.opt_theme))
            else:
                self._append_log(self.stick_log, trf("WARN theme validation failed; original config.plist restored: {}\n", res.get("validation") or ""), key="stick")
                self._alert("1401", tr("ocvalidate failed; original config.plist was restored."))

        self._with_mounted_1401(run)

    def _copy_efi_to_esp(self):
        efi_src = os.path.join(self.build_dir, "EFI") if self.build_dir else ""
        if not efi_src or not os.path.isfile(os.path.join(efi_src, "OC", "config.plist")):
            self._alert("1401", tr("Build the Mac setup first."))
            return
        esps = linux_usb.list_esp_partitions()
        if not esps:
            self._alert("1401", tr("No FAT32 EFI System Partition found."))
            return
        win = Adw.Window(title=tr("Copy EFI to internal ESP"), transient_for=self, modal=True)
        win.set_default_size(560, 320)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        info = Gtk.Label(
            label=tr("Pick the target EFI System Partition. Existing EFI/ will be backed up first; "
                     "Windows/Linux bootloaders are kept untouched."), xalign=0, wrap=True)
        box.append(info)
        labels = [f"{e['Device']} ({e['Size'] / (1 << 20):.0f} MiB)" +
                  (f" · {', '.join(e['Mountpoints'])}" if e["Mountpoints"] else "") for e in esps]
        grp = Adw.PreferencesGroup()
        dd = Adw.ComboRow(title="ESP", model=Gtk.StringList.new(labels))
        grp.add(dd)
        sw = Adw.SwitchRow(title=tr("Also copy EFI/BOOT/BOOTx64.efi (only if you want OpenCore as fallback)"))
        grp.add(sw)
        uefi_sw = Adw.SwitchRow(
            title=tr("Register OpenCore in UEFI boot menu (efibootmgr)"),
            subtitle=tr("Adds an OpenCore entry to your motherboard NVRAM without deleting Linux/Windows entries."))
        uefi_sw.set_active(os.path.isdir("/sys/firmware/efi"))
        grp.add(uefi_sw)
        box.append(grp)
        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cancel = Gtk.Button(label=tr("Close"))
        cancel.connect("clicked", lambda *_: win.close())
        btns.append(cancel)
        sp = Gtk.Box()
        sp.set_hexpand(True)
        btns.append(sp)
        go = Gtk.Button(label=tr("Copy EFI to ESP…"))
        go.add_css_class("suggested-action")

        def do_copy(*_):
            target = esps[dd.get_selected()]["Device"]
            replace_boot = sw.get_active()
            reg_uefi = uefi_sw.get_active()
            win.close()

            def confirmed():
                backup_dir = os.path.join(self.data, "esp-backups")

                def after_copy(res):
                    self._append_log(self.stick_log, trf("OK copied EFI/OC to {} (backup: {})\n",
                                                         res.get("partition"), res.get("backup") or "none"), key="stick")
                    uefi = res.get("uefi") or {}
                    if uefi.get("note"):
                        self._append_log(self.stick_log, f"UEFI: {uefi['note']}\n", key="stick")
                    self._toast(trf("Copied EFI/OC to {}.", res.get("partition")))

                self._start_task(
                    tr("Copying EFI to internal ESP…"),
                    lambda: linux_usb.install_esp(target, efi_src, backup_dir,
                                                  replace_boot=replace_boot, register_uefi=reg_uefi),
                    on_done=after_copy,
                    log=("stick", self.stick_log))

            self._alert(
                tr("Copy EFI to ESP…"),
                trf("Copy EFI/OC to {}?\n\nA full backup of the existing EFI/ folder will be saved in ~/.local/share/1401/esp-backups/.", target),
                ok_label=tr("Copy EFI to ESP…"), destructive=True, on_confirm=confirmed)

        go.connect("clicked", do_copy)
        btns.append(go)
        box.append(btns)
        win.set_content(box)
        win.present()

    def _open_disk_advisor(self):
        try:
            info = linux_extras.analyze_dualboot_disk()
        except Exception as e:  # noqa: BLE001
            self._alert("1401", str(e))
            return
        win = Adw.Window(title=tr("Dual-Boot Disk Advisor"), transient_for=self, modal=True)
        win.set_default_size(640, 440)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.set_margin_top(18)
        box.set_margin_bottom(18)

        grp = Adw.PreferencesGroup(title=tr("Current disks"))
        dev_line = f"{info['root_device'] or '/'} · {info['root_fs']}" + (f" · {info['root_model']}" if info["root_model"] else "")
        grp.add(Adw.ActionRow(
            title=tr("Linux root disk"),
            subtitle=f"{dev_line} — {info['total_gib']:.1f} GiB total, {info['used_gib']:.1f} GiB used, {info['free_gib']:.1f} GiB free"))
        esp = info.get("esp")
        if esp:
            esp_status = "OK" if esp["ok"] else tr("Low free space")
            grp.add(Adw.ActionRow(
                title=f"EFI ({esp['path']})",
                subtitle=f"{esp['device'] or '?'} — {esp['free_mib']} MiB / {esp['total_mib']} MiB ({esp_status})"))
        box.append(grp)

        rec = info["recommended_macos_gb"]
        if rec > 0:
            rec_text = trf(
                "Recommended for macOS: {} GB (max safe: {} GB). Linux will keep ~{} GB total (~{} GB free).",
                rec, info["max_safe_macos_gb"], info["linux_after_gb"], info["linux_free_after_gb"])
        else:
            rec_text = tr("Not enough free space to shrink safely (keep at least 25 GiB free on Linux). Move large files to another drive first.")
        rec_lbl = Gtk.Label(label=rec_text, xalign=0, wrap=True)
        rec_lbl.add_css_class("heading")
        box.append(rec_lbl)

        cmds_text = "\n".join(info["commands"])
        if cmds_text:
            tv = self._make_log_box(box, height=130)
            self._set_log_text("__advisor", tv, cmds_text)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if cmds_text:
            copy_btn = Gtk.Button(label=tr("Copy commands"))
            copy_btn.connect("clicked", lambda *_: (
                self.get_clipboard().set(cmds_text),
                self._toast(tr("Commands copied to clipboard."))))
            btns.append(copy_btn)
        sp = Gtk.Box()
        sp.set_hexpand(True)
        btns.append(sp)
        close = Gtk.Button(label=tr("Close"))
        close.connect("clicked", lambda *_: win.close())
        btns.append(close)
        box.append(btns)
        win.set_content(box)
        win.present()

    def _open_backups(self):
        items = linux_extras.list_backups(self.data)
        win = Adw.Window(title=tr("Saved backups"), transient_for=self, modal=True)
        win.set_default_size(560, 340)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_start(18)
        box.set_margin_end(18)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        if not items:
            box.append(Gtk.Label(label=tr("No backups saved yet."), xalign=0))
        else:
            sw = Gtk.ScrolledWindow()
            sw.set_vexpand(True)
            grp = Adw.PreferencesGroup()
            for it in items:
                grp.add(Adw.ActionRow(title=it["name"], subtitle=it["kind"]))
            sw.set_child(grp)
            box.append(sw)
        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        open_b = Gtk.Button(label=tr("Open backups folder"))
        open_b.connect("clicked", lambda *_: linux_extras.open_folder(os.path.join(self.data, "backups")))
        btns.append(open_b)
        sp = Gtk.Box()
        sp.set_hexpand(True)
        btns.append(sp)
        cl = Gtk.Button(label=tr("Close"))
        cl.connect("clicked", lambda *_: win.close())
        btns.append(cl)
        box.append(btns)
        win.set_content(box)
        win.present()


class Gtk1401App(Adw.Application):
    def __init__(self):
        super().__init__(application_id="org.nullmoth.a1401", flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_startup(self):
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        provider = Gtk.CssProvider()
        provider.load_from_data(CUSTOM_CSS)
        display = Gdk.Display.get_default()
        if display:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        win = self.props.active_window
        if not win:
            win = Gtk1401Window(self)
        win.present()


def main(argv=None):
    app = Gtk1401App()
    return app.run(argv if argv is not None else [])


if __name__ == "__main__":
    sys.exit(main())
