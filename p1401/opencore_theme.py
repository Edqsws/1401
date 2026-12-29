"""Bundles and applies the custom NullMothDark OpenCanopy boot picker theme and boot-menu tweaks."""
import io
import os
import plistlib
import shutil
import struct
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
THEME_NAME = "NullMothDark"
PICKER_VARIANT = r"Custom\NullMothDark"
THEME_DIR = os.path.join(HERE, "themes", THEME_NAME)
THEME_FILES = ("Background.icns", "Selected.icns", "Selector.icns", "BtnFocus.icns")
THEMES = ("NullMothDark", "GoldenGate", "Builtin")
APPLE_NV_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"


def _update_boot_args(cfg, quiet_boot):
    """Toggle -v (verbose text) in boot-args when explicitly requested."""
    nv = cfg.setdefault("NVRAM", {}).setdefault("Add", {}).setdefault(APPLE_NV_GUID, {})
    raw = str(nv.get("boot-args") or "")
    parts = [p for p in raw.split() if p]
    if quiet_boot:
        new_parts = [p for p in parts if p != "-v"]
    else:
        return False
    if new_parts == parts:
        return False
    nv["boot-args"] = " ".join(new_parts)
    return True


def _apply_oc_dir(oc_dir, notices=None, theme="NullMothDark", timeout=None, quiet_boot=False):
    cfg_path = os.path.join(oc_dir, "config.plist")
    if not os.path.isfile(cfg_path):
        return []
    theme = theme if theme in THEMES else THEME_NAME
    canopy = os.path.join(oc_dir, "Drivers", "OpenCanopy.efi")
    gg_dir = os.path.join(oc_dir, "Resources", "Image", "Acidanthera", "GoldenGate")
    changes = []

    with open(cfg_path, "rb") as fh:
        cfg = plistlib.load(fh)
    boot = cfg.setdefault("Misc", {}).setdefault("Boot", {})
    before_mode = boot.get("PickerMode")
    before_variant = boot.get("PickerVariant")

    if theme == "Builtin":
        if boot.get("PickerMode") != "Builtin":
            boot["PickerMode"] = "Builtin"
            changes.append({"rule": "opencore-theme", "before": f"PickerMode={before_mode}",
                            "after": "PickerMode=Builtin", "why": "User selected Builtin text boot picker"})
    elif theme == "GoldenGate":
        if os.path.isfile(canopy) and os.path.isdir(gg_dir):
            boot["PickerMode"] = "External"
            boot["PickerVariant"] = r"Acidanthera\GoldenGate"
            boot["PickerAttributes"] = 17
            changes.append({"rule": "opencore-theme",
                            "before": f"PickerMode={before_mode}, PickerVariant={before_variant}",
                            "after": r"PickerMode=External, PickerVariant=Acidanthera\GoldenGate",
                            "why": "User selected GoldenGate OpenCanopy theme"})
    else:  # NullMothDark
        if (os.path.isfile(canopy) and os.path.isdir(gg_dir) and os.path.isdir(THEME_DIR)
                and all(os.path.isfile(os.path.join(THEME_DIR, n)) for n in THEME_FILES)):
            dst_dir = os.path.join(oc_dir, "Resources", "Image", "Custom", THEME_NAME)
            os.makedirs(dst_dir, exist_ok=True)
            for name in os.listdir(gg_dir):
                src = os.path.join(gg_dir, name)
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(dst_dir, name))
            for name in THEME_FILES:
                shutil.copy2(os.path.join(THEME_DIR, name), os.path.join(dst_dir, name))
            custom_bg = custom_bg_path()
            if os.path.isfile(custom_bg):
                shutil.copy2(custom_bg, os.path.join(dst_dir, "Background.icns"))
            boot["PickerMode"] = "External"
            boot["PickerVariant"] = PICKER_VARIANT
            boot["PickerAttributes"] = 17
            changes.append({"rule": "opencore-theme-nullmoth-dark",
                            "before": f"PickerMode={before_mode}, PickerVariant={before_variant}",
                            "after": f"PickerMode=External, PickerVariant={PICKER_VARIANT}",
                            "why": "Use the bundled dark teal OpenCanopy theme instead of plain default picker assets"})
            if notices is not None:
                notices.append("Applied the built-in NullMothDark graphical OpenCanopy boot picker theme.")

    if timeout is not None:
        try:
            t_val = int(timeout)
        except (TypeError, ValueError):
            t_val = 0
        if t_val > 0 and boot.get("Timeout") != t_val:
            before_t = boot.get("Timeout")
            boot["Timeout"] = t_val
            changes.append({"rule": "opencore-picker-timeout", "before": str(before_t),
                            "after": str(t_val), "why": "User picker timeout preference"})
    elif theme != "Builtin" and isinstance(boot.get("Timeout"), int) and 0 < boot["Timeout"] < 10:
        boot["Timeout"] = 10

    if quiet_boot and _update_boot_args(cfg, True):
        changes.append({"rule": "opencore-quiet-boot", "before": "-v enabled",
                        "after": "-v removed", "why": "User requested quiet boot without verbose text"})
        if notices is not None:
            notices.append("Quiet boot enabled (-v removed from boot-args).")

    if changes:
        tmp = cfg_path + ".1401-theme-tmp"
        with open(tmp, "wb") as fh:
            plistlib.dump(cfg, fh)
        os.replace(tmp, cfg_path)
    return changes


def apply(build_dir, notices=None, theme="NullMothDark", timeout=None, quiet_boot=False):
    """Install the selected OpenCanopy theme and picker preferences into build_dir/EFI/OC."""
    return _apply_oc_dir(os.path.join(build_dir, "EFI", "OC"), notices=notices,
                         theme=theme, timeout=timeout, quiet_boot=quiet_boot)


def apply_to_existing(stick_root, theme="NullMothDark", timeout=10, quiet_boot=False, backup_dir=None, ocvalidate=None):
    """Apply theme/timeout/quiet_boot to an already-written USB stick (or EFI folder) with backup & validation."""
    oc_dir = os.path.join(stick_root, "EFI", "OC")
    cfg_path = os.path.join(oc_dir, "config.plist")
    if not os.path.isfile(cfg_path):
        raise FileNotFoundError(f"config.plist not found at {cfg_path}")
    backup_path = ""
    if backup_dir:
        os.makedirs(backup_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_path = os.path.join(backup_dir, f"config.plist.usb-{stamp}.bak")
        shutil.copy2(cfg_path, backup_path)
    changes = _apply_oc_dir(oc_dir, theme=theme, timeout=timeout, quiet_boot=quiet_boot)
    ok, output = True, ""
    if ocvalidate is None:
        try:
            from . import validate  # noqa: PLC0415
            ocvalidate = validate.ocvalidate_path()
        except Exception:  # noqa: BLE001
            ocvalidate = None
    if ocvalidate and os.path.isfile(ocvalidate):
        res = subprocess.run([ocvalidate, cfg_path], capture_output=True, text=True, timeout=30)
        ok = (res.returncode == 0)
        output = (res.stdout or res.stderr or "").strip()
        if not ok and backup_path and os.path.isfile(backup_path):
            shutil.copy2(backup_path, cfg_path)
    try:
        os.sync()
    except AttributeError:
        pass
    return {"ok": ok, "changes": changes, "backup": backup_path, "validation": output}


def build_custom_background(image_path, out_icns=None, size=(1920, 1080)):
    """Convert any PNG/JPG wallpaper into an OpenCanopy Background.icns (center-cropped 1920x1080)."""
    from PIL import Image, ImageOps  # noqa: PLC0415
    im = ImageOps.fit(Image.open(image_path).convert("RGBA"), size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    png = buf.getvalue()
    c1 = b"ic07" + struct.pack(">I", 8 + len(png)) + png
    c2 = b"ic13" + struct.pack(">I", 8 + len(png)) + png
    icns_bytes = b"icns" + struct.pack(">I", 8 + len(c1) + len(c2)) + c1 + c2
    if out_icns:
        os.makedirs(os.path.dirname(out_icns), exist_ok=True)
        with open(out_icns, "wb") as fh:
            fh.write(icns_bytes)
    return icns_bytes


def custom_bg_path():
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "1401", "custom-theme", "Background.icns")


def extract_background_png(theme="NullMothDark"):
    """Return PNG bytes of the theme's background image (for GUI preview), or None."""
    custom = custom_bg_path()
    if theme == "NullMothDark" and os.path.isfile(custom):
        icns = custom
    else:
        icns = os.path.join(THEME_DIR, "Background.icns")
    if theme != "NullMothDark" or not os.path.isfile(icns):
        return None
    with open(icns, "rb") as fh:
        data = fh.read()
    off = 8
    while off + 8 <= len(data):
        tag, sz = struct.unpack(">4sI", data[off:off + 8])
        body = data[off + 8:off + sz]
        if tag in (b"ic07", b"ic13") and body[:8] == b"\x89PNG\r\n\x1a\n":
            return body
        off += sz
    return None
