"""Quality-of-life helpers for 1401 Linux edition: previous scans/builds, BIOS reboot, speed/ETA,
GitHub update check, USB boot-log reader, hardware summary export, and folder opener."""
import json
import os
import plistlib
import re
import shutil
import subprocess
import time
import types
import urllib.request

RELEASES_API = "https://api.github.com/repos/Edqsws/1401/releases/latest"
LOCAL_RELEASE_BUILD = 12  # v3.4.2-linux.12


def list_scans(scans_dir):
    """Completed scans (with Report.json), newest first."""
    if not scans_dir or not os.path.isdir(scans_dir):
        return []
    out = []
    for name in sorted(os.listdir(scans_dir), reverse=True):
        folder = os.path.join(scans_dir, name)
        rep = os.path.join(folder, "Report.json")
        if os.path.isdir(folder) and os.path.isfile(rep):
            out.append({"name": name, "dir": folder, "report_path": rep, "mtime": os.path.getmtime(rep)})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def list_builds(builds_dir):
    """Completed EFI builds (with EFI/OC/config.plist), newest first."""
    if not builds_dir or not os.path.isdir(builds_dir):
        return []
    out = []
    for name in sorted(os.listdir(builds_dir), reverse=True):
        folder = os.path.join(builds_dir, name)
        cfg = os.path.join(folder, "EFI", "OC", "config.plist")
        if os.path.isdir(folder) and os.path.isfile(cfg):
            out.append({"name": name, "dir": folder, "config_path": cfg, "mtime": os.path.getmtime(cfg)})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def load_saved_build(build_dir, scans_dir=None):
    """Reconstruct (build_result_ns, scan_dir, report_path) from an existing build directory."""
    profile_path = os.path.join(build_dir, ".machine-profile.json")
    cfg_path = os.path.join(build_dir, "EFI", "OC", "config.plist")
    if not os.path.isfile(cfg_path):
        raise FileNotFoundError(f"config.plist missing in {build_dir}")
    profile = {}
    if os.path.isfile(profile_path):
        try:
            with open(profile_path, encoding="utf-8") as fh:
                profile = json.load(fh)
        except (OSError, ValueError):
            profile = {}
    with open(cfg_path, "rb") as fh:
        cfg = plistlib.load(fh)
    macos_version = str(profile.get("macos_version") or "")
    smbios = str((cfg.get("PlatformInfo") or {}).get("Generic", {}).get("SystemProductName") or "?")
    kexts = [k.get("BundlePath", "") for k in (cfg.get("Kernel") or {}).get("Add") or [] if k.get("Enabled")]
    res = types.SimpleNamespace(
        ok=True,
        out_dir=build_dir,
        macos_version=macos_version or "24.99.99",
        smbios=smbios,
        kexts=kexts,
        notices=[],
        disabled_devices=profile.get("disabled_devices") or [],
        error=None,
    )
    scan_dir = None
    report_path = None
    scans = list_scans(scans_dir) if scans_dir else []
    if scans:
        scan_dir = scans[0]["dir"]
        report_path = scans[0]["report_path"]
    return res, scan_dir, report_path


class SpeedMeter:
    """Smooth download/write speed (MB/s) and ETA calculator."""
    def __init__(self):
        self._start = time.monotonic()
        self._last_t = self._start
        self._last_b = 0
        self._rate = 0.0

    def reset(self):
        self.__init__()

    def update(self, done, total):
        now = time.monotonic()
        dt = now - self._last_t
        if dt >= 0.4 and done >= self._last_b:
            inst = (done - self._last_b) / dt
            self._rate = inst if self._rate <= 0 else (0.35 * inst + 0.65 * self._rate)
            self._last_t = now
            self._last_b = done
        rate = self._rate
        if rate <= 0 and now > self._start and done > 0:
            rate = done / (now - self._start)
        eta = int((total - done) / rate) if (rate > 0 and total > done) else -1
        mb_s = rate / 1_000_000.0
        return mb_s, eta


def format_eta(seconds):
    if seconds < 0:
        return ""
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    return f"{m}m {s:02d}s"


def _parse_release_key(tag):
    m = re.search(r"v?(\d+)\.(\d+)\.(\d+)(?:-linux\.(\d+))?", str(tag or ""))
    if not m:
        return None
    return tuple(int(g or 0) for g in m.groups())


def check_latest_release(current_version="3.4.2", current_build=LOCAL_RELEASE_BUILD, fetch=None):
    """Return {tag, url, name} when a newer GitHub release exists, else None."""
    try:
        if fetch:
            raw = fetch(RELEASES_API)
        else:
            req = urllib.request.Request(RELEASES_API, headers={"User-Agent": "1401-linux"})
            with urllib.request.urlopen(req, timeout=6) as r:
                raw = r.read(131072)
        data = json.loads(raw)
        tag = str(data.get("tag_name") or "")
        url = str(data.get("html_url") or "")
        name = str(data.get("name") or tag)
        remote_key = _parse_release_key(tag)
        local_key = _parse_release_key(f"v{current_version}-linux.{current_build}")
        if remote_key and local_key and remote_key > local_key:
            return {"tag": tag, "url": url, "name": name}
    except Exception:  # noqa: BLE001 - update check is best-effort
        return None
    return None


def find_boot_logs(mountpoint):
    """Find OpenCore/macOS boot log files on a mounted 1401 USB stick."""
    if not mountpoint or not os.path.isdir(mountpoint):
        return []
    hits = []
    for entry in sorted(os.listdir(mountpoint)):
        low = entry.lower()
        if (low.startswith("opencore-") and low.endswith(".txt")) or ("panic" in low and low.endswith(".txt")):
            path = os.path.join(mountpoint, entry)
            if os.path.isfile(path):
                hits.append(path)
    hits.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return hits


def read_stick_logs(mountpoint, max_chars=24000):
    """Read the newest OpenCore/panic logs from mountpoint and highlight notable lines."""
    logs = find_boot_logs(mountpoint)
    if not logs:
        return {"files": [], "highlights": [], "text": ""}
    highlights = []
    chunks = []
    key_re = re.compile(r"(panic|ABORT|ERR|FAIL|ASSERT|HALT|EXITBS|EB\.|cannot be (loaded|found)|Invalid|Corrupt)", re.I)
    for path in logs[:3]:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError:
            continue
        chunks.append(f"=== {os.path.basename(path)} ===\n{content[-max_chars // 2:]}")
        for line in content.splitlines():
            if key_re.search(line) and line.strip():
                highlights.append(line.strip()[:220])
    return {"files": logs, "highlights": highlights[-40:], "text": "\n\n".join(chunks)}


def format_hardware_summary(report, build_result=None, macos_name=""):
    """Format a compact hardware summary ready to paste into Discord or GitHub issues."""
    rep = report or {}
    mb = rep.get("Motherboard") or {}
    cpu = rep.get("CPU") or {}
    bios = rep.get("BIOS") or {}
    gpus = list((rep.get("GPU") or {}).keys())
    nets = list((rep.get("Network") or {}).keys())
    sound = list((rep.get("Sound") or {}).keys())
    lines = ["**1401 Hardware Summary (Linux)**"]
    lines.append(f"- **Board:** {mb.get('Name') or 'Unknown'}" + (f" ({mb.get('Chipset')})" if mb.get("Chipset") else ""))
    lines.append(f"- **CPU:** {cpu.get('Processor Name') or 'Unknown'}")
    lines.append(f"- **GPU:** {', '.join(gpus) or 'Unknown'}")
    lines.append(f"- **Audio:** {', '.join(sound) or 'None'}")
    lines.append(f"- **Network:** {', '.join(nets) or 'None'}")
    bios_bits = [b for b in (bios.get("Version"), bios.get("Firmware Type"),
                             f"Secure Boot {bios['Secure Boot']}" if bios.get("Secure Boot") else "") if b]
    if bios_bits:
        lines.append(f"- **BIOS:** {' · '.join(str(x) for x in bios_bits)}")
    if build_result:
        lines.append(f"- **EFI:** {macos_name or build_result.macos_version} · SMBIOS `{build_result.smbios}` · {len(build_result.kexts)} kexts")
    return "\n".join(lines)


def assess_hardware(report):
    """Score hardware readiness for macOS: {'score': int 0..100, 'items': [(key, status, detail)]}."""
    rep = report or {}
    bios = rep.get("BIOS") or {}
    cpu = rep.get("CPU") or {}
    gpus = rep.get("GPU") or {}
    sound = rep.get("Sound") or {}
    nets = rep.get("Network") or {}
    storage = rep.get("Storage Controllers") or rep.get("Storage") or {}
    items = []
    score = 100

    fw = str(bios.get("Firmware Type") or "").upper()
    if fw == "UEFI":
        items.append(("UEFI", "ok", "UEFI"))
    elif fw:
        items.append(("UEFI", "bad", fw))
        score -= 30
    else:
        items.append(("UEFI", "warn", "?"))
        score -= 10

    sb = str(bios.get("Secure Boot") or "").lower()
    if sb in ("disabled", "off", "false", "0"):
        items.append(("Secure Boot", "ok", "Off"))
    elif sb in ("enabled", "on", "true", "1"):
        items.append(("Secure Boot", "bad", "On"))
        score -= 20
    else:
        items.append(("Secure Boot", "warn", "?"))
        score -= 5

    a4g = str(bios.get("Above 4G Decoding") or "").lower()
    if a4g in ("enabled", "on", "true", "1"):
        items.append(("Above 4G", "ok", "On"))
    elif a4g in ("disabled", "off", "false", "0"):
        items.append(("Above 4G", "warn", "Off"))
        score -= 10

    cpu_name = str(cpu.get("Processor Name") or "")
    simd = str(cpu.get("SIMD Features") or "")
    if cpu_name:
        if "AVX2" in simd or any(k in cpu_name for k in ("Ryzen", "Core", "Xeon")):
            items.append(("CPU", "ok", "Supported"))
        else:
            items.append(("CPU", "warn", "Check"))
            score -= 10

    gpu_names = " ".join(gpus.keys()).upper()
    if any(k in gpu_names for k in ("RX ", "RADEON", "AMD")):
        items.append(("GPU", "ok", "AMD"))
    elif any(k in gpu_names for k in ("RTX ", "GTX 16", "NVIDIA", "GEFORCE")):
        items.append(("GPU", "warn", "NVIDIA (NullMoth)"))
        score -= 5
    elif "INTEL" in gpu_names:
        items.append(("GPU", "ok", "Intel"))
    elif gpu_names:
        items.append(("GPU", "warn", "Unknown"))
        score -= 15
    else:
        items.append(("GPU", "bad", "None"))
        score -= 25

    if nets:
        items.append(("Network", "ok", f"{len(nets)}"))
    else:
        items.append(("Network", "warn", "0"))
        score -= 10

    if sound:
        items.append(("Audio", "ok", f"{len(sound)}"))
    else:
        items.append(("Audio", "warn", "0"))
        score -= 5

    st_names = " ".join(storage.keys()).upper()
    if "VMD" in st_names or "RAID" in st_names:
        items.append(("Storage", "warn", "RAID/VMD"))
        score -= 15
    elif storage:
        items.append(("Storage", "ok", "AHCI/NVMe"))

    return {"score": max(0, min(100, score)), "items": items}


def list_backups(data_dir):
    """List saved config.plist and EFI/ backups under ~/.local/share/1401/{backups,esp-backups}."""
    out = []
    for sub, kind in (("backups", "config.plist"), ("esp-backups", "EFI/")):
        folder = os.path.join(data_dir, sub)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder), reverse=True):
            path = os.path.join(folder, name)
            if os.path.exists(path):
                out.append({"name": name, "path": path, "kind": kind, "mtime": os.path.getmtime(path)})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def analyze_dualboot_disk(root_path="/", esp_path="/boot/efi", usage_fn=None, findmnt_fn=None):
    """Read-only dual-boot disk space advisor for Linux + macOS.

    Returns a dict with root/ESP capacities, filesystem type, recommended macOS partition size,
    warnings, and safe copy-paste shrink instructions.
    """
    usage = usage_fn or shutil.disk_usage
    gib = float(1 << 30)
    mib = float(1 << 20)

    def _findmnt(path):
        if findmnt_fn is not None:
            return findmnt_fn(path)
        try:
            p = subprocess.run(["findmnt", "-n", "-o", "SOURCE,FSTYPE", "--target", path],
                               capture_output=True, text=True, timeout=10)
            if p.returncode == 0 and p.stdout.strip():
                parts = p.stdout.strip().split(None, 1)
                src = parts[0]
                # Strip btrfs subvolume suffix like /dev/sdb2[/@]
                src = re.sub(r"\[.*\]$", "", src)
                fstype = parts[1].lower() if len(parts) > 1 else ""
                return src, fstype
        except (OSError, subprocess.SubprocessError):
            pass
        return "", ""

    ru = usage(root_path)
    root_dev, root_fs = _findmnt(root_path)
    root_model = ""
    if root_dev.startswith("/dev/") and findmnt_fn is None:
        try:
            pk = subprocess.run(["lsblk", "-dno", "MODEL", "--", root_dev],
                                capture_output=True, text=True, timeout=10).stdout.strip()
            if not pk:
                parent = subprocess.run(["lsblk", "-no", "PKNAME", "--", root_dev],
                                        capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
                if parent:
                    pk = subprocess.run(["lsblk", "-dno", "MODEL", f"/dev/{parent[0].strip()}"],
                                        capture_output=True, text=True, timeout=10).stdout.strip()
            root_model = pk
        except (OSError, subprocess.SubprocessError):
            pass

    esp_info = None
    if esp_path and os.path.isdir(esp_path):
        try:
            eu = usage(esp_path)
            esp_dev, esp_fs = _findmnt(esp_path)
            esp_free_mib = int(eu.free // mib)
            esp_info = {
                "path": esp_path,
                "device": esp_dev,
                "fstype": esp_fs,
                "total_mib": int(eu.total // mib),
                "free_mib": esp_free_mib,
                "ok": esp_free_mib >= 150,
            }
        except OSError:
            esp_info = None

    total_gib = round(ru.total / gib, 1)
    used_gib = round(ru.used / gib, 1)
    free_gib = round(ru.free / gib, 1)
    # Keep at least 25 GiB free headroom on Linux for updates, caches, and swap/logs.
    reserve_gib = 25
    max_safe_macos = max(0, int((ru.free / gib) - reserve_gib))
    if max_safe_macos >= 100:
        recommended = 100
    elif max_safe_macos >= 80:
        recommended = 80
    elif max_safe_macos >= 60:
        recommended = 60
    else:
        recommended = 0

    linux_after = int(round((ru.total / gib) - recommended)) if recommended else int(round(total_gib))
    linux_free_after = int(round((ru.free / gib) - recommended)) if recommended else int(round(free_gib))
    target_new_gib = max(1, linux_after)
    dev_label = root_dev or "<root-partition>"

    if recommended <= 0:
        commands = []
    elif "btrfs" in root_fs:
        commands = [
            f"# 1) Shrink btrfs filesystem online (backup important data first!):",
            f"sudo btrfs filesystem resize -{recommended}G {root_path}",
            f"# 2) Boot from a Linux Live USB (GParted) to shrink {dev_label} to ~{target_new_gib} GiB.",
            f"# 3) Leave the freed {recommended} GB as unallocated space — format it as APFS in macOS Disk Utility.",
        ]
    elif "ext4" in root_fs:
        commands = [
            f"# ext4 must be shrunk while unmounted — boot from a Linux Live USB and run:",
            f"sudo e2fsck -f {dev_label}",
            f"sudo resize2fs {dev_label} {target_new_gib}G",
            f"# Then shrink {dev_label} to ~{target_new_gib} GiB in GParted and leave {recommended} GB unallocated for APFS.",
        ]
    else:
        commands = [
            f"# Boot from a Linux Live USB (GParted), back up important data, shrink {dev_label}",
            f"# to ~{target_new_gib} GiB, and leave {recommended} GB unallocated for APFS in macOS Disk Utility.",
        ]

    return {
        "root_path": root_path,
        "root_device": root_dev,
        "root_fs": root_fs or "unknown",
        "root_model": root_model,
        "total_gib": total_gib,
        "used_gib": used_gib,
        "free_gib": free_gib,
        "reserve_gib": reserve_gib,
        "max_safe_macos_gb": max_safe_macos,
        "recommended_macos_gb": recommended,
        "linux_after_gb": linux_after,
        "linux_free_after_gb": linux_free_after,
        "esp": esp_info,
        "commands": commands,
    }


def open_folder(path):
    if not path or not os.path.isdir(path):
        return False
    subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def reboot_to_firmware():
    subprocess.run(["systemctl", "reboot", "--firmware-setup"], check=True)
