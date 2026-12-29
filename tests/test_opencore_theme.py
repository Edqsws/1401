"""Built-in NullMothDark OpenCanopy theme application."""
import plistlib
import tempfile
import unittest
from pathlib import Path

from p1401 import opencore_theme


class OpenCoreTheme(unittest.TestCase):
    def test_applies_theme_when_opencanopy_and_goldengate_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            oc = root / "EFI" / "OC"
            (oc / "Drivers").mkdir(parents=True)
            (oc / "Drivers" / "OpenCanopy.efi").write_bytes(b"driver")
            gg = oc / "Resources" / "Image" / "Acidanthera" / "GoldenGate"
            gg.mkdir(parents=True)
            (gg / "Windows.icns").write_bytes(b"win-icon")
            (gg / "Background.icns").write_bytes(b"old-bg")
            cfg_path = oc / "config.plist"
            cfg_path.write_bytes(plistlib.dumps({
                "Misc": {"Boot": {"PickerMode": "Builtin", "PickerVariant": "Auto", "Timeout": 5}},
                "UEFI": {"Output": {"UIScale": 0}},
            }))
            notices = []
            changes = opencore_theme.apply(str(root), notices)
            self.assertEqual(len(changes), 1)
            self.assertEqual(changes[0]["rule"], "opencore-theme-nullmoth-dark")
            self.assertTrue(notices)
            dst = oc / "Resources" / "Image" / "Custom" / "NullMothDark"
            self.assertEqual((dst / "Windows.icns").read_bytes(), b"win-icon")
            self.assertNotEqual((dst / "Background.icns").read_bytes(), b"old-bg")
            for name in opencore_theme.THEME_FILES:
                self.assertTrue((dst / name).is_file(), name)
            updated = plistlib.loads(cfg_path.read_bytes())
            self.assertEqual(updated["Misc"]["Boot"]["PickerMode"], "External")
            self.assertEqual(updated["Misc"]["Boot"]["PickerVariant"], r"Custom\NullMothDark")
            self.assertEqual(updated["Misc"]["Boot"]["PickerAttributes"], 17)
            self.assertEqual(updated["Misc"]["Boot"]["Timeout"], 10)
            self.assertEqual(updated["UEFI"]["Output"]["UIScale"], 0)

    def test_skips_gracefully_without_goldengate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            oc = root / "EFI" / "OC"
            (oc / "Drivers").mkdir(parents=True)
            (oc / "Drivers" / "OpenCanopy.efi").write_bytes(b"driver")
            (oc / "config.plist").write_bytes(plistlib.dumps({"Misc": {"Boot": {"PickerVariant": "Auto"}}}))
            self.assertEqual(opencore_theme.apply(str(root)), [])


if __name__ == "__main__":
    unittest.main()
