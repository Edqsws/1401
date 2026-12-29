"""Bundles and applies the custom NullMothDark OpenCanopy boot picker theme."""
import os
import plistlib
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
THEME_NAME = "NullMothDark"
PICKER_VARIANT = r"Custom\NullMothDark"
THEME_DIR = os.path.join(HERE, "themes", THEME_NAME)
THEME_FILES = ("Background.icns", "Selected.icns", "Selector.icns", "BtnFocus.icns")


def apply(build_dir, notices=None):
    """Install Custom\\NullMothDark into build_dir/EFI/OC when OpenCanopy and GoldenGate are present.

    Returns a list of policy-change dicts (empty when skipped because OpenCanopy or OcBinaryData is absent).
    """
    oc_dir = os.path.join(build_dir, "EFI", "OC")
    cfg_path = os.path.join(oc_dir, "config.plist")
    canopy = os.path.join(oc_dir, "Drivers", "OpenCanopy.efi")
    gg_dir = os.path.join(oc_dir, "Resources", "Image", "Acidanthera", "GoldenGate")
    if not (os.path.isfile(cfg_path) and os.path.isfile(canopy) and os.path.isdir(gg_dir) and os.path.isdir(THEME_DIR)):
        return []
    if not all(os.path.isfile(os.path.join(THEME_DIR, name)) for name in THEME_FILES):
        return []

    dst_dir = os.path.join(oc_dir, "Resources", "Image", "Custom", THEME_NAME)
    os.makedirs(dst_dir, exist_ok=True)
    for name in os.listdir(gg_dir):
        src = os.path.join(gg_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(dst_dir, name))
    for name in THEME_FILES:
        shutil.copy2(os.path.join(THEME_DIR, name), os.path.join(dst_dir, name))

    with open(cfg_path, "rb") as fh:
        cfg = plistlib.load(fh)
    boot = cfg.setdefault("Misc", {}).setdefault("Boot", {})
    before_variant = boot.get("PickerVariant")
    before_mode = boot.get("PickerMode")
    boot["PickerMode"] = "External"
    boot["PickerVariant"] = PICKER_VARIANT
    boot["PickerAttributes"] = 17
    if isinstance(boot.get("Timeout"), int) and 0 < boot["Timeout"] < 10:
        boot["Timeout"] = 10

    tmp = cfg_path + ".1401-theme-tmp"
    with open(tmp, "wb") as fh:
        plistlib.dump(cfg, fh)
    os.replace(tmp, cfg_path)
    if notices is not None:
        notices.append("Applied the built-in NullMothDark graphical OpenCanopy boot picker theme.")
    return [{"rule": "opencore-theme-nullmoth-dark",
             "before": f"PickerMode={before_mode}, PickerVariant={before_variant}",
             "after": f"PickerMode=External, PickerVariant={PICKER_VARIANT}",
             "why": "Use the bundled dark teal OpenCanopy theme instead of plain default picker assets"}]
