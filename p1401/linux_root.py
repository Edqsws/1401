"""Root-side operations for 1401 on Linux.  Invoked through linux_root_helper.py with pkexec.

The helper re-validates every target itself: the GUI is not trusted with a disk path.  It only ever formats
a whole USB disk that does not hold a system mount, and it chowns scan output back to the requesting user.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

from . import linux_usb


class HelperError(RuntimeError):
    pass


def _run(cmd, timeout=120, check=True):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise HelperError(f"{os.path.basename(cmd[0])} failed (exit {p.returncode}): "
                          + ((p.stderr or p.stdout or "").strip()[-500:]))
    return p


def _chown_tree(path, uid, gid):
    for root, dirs, files in os.walk(path):
        for name in [root] + [os.path.join(root, n) for n in dirs + files]:
            try:
                os.lchown(name, uid, gid)
            except OSError:
                pass


def _scan(args):
    out_dir, uid, gid = args[0], int(args[1]), int(args[2])
    if os.geteuid() != 0:
        raise HelperError("scanning on Linux needs root to read /sys/firmware/acpi/tables")
    from . import scan as scan_mod  # noqa: PLC0415
    os.makedirs(os.path.dirname(out_dir), exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    if os.path.exists(os.path.join(out_dir, "Report.json")) or os.path.exists(os.path.join(out_dir, "scan-partial.json")):
        raise HelperError(f"refusing to scan into a folder that already has scan output: {out_dir}")
    try:
        scan_mod.scan(out_dir)
    finally:
        # even a partial/failed scan must stay editable/deletable by its owner
        _chown_tree(out_dir, uid, gid)
    return {"ok": True, "out_dir": out_dir}


def validate_target(device, allow_large=False):
    """Check that device is a whole USB disk safe to erase.  Returns its block name and size in bytes."""
    if not isinstance(device, str) or not re.fullmatch(r"/dev/[A-Za-z0-9._-]+", device):
        raise HelperError(f"invalid disk path: {device!r}")
    name = os.path.basename(device)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise HelperError(f"invalid disk name: {name!r}")
    if not os.path.exists(device):
        raise HelperError(f"disk does not exist: {device}")
    if not os.path.isdir(os.path.join("/sys/block", name)):
        raise HelperError(f"not a whole block disk (partitions cannot be picked): {device}")
    if not os.path.exists(os.path.join(device)):
        raise HelperError(f"disk node is missing: {device}")
    tran = subprocess.run(["lsblk", "-dno", "TRAN", device], capture_output=True, text=True).stdout.strip()
    if not linux_usb._is_usb(name, tran):
        raise HelperError(f"refusing {device}: not a USB disk (bus: {tran or 'unknown'})")
    try:
        size = int(open(f"/sys/block/{name}/size", encoding="utf-8").read().strip()) * 512
    except (OSError, ValueError) as e:
        raise HelperError(f"cannot read the size of {device}: {e}") from None
    if size < linux_usb.MIN_DISK:
        raise HelperError(f"refusing {device}: too small ({size / linux_usb.GiB:.1f} GiB)")
    if size > linux_usb.MAX_DISK and not allow_large:
        raise HelperError(f"refusing {device}: {size / linux_usb.GiB:.0f} GiB is larger than any ordinary USB stick "
                          "(confirm it is not a backup drive first)")
    ro = _read_bool(f"/sys/block/{name}/ro")
    if ro:
        raise HelperError(f"refusing {device}: the disk is marked read-only")
    # Refuse if any partition of this disk is a system mount or swap.  This is the hard guard against ever
    # touching the disk Linux runs from (or a mounted home/data filesystem that carries a system path).
    p = _run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,MOUNTPOINTS,FSTYPE", device], timeout=30)
    try:
        data = json.loads(p.stdout or "{}").get("blockdevices", [])
    except ValueError:
        raise HelperError("lsblk output could not be read while checking the disk") from None
    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk(n.get("children") or [])
    for node in walk(data):
        for mp in (node.get("mountpoints") or []):
            if mp in linux_usb.SYSTEM_MOUNTS or mp == "[SWAP]":
                raise HelperError(f"refusing {device}: it carries the system mount {mp}")
        if node.get("fstype") == "swap":
            raise HelperError(f"refusing {device}: it carries active swap")
    for source, mp, fstype in linux_usb._mounts():
        base = os.path.basename(source)
        if base == name or base.startswith(name + "p") or re.fullmatch(re.escape(name) + r"\d+", base):
            if mp in linux_usb.SYSTEM_MOUNTS or fstype == "swap":
                raise HelperError(f"refusing {device}: it is mounted at a system path ({mp})")
    return name, size


def _read_bool(path):
    try:
        return open(path, encoding="utf-8").read().strip() in ("1", "true", "True")
    except OSError:
        return False


def _partition_nodes(device, name):
    p = _run(["lsblk", "-nr", "-o", "PATH,TYPE", device], timeout=30, check=False)
    parts = []
    for line in (p.stdout or "").splitlines():
        bits = line.split()
        if len(bits) >= 2 and bits[1] == "part":
            parts.append(bits[0])
    return parts


def _unmount_disk(device, name):
    """Unmount every mount on this disk (only after the user confirmed), and swapoff its swap partitions."""
    mounted = []
    for source, mp, fstype in linux_usb._mounts():
        base = os.path.basename(source)
        if base == name or base.startswith(name + "p") or re.fullmatch(re.escape(name) + r"\d+", base):
            mounted.append((source, mp, fstype))
    for source, mp, fstype in mounted:
        if fstype == "swap":
            subprocess.run(["swapoff", source], capture_output=True, timeout=60)
            continue
        for args in (["umount", mp], ["umount", "-l", mp]):
            p = subprocess.run(args, capture_output=True, text=True, timeout=60)
            if p.returncode == 0:
                break
        else:
            raise HelperError(f"could not unmount {mp} on {device}: {p.stderr.strip()[:200]}")
    # also unmount any partitions the mount table did not show as /dev/... (e.g. /dev/disk/by-uuid)
    for part in _partition_nodes(device, name):
        for mp in linux_usb._mounts():
            if os.path.realpath(mp[0]) == os.path.realpath(part):
                subprocess.run(["umount", mp[1]], capture_output=True, timeout=60)


def _format_mount(args):
    device, mountpoint, uid, gid, label = args[0], os.path.abspath(args[1]), int(args[2]), int(args[3]), args[4]
    allow_large = len(args) > 5 and str(args[5]).strip().lower() in ("1", "true", "yes")
    full_mode = len(args) > 6 and str(args[6]).strip().lower() in ("1", "true", "yes")
    data_mountpoint = os.path.abspath(args[7]) if (full_mode and len(args) > 7 and args[7]) else ""
    if os.geteuid() != 0:
        raise HelperError("formatting a USB disk needs root")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,11}", label):
        label = linux_usb.LABEL
    name, size = validate_target(device, allow_large=allow_large)
    if full_mode:
        from . import fullinstaller  # noqa: PLC0415
        fullinstaller.check_stick(size)
        if not shutil.which("mkfs.exfat"):
            raise HelperError("mkfs.exfat is missing; install exfatprogs to create an offline full-installer stick")
    _unmount_disk(device, name)
    # Wipe the start of the disk so old MBR/GPT signatures and filesystem superblocks cannot confuse firmware or
    # the kernel's partition re-read.  4 MiB is enough for every partition table and FAT/NTFS boot area.
    _run(["dd", "if=/dev/zero", f"of={device}", "bs=1M", "count=4", "conv=fsync", "status=none"], timeout=120)
    _run(["wipefs", "-a", "-f", device], timeout=60, check=False)
    subprocess.run(["blockdev", "--rereadpt", device], capture_output=True, timeout=30)
    if full_mode:
        # Dual-partition layout matching Windows 1401 fullinstaller.py:
        #   part 1: 2 GiB active FAT32 (1401) for OpenCore, recovery, NullMoth/
        #   part 2: remaining space exFAT (NMINSTALL) for InstallAssistant.pkg (17-19 GB)
        _run(["parted", "-s", device, "mklabel", "msdos",
              "mkpart", "primary", "fat32", "1MiB", "2049MiB",
              "set", "1", "boot", "on",
              "mkpart", "primary", "ntfs", "2049MiB", "100%"], timeout=120)
    else:
        # Same layout as 1401's Windows writer: MBR, one active FAT32 partition of min(size - 64 MiB, 16 GiB), the
        # remainder left unallocated.  A 16 GiB cap keeps the volume valid for every firmware and macOS version.
        part_bytes = min(size - 64 * (1 << 20), linux_usb.PART_CAP)
        part_mib = max(64, part_bytes // (1 << 20))
        end = f"{1 + part_mib}MiB"
        _run(["parted", "-s", device, "mklabel", "msdos",
              "mkpart", "primary", "fat32", "1MiB", end,
              "set", "1", "boot", "on"], timeout=120)
    subprocess.run(["partprobe", device], capture_output=True, timeout=60)
    subprocess.run(["blockdev", "--rereadpt", device], capture_output=True, timeout=30)
    if shutil.which("udevadm"):
        subprocess.run(["udevadm", "settle", "--timeout=10"], capture_output=True, timeout=20)
    want_parts = 2 if full_mode else 1
    parts = []
    for _ in range(80):
        parts = _partition_nodes(device, name)
        if len(parts) >= want_parts and all(os.path.exists(p) for p in parts[:want_parts]):
            break
        time.sleep(0.25)
    if len(parts) < want_parts or not all(os.path.exists(p) for p in parts[:want_parts]):
        raise HelperError(f"the stick was erased but its new partition(s) did not appear ({device}). "
                          "Unplug the stick, plug it into another USB port and write again.")
    part = parts[0]
    _run(["mkfs.vfat", "-F", "32", "-n", label, part], timeout=300)
    os.makedirs(mountpoint, mode=0o755, exist_ok=True)
    if os.path.ismount(mountpoint):
        raise HelperError(f"mount point is already in use: {mountpoint}")
    _run(["mount", "-t", "vfat", "-o", f"uid={uid},gid={gid},umask=0022,utf8,flush", part, mountpoint], timeout=120)
    if not os.path.ismount(mountpoint):
        raise HelperError(f"the stick was formatted but did not mount at {mountpoint}")
    out = {"ok": True, "device": device, "partition": part, "mountpoint": mountpoint, "label": label, "size": size}
    if full_mode:
        part2 = parts[1]
        try:
            _run(["mkfs.exfat", "-L", "NMINSTALL", part2], timeout=300)
            os.makedirs(data_mountpoint, mode=0o755, exist_ok=True)
            if os.path.ismount(data_mountpoint):
                raise HelperError(f"data mount point is already in use: {data_mountpoint}")
            _run(["mount", "-t", "exfat", "-o", f"uid={uid},gid={gid},umask=0022", part2, data_mountpoint], timeout=120)
            if not os.path.ismount(data_mountpoint):
                raise HelperError(f"the exFAT data partition did not mount at {data_mountpoint}")
        except Exception:
            subprocess.run(["umount", mountpoint], capture_output=True, timeout=60)
            raise
        out["data_partition"] = part2
        out["data_mountpoint"] = data_mountpoint
    return out


def _unmount(args):
    mountpoint = os.path.abspath(args[0])
    if os.geteuid() != 0:
        raise HelperError("unmounting the stick needs root")
    if not os.path.ismount(mountpoint):
        return {"ok": True, "mountpoint": mountpoint, "already_unmounted": True}
    subprocess.run(["sync"], timeout=120)
    last = None
    for attempt in range(5):
        p = subprocess.run(["umount", mountpoint], capture_output=True, text=True, timeout=60)
        if p.returncode == 0:
            break
        last = p
        time.sleep(1)
        subprocess.run(["sync"], timeout=120)
    else:
        # one last lazy unmount, then report if even that failed
        p = subprocess.run(["umount", "-l", mountpoint], capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            raise HelperError(f"could not unmount the stick at {mountpoint}: "
                              + ((last.stderr if last else p.stderr) or "").strip()[:300])
    try:
        os.rmdir(mountpoint)
    except OSError:
        pass
    return {"ok": True, "mountpoint": mountpoint}


def _register_uefi_opencore(part_dev):
    """Best-effort UEFI NVRAM entry for OpenCore via efibootmgr. Never raises on non-fatal firmware limits."""
    if not os.path.isdir("/sys/firmware/efi"):
        return {"status": "not_uefi", "note": "System is not booted in UEFI mode."}
    if not shutil.which("efibootmgr"):
        return {"status": "missing_tool", "note": "efibootmgr is not installed."}
    try:
        cur = subprocess.run(["efibootmgr", "-v"], capture_output=True, text=True, timeout=20)
        if cur.returncode == 0 and "\\efi\\oc\\opencore.efi" in (cur.stdout or "").lower():
            return {"status": "already_exists", "note": "OpenCore UEFI entry already exists."}
        info = subprocess.run(["lsblk", "-no", "PKNAME,PARTN", part_dev],
                              capture_output=True, text=True, timeout=20)
        parts = (info.stdout or "").strip().split()
        if info.returncode != 0 or len(parts) < 2:
            return {"status": "error", "note": f"Could not determine parent disk/partition for {part_dev}."}
        disk_dev = f"/dev/{parts[0]}"
        part_num = parts[1]
        p = subprocess.run(
            ["efibootmgr", "--create", "--disk", disk_dev, "--part", part_num,
             "--label", "OpenCore", "--loader", r"\EFI\OC\OpenCore.efi"],
            capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            return {"status": "error", "note": (p.stderr or p.stdout or "efibootmgr failed").strip()[:240]}
        return {"status": "created", "disk": disk_dev, "part": part_num, "note": "Added OpenCore entry to UEFI boot menu."}
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "note": f"{type(e).__name__}: {e}"}


def _install_esp(args):
    part_dev, efi_src, backup_root, uid, gid = (
        args[0], os.path.abspath(args[1]), os.path.abspath(args[2]), int(args[3]), int(args[4]))
    replace_boot = len(args) > 5 and str(args[5]).strip().lower() in ("1", "true", "yes")
    register_uefi = len(args) > 6 and str(args[6]).strip().lower() in ("1", "true", "yes")
    if os.geteuid() != 0:
        raise HelperError("updating an EFI System Partition needs root")
    if not isinstance(part_dev, str) or not re.fullmatch(r"/dev/[A-Za-z0-9._-]+", part_dev) or not os.path.exists(part_dev):
        raise HelperError(f"invalid ESP partition: {part_dev!r}")
    p = _run(["lsblk", "-dno", "TYPE,FSTYPE", part_dev], timeout=20)
    bits = (p.stdout or "").split()
    if len(bits) < 2 or bits[0] != "part" or bits[1].lower() != "vfat":
        raise HelperError(f"refusing {part_dev}: expected a FAT32 partition (got {p.stdout.strip()!r})")
    if not os.path.isfile(os.path.join(efi_src, "OC", "config.plist")):
        raise HelperError(f"source EFI/OC/config.plist missing under {efi_src}")

    # Reuse existing mount point when already mounted; otherwise mount temporarily.
    existing_mp = ""
    for src, mp, _fs in linux_usb._mounts():
        if os.path.realpath(src) == os.path.realpath(part_dev):
            existing_mp = mp
            break
    temp_mp = ""
    mp = existing_mp
    try:
        if not mp:
            temp_mp = f"/tmp/1401-esp-{os.getpid()}-{int(time.time())}"
            os.makedirs(temp_mp, mode=0o755, exist_ok=True)
            _run(["mount", "-t", "vfat", part_dev, temp_mp], timeout=60)
            mp = temp_mp
        esp_efi = os.path.join(mp, "EFI")
        os.makedirs(esp_efi, exist_ok=True)
        backup_path = ""
        if os.path.isdir(esp_efi) and os.listdir(esp_efi):
            os.makedirs(backup_root, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup_path = os.path.join(backup_root, f"EFI-backup-{os.path.basename(part_dev)}-{stamp}")
            shutil.copytree(esp_efi, backup_path, dirs_exist_ok=True)
            _chown_tree(backup_path, uid, gid)

        dst_oc = os.path.join(esp_efi, "OC")
        stage_oc = os.path.join(esp_efi, "OC.1401-new")
        if os.path.exists(stage_oc):
            shutil.rmtree(stage_oc)
        shutil.copytree(os.path.join(efi_src, "OC"), stage_oc)
        if os.path.exists(dst_oc):
            shutil.rmtree(dst_oc)
        os.replace(stage_oc, dst_oc)

        boot_src = os.path.join(efi_src, "BOOT", "BOOTx64.efi")
        copied_boot = False
        if replace_boot and os.path.isfile(boot_src):
            boot_dir = os.path.join(esp_efi, "BOOT")
            os.makedirs(boot_dir, exist_ok=True)
            shutil.copy2(boot_src, os.path.join(boot_dir, "BOOTx64.efi"))
            copied_boot = True
        subprocess.run(["sync"], timeout=120)
        uefi = _register_uefi_opencore(part_dev) if register_uefi else None
        return {"ok": True, "partition": part_dev, "mountpoint": mp, "backup": backup_path,
                "copied_boot": copied_boot, "uefi": uefi}
    finally:
        if temp_mp:
            subprocess.run(["umount", temp_mp], capture_output=True, timeout=60)
            try:
                os.rmdir(temp_mp)
            except OSError:
                pass


COMMANDS = {"scan": _scan, "format-mount": _format_mount, "unmount": _unmount, "install-esp": _install_esp}


def main(argv):
    try:
        if not argv or argv[0] not in COMMANDS:
            raise HelperError("usage: linux_root_helper.py scan|format-mount|unmount|install-esp ...")
        cmd = COMMANDS[argv[0]]
        data = cmd(argv[1:])
    except Exception as e:  # noqa: BLE001 - the GUI shows the exact reason in a JSON line
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}), flush=True)
        return 1
    print(json.dumps(data), flush=True)
    return 0
