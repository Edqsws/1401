"""Unit tests for Linux edition quality-of-life helpers."""
import json
import os
import plistlib
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from p1401 import fullinstaller, linux_extras, linux_usb, linux_writer, opencore_theme


class LinuxExtrasTests(unittest.TestCase):
    def test_release_check_detects_newer_tag(self):
        newer = json.dumps({"tag_name": "v3.4.2-linux.5", "html_url": "https://example.com/r5", "name": "r5"}).encode()
        hit = linux_extras.check_latest_release("3.4.2", 4, fetch=lambda _u: newer)
        self.assertEqual(hit["tag"], "v3.4.2-linux.5")
        same = json.dumps({"tag_name": "v3.4.2-linux.4", "html_url": "https://example.com/r4", "name": "r4"}).encode()
        self.assertIsNone(linux_extras.check_latest_release("3.4.2", 4, fetch=lambda _u: same))

    def test_format_eta_and_speed_meter(self):
        self.assertEqual(linux_extras.format_eta(-1), "")
        self.assertEqual(linux_extras.format_eta(42), "42s")
        self.assertEqual(linux_extras.format_eta(125), "2m 05s")
        m = linux_extras.SpeedMeter()
        mb_s, eta = m.update(100, 1000)
        self.assertGreaterEqual(mb_s, 0.0)
        self.assertIsInstance(eta, int)

    def test_list_and_load_saved_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            scans = Path(tmp) / "scans"
            builds = Path(tmp) / "builds"
            s1 = scans / "scan-20261229"
            s1.mkdir(parents=True)
            (s1 / "Report.json").write_text(json.dumps({"Motherboard": {"Name": "B450"}}), encoding="utf-8")
            b1 = builds / "build-20261229"
            oc = b1 / "EFI" / "OC"
            oc.mkdir(parents=True)
            (oc / "config.plist").write_bytes(plistlib.dumps({
                "PlatformInfo": {"Generic": {"SystemProductName": "MacPro7,1"}},
                "Kernel": {"Add": [{"BundlePath": "Lilu.kext", "Enabled": True}]},
            }))
            (b1 / ".machine-profile.json").write_text(json.dumps({"macos_version": "24.99.99"}), encoding="utf-8")
            res, sd, rp = linux_extras.load_saved_build(str(b1), str(scans))
            self.assertEqual(res.smbios, "MacPro7,1")
            self.assertEqual(res.kexts, ["Lilu.kext"])
            self.assertEqual(sd, str(s1))
            self.assertEqual(rp, str(s1 / "Report.json"))

    def test_read_stick_logs_extracts_highlights(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "opencore-2026-12-29-120000.txt"
            p.write_text("00:000 INFO ok\n00:010 ERR failed to load kext\n00:020 PANIC here\n", encoding="utf-8")
            out = linux_extras.read_stick_logs(tmp)
            self.assertEqual(len(out["files"]), 1)
            self.assertEqual(len(out["highlights"]), 2)

    def test_hardware_summary_formats_markdown(self):
        rep = {"Motherboard": {"Name": "B450 AORUS"}, "CPU": {"Processor Name": "Ryzen 5 5600X"},
               "GPU": {"RTX 3060 Ti": {}}, "Sound": {"ALC897": {}}, "Network": {"RTL8111": {}}}
        md = linux_extras.format_hardware_summary(rep)
        self.assertIn("B450 AORUS", md)
        self.assertIn("Ryzen 5 5600X", md)
        self.assertIn("RTX 3060 Ti", md)

    def test_quiet_boot_and_extract_background_png(self):
        png = opencore_theme.extract_background_png("NullMothDark")
        self.assertTrue(png and png.startswith(b"\x89PNG\r\n\x1a\n"))
        with tempfile.TemporaryDirectory() as tmp:
            oc = Path(tmp) / "EFI" / "OC"
            oc.mkdir(parents=True)
            cfg = oc / "config.plist"
            cfg.write_bytes(plistlib.dumps({
                "Misc": {"Boot": {"PickerMode": "Builtin", "Timeout": 5}},
                "NVRAM": {"Add": {opencore_theme.APPLE_NV_GUID: {"boot-args": "-v keepsyms=1 nvfb=1"}}},
            }))
            res = opencore_theme.apply_to_existing(tmp, theme="Builtin", timeout=3, quiet_boot=True,
                                                   backup_dir=str(Path(tmp) / "bak"), ocvalidate="")
            self.assertTrue(res["ok"])
            self.assertTrue(Path(res["backup"]).is_file())
            updated = plistlib.loads(cfg.read_bytes())
            self.assertEqual(updated["Misc"]["Boot"]["Timeout"], 3)
            self.assertEqual(updated["NVRAM"]["Add"][opencore_theme.APPLE_NV_GUID]["boot-args"], "keepsyms=1 nvfb=1")

    def test_assess_hardware_scores_and_badges(self):
        rep = {
            "BIOS": {"Firmware Type": "UEFI", "Secure Boot": "Disabled", "Above 4G Decoding": "Enabled"},
            "CPU": {"Processor Name": "AMD Ryzen 5 5600X", "SIMD Features": "SSE, AVX2"},
            "GPU": {"NVIDIA RTX 3060 Ti": {}},
            "Sound": {"Realtek ALC897": {}},
            "Network": {"Realtek RTL8111": {}},
            "Storage Controllers": {"AMD FCH SATA AHCI": {}},
        }
        out = linux_extras.assess_hardware(rep)
        self.assertGreaterEqual(out["score"], 90)
        self.assertTrue(any(k == "UEFI" and s == "ok" for k, s, _ in out["items"]))
        self.assertTrue(any(k == "GPU" and s == "warn" for k, s, _ in out["items"]))
        bad = {"BIOS": {"Firmware Type": "Legacy", "Secure Boot": "Enabled"}, "GPU": {}}
        self.assertLess(linux_extras.assess_hardware(bad)["score"], 50)

    def test_list_backups_and_custom_wallpaper(self):
        with tempfile.TemporaryDirectory() as tmp:
            bak = Path(tmp) / "backups"
            bak.mkdir()
            (bak / "config.plist.bak").write_bytes(b"plist")
            esp = Path(tmp) / "esp-backups" / "EFI-backup-1"
            esp.mkdir(parents=True)
            items = linux_extras.list_backups(tmp)
            self.assertEqual(len(items), 2)
            from PIL import Image
            img = Path(tmp) / "wp.png"
            Image.new("RGB", (640, 480), (20, 80, 90)).save(img)
            out_icns = Path(tmp) / "Background.icns"
            data = opencore_theme.build_custom_background(str(img), str(out_icns), size=(320, 180))
            self.assertTrue(data.startswith(b"icns"))
            self.assertTrue(out_icns.is_file())

    def test_copy_install_all_is_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok = linux_writer._copy_install_all(tmp, log=lambda *_a: None)
            self.assertTrue(ok)
            dst = Path(tmp) / "NullMoth" / "install-all.command"
            self.assertTrue(dst.is_file())
            self.assertTrue(os.stat(dst).st_mode & stat.S_IXUSR)

    def test_prepare_full_installer_reuses_completed_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "full-macos-15"
            dest.mkdir()
            pkg = dest / fullinstaller.PACKAGE_NAME
            pkg.write_bytes(b"xar!testpayload")
            prod = {"title": "macOS Sequoia", "version": "15.4", "build": "24E248", "size": 15}
            (dest / ".1401-full-installer.json").write_text(
                json.dumps({"major": 15, "size": 15, "product": prod}), encoding="utf-8"
            )
            with mock.patch.object(fullinstaller, "latest", side_effect=AssertionError("should reuse cache")), \
                 mock.patch.object(fullinstaller, "fetch", side_effect=AssertionError("should reuse cache")):
                got_pkg, got_prod = linux_writer.prepare_full_installer(24, tmp, log=lambda *_a: None)
            self.assertEqual(got_pkg, str(pkg))
            self.assertEqual(got_prod["version"], "15.4")

    def test_format_mount_full_mode_passes_data_mountpoint(self):
        disk = {"Device": "/dev/sdz", "BusType": "USB"}
        seen = {}

        def fake_helper(args, timeout=600):
            seen["args"] = args
            return {"mountpoint": "/tmp/m1", "data_mountpoint": "/tmp/m2"}

        with mock.patch.object(linux_usb, "run_helper", side_effect=fake_helper):
            res = linux_usb.format_mount(disk, "/tmp/m1", allow_large=True, data_mountpoint="/tmp/m2")
        self.assertEqual(res, ("/tmp/m1", "/tmp/m2"))
        self.assertEqual(seen["args"][6:], ["1", "1", "/tmp/m2"])

    def test_analyze_dualboot_disk_btrfs_and_ext4_and_low_space(self):
        from collections import namedtuple
        Usage = namedtuple("Usage", "total used free")
        gib = 1 << 30
        btrfs = linux_extras.analyze_dualboot_disk(
            usage_fn=lambda _p: Usage(223 * gib, 78 * gib, 145 * gib),
            findmnt_fn=lambda p: ("/dev/sdb2", "btrfs") if p == "/" else ("/dev/sdb1", "vfat"),
        )
        self.assertEqual(btrfs["recommended_macos_gb"], 100)
        self.assertTrue(any("btrfs filesystem resize -100G" in c for c in btrfs["commands"]))

        ext4 = linux_extras.analyze_dualboot_disk(
            usage_fn=lambda _p: Usage(200 * gib, 90 * gib, 110 * gib),
            findmnt_fn=lambda p: ("/dev/nvme0n1p2", "ext4") if p == "/" else ("/dev/nvme0n1p1", "vfat"),
        )
        self.assertEqual(ext4["recommended_macos_gb"], 80)
        self.assertTrue(any("resize2fs /dev/nvme0n1p2" in c for c in ext4["commands"]))

        low = linux_extras.analyze_dualboot_disk(
            usage_fn=lambda _p: Usage(100 * gib, 60 * gib, 40 * gib),
            findmnt_fn=lambda p: ("/dev/sda2", "ext4") if p == "/" else ("/dev/sda1", "vfat"),
        )
        self.assertEqual(low["recommended_macos_gb"], 0)
        self.assertEqual(low["commands"], [])

    def test_install_esp_passes_register_uefi_flag(self):
        seen = {}
        with mock.patch.object(linux_usb, "run_helper", side_effect=lambda args, timeout=180: seen.setdefault("args", args) and {"ok": True}):
            linux_usb.install_esp("/dev/sdb1", "/tmp/efi", "/tmp/bak", replace_boot=False, register_uefi=True)
        self.assertEqual(seen["args"][6:], ["0", "1"])


if __name__ == "__main__":
    unittest.main()
