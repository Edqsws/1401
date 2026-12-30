"""Linux support for 1401: disk discovery, the privileged helper bridge, and writing the installer stick.

The Windows writer (usbwriter.py) talks to PowerShell and WMI.  On Linux the equivalent safe path is:
  * list whole disks and their mount points through lsblk/sysfs (no root needed);
  * refuse anything that is not a removable USB disk, or that holds a mounted system filesystem;
  * format and mount the picked stick through a small root helper (pkexec asks for the password), then copy
    exactly the same payload the Windows writer copies: EFI/, com.apple.recovery.boot/, NullMoth/ and its JSON
    machine profile, verified file by file.
"""
import contextlib
import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time

GiB = 1 << 30
MIN_DISK = 2 * GiB
MAX_DISK = 256 * GiB
LABEL = "1401"
PART_CAP = 16 * GiB

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
HELPER = os.path.join(APP, "linux_root_helper.py")

# Mount points that identify the disk Linux itself (or a user's home) runs from. A USB stick is never allowed to
# carry one of these; it is a system disk, not an installer target.
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/efi", "/home", "/usr", "/var", "/opt", "/srv", "/root"}
SYSTEM_FSTYPES = {"btrfs", "ext2", "ext3", "ext4", "xfs", "zfs", "f2fs", "jfs", "reiserfs"}


class UsbError(RuntimeError):
    pass


def _lsblk():
    if not shutil.which("lsblk"):
        raise UsbError("lsblk is missing; install util-linux to list USB disks")
    out = subprocess.run(["lsblk", "-J", "-b", "-o",
                          "NAME,KNAME,PATH,TRAN,VENDOR,MODEL,SERIAL,RM,HOTPLUG,RO,TYPE,SIZE,MOUNTPOINTS,FSTYPE,LABEL"],
                         capture_output=True, text=True, timeout=20)
    if out.returncode != 0:
        raise UsbError("lsblk failed: " + (out.stderr or out.stdout).strip()[:300])
    try:
        return json.loads(out.stdout or "{}").get("blockdevices", [])
    except ValueError as e:
        raise UsbError(f"lsblk returned unreadable JSON: {e}") from None


def _read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return default


def _mounts():
    """[(source, mountpoint, fstype)] from /proc/mounts."""
    out = []
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3:
                    out.append((parts[0], parts[1].replace("\\040", " "), parts[2]))
    except OSError:
        pass
    return out


def _is_usb(name, tran):
    if (tran or "").lower() == "usb":
        return True
    try:
        real = os.path.realpath(os.path.join("/sys/block", name))
        if "/usb" in real.split(os.sep):
            return True
        if not tran and _read(os.path.join("/sys/block", name, "removable")) == "1":
            return True
    except OSError:
        pass
    return False


def _disk_bus(name, tran):
    if _is_usb(name, tran):
        return "USB"
    t = (tran or "").strip().lower()
    if t == "sata":
        return "SATA"
    if t == "nvme":
        return "NVMe"
    if t == "sas":
        return "SAS"
    if t == "mmc":
        return "MMC"
    if not t:
        real = os.path.realpath(os.path.join("/sys/block", name))
        if "/nvme" in real:
            return "NVMe"
        if "/ata" in real or "/sata" in real:
            return "SATA"
    return t.upper() if t else "Unknown"


def _flatten(devices):
    """Yield every block device and its children once."""
    for d in devices:
        yield d
        yield from _flatten(d.get("children") or [])


def _mountpoints(node):
    mps = node.get("mountpoints")
    out = [m for m in (mps or []) if m]
    if not out and node.get("mountpoint"):
        out = [node["mountpoint"]]
    return out


def _whole_disks():
    return [d for d in _lsblk() if d.get("type") == "disk"]


def _root_device_basename():
    """Best effort: the partition or device mounted at /, e.g. 'sdb2'."""
    try:
        st = os.stat("/")
        major, minor = os.major(st.st_dev), os.minor(st.st_dev)
        link = f"/sys/dev/block/{major}:{minor}"
        if os.path.exists(link):
            return os.path.basename(os.path.realpath(link))
    except OSError:
        pass
    return ""


def _disk_name_of(basename):
    """Whole-disk name for a partition name like sdb2 or nvme0n1p1 ('' when unknown)."""
    if not basename:
        return ""
    part = os.path.join("/sys/class/block", basename, "partition")
    if os.path.isfile(part):
        # /sys/class/block/sdb2 -> ../../devices/.../block/sdb/sdb2 ; parent directory is the disk
        return os.path.basename(os.path.dirname(os.path.realpath(os.path.join("/sys/class/block", basename))))
    return basename


def list_disks():
    """All whole disks, in the dict shape the rest of 1401's writer and UI expect."""
    root_part = _root_device_basename()
    root_disk = _disk_name_of(root_part)
    mounts = _mounts()
    disks = []
    for number, d in enumerate(_whole_disks()):
        name = d.get("name") or d.get("kname") or ""
        if not name:
            continue
        path = d.get("path") or f"/dev/{name}"
        tran = d.get("tran") or ""
        parts = list(_flatten(d.get("children") or []))
        mountpoints = []
        system = False
        for node in parts:
            for mp in _mountpoints(node):
                if mp and mp not in mountpoints:
                    mountpoints.append(mp)
                if mp in SYSTEM_MOUNTS or mp == "[SWAP]":
                    system = True
            if node.get("fstype") in SYSTEM_FSTYPES and _mountpoints(node):
                system = True
            if node.get("type") == "part":
                pname = node.get("name") or node.get("kname") or ""
                for source, mp, fstype in mounts:
                    source_base = os.path.basename(source)
                    if source_base == pname and (mp in SYSTEM_MOUNTS or fstype == "swap"):
                        system = True
        model = (d.get("model") or "").strip()
        vendor = (d.get("vendor") or "").strip()
        friendly = " ".join(x for x in (vendor, model) if x).strip() or model or name
        if name == root_disk:
            system = True
        size = int(d.get("size") or 0)
        ro = bool(d.get("ro") in (True, 1, "1", "true"))
        serial = (d.get("serial") or "").strip()
        bus = _disk_bus(name, tran)
        entry = {
            "Number": number,
            "Name": name,
            "Device": path,
            "FriendlyName": friendly[:120],
            "SerialNumber": serial,
            "UniqueId": serial or f"/dev/{name}",
            "BusType": bus,
            "Size": size,
            "IsBoot": name == root_disk,
            "IsSystem": system,
            "IsOffline": False,
            "IsReadOnly": ro,
            "PartitionStyle": "MBR" if any(p.get("type") == "part" for p in parts) else "",
            "Mountpoints": mountpoints,
            "Removable": bool(d.get("rm") in (True, 1, "1", "true")),
            "Transport": tran,
        }
        disks.append(entry)
    return disks


def eligible(disk, allow_large=False):
    """Returns (ok, reasons) for a Linux disk, worded for the user."""
    why = []
    if disk.get("BusType") != "USB":
        why.append(f"not a USB disk (bus: {disk.get('BusType')})")
    if disk.get("IsBoot"):
        why.append("this is the disk this computer booted from")
    if disk.get("IsSystem"):
        why.append("this disk holds the system partition")
    if disk.get("IsOffline"):
        why.append("the drive is offline")
    if disk.get("IsReadOnly"):
        why.append("this disk is read-only (a lock switch, a write-protected USB adapter, or a worn-out stick)")
    size = int(disk.get("Size") or 0)
    if size < MIN_DISK:
        why.append(f"too small ({size / GiB:.1f} GiB; the installer needs 2 GiB or more)")
    if size > MAX_DISK and not allow_large:
        why.append(f"{size / GiB:.0f} GiB is larger than any ordinary USB stick - confirm it is not a backup drive")
    return not why, why


def _staged_helper():
    """Return a root-readable helper path. AppImage FUSE mounts (/tmp/.mount_*) block root without allow_other."""
    if not HELPER.startswith("/tmp/.mount_"):
        return HELPER
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    stage = os.path.join(base, "1401", "appimage-helper")
    dst_helper = os.path.join(stage, "linux_root_helper.py")
    os.makedirs(stage, exist_ok=True)
    dst_pkg = os.path.join(stage, "p1401")
    if os.path.isdir(dst_pkg):
        shutil.rmtree(dst_pkg)
    shutil.copytree(HERE, dst_pkg, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copy2(HELPER, dst_helper)
    try:
        os.chmod(dst_helper, 0o755)
    except OSError:
        pass
    return dst_helper


def _helper_prefix():
    """Command prefix for the root helper.  Already root: run it directly.  Otherwise ask pkexec; without pkexec,
    sudo is kept only as a terminal fallback (it cannot prompt without a tty)."""
    helper = _staged_helper()
    if os.geteuid() == 0:
        return [sys.executable, helper]
    pk = shutil.which("pkexec")
    if pk:
        return [pk, sys.executable, helper]
    sudo = shutil.which("sudo")
    if sudo:
        return [sudo, sys.executable, helper]
    raise UsbError("pkexec (PolicyKit) is missing, so 1401 cannot ask for the administrator password needed to read "
                   "ACPI tables or format the stick. Install polkit or run 1401 as root.")


def run_helper(args, timeout=900, env=None):
    """Run the root helper with `args`; return its parsed JSON result. Raises UsbError with a clear reason."""
    cmd = _helper_prefix() + list(args)
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=run_env)
    except subprocess.TimeoutExpired:
        raise UsbError(f"the administrator helper timed out after {timeout} s ({args[0]})") from None
    except PermissionError as e:
        raise UsbError(f"could not start the administrator helper: {e}") from None
    data = None
    for line in reversed((p.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                pass
    if p.returncode != 0:
        reason = ""
        if isinstance(data, dict) and data.get("error"):
            reason = str(data["error"])
        elif p.returncode in (126, 127):
            reason = "the administrator password prompt was dismissed or not authorised"
        else:
            reason = ((p.stderr or p.stdout or "").strip().splitlines() or [""])[-1]
        raise UsbError(reason or f"the administrator helper failed (exit {p.returncode})")
    if not isinstance(data, dict):
        raise UsbError("the administrator helper returned no result: " + ((p.stdout or p.stderr or "").strip()[-300:]))
    if not data.get("ok", True):
        raise UsbError(str(data.get("error") or "the administrator helper refused the operation"))
    return data


def scan_to(out_dir, timeout=900):
    """Run the full hardware scan (root helper, because ACPI tables need root), with outputs owned by this user."""
    out_dir = os.path.abspath(out_dir)
    parent = os.path.dirname(out_dir)
    os.makedirs(parent, exist_ok=True)
    res = run_helper(["scan", out_dir, str(os.getuid()), str(os.getgid())], timeout=timeout)
    if not os.path.isfile(os.path.join(out_dir, "Report.json")):
        raise UsbError("the scan finished without Report.json")
    return res


def format_mount(disk, mountpoint, allow_large=False, data_mountpoint=None):
    """Erase, partition, format and mount the chosen USB stick (root helper). Returns mount path (or tuple in full mode)."""
    dev = disk.get("Device") or ""
    if not dev.startswith("/dev/"):
        raise UsbError(f"refusing a disk without a /dev path: {dev!r}")
    if not disk.get("BusType") == "USB":
        raise UsbError(f"refusing {dev}: not a USB disk")
    mountpoint = os.path.abspath(mountpoint)
    args = ["format-mount", dev, mountpoint, str(os.getuid()), str(os.getgid()), LABEL,
            "1" if allow_large else "0"]
    if data_mountpoint:
        args += ["1", os.path.abspath(data_mountpoint)]
    res = run_helper(args, timeout=600)
    mp1 = res.get("mountpoint") or mountpoint
    if data_mountpoint:
        return mp1, res.get("data_mountpoint") or os.path.abspath(data_mountpoint)
    return mp1


def unmount(mountpoint):
    res = run_helper(["unmount", os.path.abspath(mountpoint)], timeout=120)
    return res


ESP_PARTTYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"


def list_esp_partitions():
    """List FAT32 EFI System Partitions on attached disks."""
    out = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,FSTYPE,PARTTYPE,LABEL,MOUNTPOINTS"],
                         capture_output=True, text=True, timeout=20)
    if out.returncode != 0:
        return []
    try:
        devices = json.loads(out.stdout or "{}").get("blockdevices", [])
    except ValueError:
        return []
    esps = []
    for node in _flatten(devices):
        if node.get("type") != "part":
            continue
        fstype = str(node.get("fstype") or "").lower()
        ptype = str(node.get("parttype") or "").lower()
        mps = _mountpoints(node)
        if fstype == "vfat" and (ptype == ESP_PARTTYPE or any(m in ("/boot/efi", "/efi") for m in mps)):
            esps.append({
                "Device": node.get("path") or f"/dev/{node.get('name')}",
                "Size": int(node.get("size") or 0),
                "Label": (node.get("label") or "").strip(),
                "Mountpoints": mps,
            })
    return esps


def install_esp(part_dev, efi_src_dir, backup_dir, replace_boot=False, register_uefi=False):
    """Copy EFI/OC (and optionally BOOTx64.efi) to an internal FAT32 ESP with a full backup of existing EFI/.

    When register_uefi=True, also attempts to add an 'OpenCore' entry via efibootmgr if not already present.
    """
    return run_helper([
        "install-esp", part_dev, os.path.abspath(efi_src_dir), os.path.abspath(backup_dir),
        str(os.getuid()), str(os.getgid()),
        "1" if replace_boot else "0",
        "1" if register_uefi else "0",
    ], timeout=180)


def same_stick(disk, ident):
    """True when the freshly listed disk still matches the picked one (device, serial/size/model)."""
    if not disk or not ident:
        return False
    if disk.get("Device") == ident.get("Device") and disk.get("Size") == ident.get("Size") and \
            (not ident.get("SerialNumber") or disk.get("SerialNumber") == ident.get("SerialNumber")):
        return True
    if ident.get("SerialNumber") and disk.get("SerialNumber") == ident.get("SerialNumber") and \
            disk.get("Size") == ident.get("Size"):
        return True
    return bool(not ident.get("SerialNumber") and disk.get("FriendlyName") == ident.get("FriendlyName")
                and disk.get("Size") == ident.get("Size"))


def find_stick(ident):
    """Look the picked stick up again after re-enumeration; None unless exactly one disk matches."""
    try:
        current = list_disks()
    except UsbError:
        return None
    hits = [d for d in current if same_stick(d, ident)]
    return hits[0] if len(hits) == 1 else None
