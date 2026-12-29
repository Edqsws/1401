"""Writes a 1401 macOS installer USB stick on Linux.

The Windows writer (usbwriter.py) uses PowerShell/MSFT_Disk and refuses to run elsewhere.  This Linux path keeps
the same payload and checks, but swaps only the disk operations:
  1. validate the EFI and its build-bound machine profile;
  2. ask Apple about the recovery image and preflight the signed chunklist BEFORE touching the stick;
  3. download the recovery image to the PC cache (resumable, chunk-verified);
  4. format + mount the USB stick through the root helper;
  5. call usbwriter._write_payload, which copies the image and EFI, verifies every written byte, stages the
     NullMoth NVIDIA driver and firmware when the build needs it, writes machine profile and finish-setup.sh;
  6. copy the bundled 1401 Mac companion app onto the stick;
  7. sync and unmount.
"""
import hashlib
import json
import os
import re
import shutil
import tempfile
import time

from . import apple, fullinstaller, legacy, linux_usb, machine_handoff, nullmoth, usbwriter, validate
from .linux_usb import UsbError

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)


def _package_root():
    """The folder that may hold the bundled NullMoth/ payload: the package root for the Windows layout
    (<pkg>/engine/app/p1401), or the checkout root for the fork layout (<repo>/p1401)."""
    if os.path.basename(APP) == "app" and os.path.basename(os.path.dirname(APP)) == "engine":
        return os.path.dirname(os.path.dirname(APP))
    return APP


PACKAGE_ROOT = _package_root()
MAC_APP_RE = re.compile(r"^1401-Mac-\d+\.\d+(?:\.\d+)?\.zip$")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def darwin_major(version):
    """'24.99.99' -> 24; '25.0.0' -> 25."""
    try:
        return int(str(version).split(".")[0])
    except (TypeError, ValueError):
        raise UsbError(f"the EFI has no usable macOS version marker: {version!r}") from None


def _stage_bundled_driver(build_dir):
    """Put the bundled pinned NullMoth package into build/.cache when it is the exact expected file."""
    src_dir = os.path.join(PACKAGE_ROOT, "NullMoth")
    want_name, want_sha = nullmoth.PACKAGE["name"], nullmoth.PACKAGE["sha256"]
    src = os.path.join(src_dir, want_name)
    if not os.path.isfile(src):
        # a differently named but version-matching package in the folder is not trusted; the writer will download
        return None
    try:
        if _sha256(src) != want_sha:
            return None
    except OSError:
        return None
    cache = os.path.join(build_dir, ".cache")
    os.makedirs(cache, exist_ok=True)
    dst = os.path.join(cache, want_name)
    if not (os.path.isfile(dst) and _sha256(dst) == want_sha):
        shutil.copyfile(src, dst + ".part")
        if _sha256(dst + ".part") != want_sha:
            os.remove(dst + ".part")
            return None
        os.replace(dst + ".part", dst)
    return dst


def _local_cache_info(cache_dir):
    info = apple.local_image(cache_dir)
    if info and not info.get("problem"):
        return info
    return None


CACHE_MARK = ".1401-recovery.json"


def _cached_for_darwin(cache_root, darwin):
    """A complete recovery image already downloaded for this exact Darwin major, if any."""
    if not cache_root or not os.path.isdir(cache_root):
        return None, None
    for name in sorted(os.listdir(cache_root)):
        folder = os.path.join(cache_root, name)
        if not os.path.isdir(folder):
            continue
        try:
            with open(os.path.join(folder, CACHE_MARK), encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            continue
        if meta.get("darwin") != int(darwin):
            continue
        hit = _local_cache_info(folder)
        if hit:
            return hit, folder
    return None, None


def prepare_recovery(darwin, cache_root, log=print, progress=None, recovery_dir=None):
    """Return (info_for_copy, cache_dir_used_or_None).  Downloads/preflights before any disk write."""
    if recovery_dir:
        supplied = apple.local_image(recovery_dir)
        if supplied and not supplied.get("problem"):
            log(f"OK using the local recovery image from {recovery_dir}")
            return supplied, None
        if supplied and supplied.get("problem"):
            log(f"NOTE {supplied['problem']}; asking Apple instead")
    cached, folder = _cached_for_darwin(cache_root, darwin)
    if cached:
        log(f"OK using the cached macOS recovery image for this version in {folder}")
        return cached, folder
    log("STEP asking Apple for the macOS recovery image")
    info = apple.image_info(darwin)
    log(f"OK {info['name']} ({info['product']})")
    product = re.sub(r"[^A-Za-z0-9._-]", "_", str(info.get("product") or "image"))[:80]
    cache_dir = os.path.join(cache_root or tempfile.gettempdir(), product)
    # Same product folder from an earlier run: reuse only when complete and still bound to this version.
    existing = _local_cache_info(cache_dir)
    if existing and os.path.isfile(os.path.join(cache_dir, CACHE_MARK)):
        try:
            with open(os.path.join(cache_dir, CACHE_MARK), encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            meta = {}
        if meta.get("darwin") == int(darwin):
            log(f"OK using the cached macOS recovery image in {cache_dir}")
            return existing, cache_dir
    log("STEP checking that Apple will serve the download (nothing is erased yet)")
    ready = apple.preflight(info)
    log(f"OK Apple is serving {info['name']} ({ready['bytes'] / (1 << 30):.2f} GiB in {ready['chunks']} parts, "
        "signed chunklist verified)")
    os.makedirs(cache_dir, exist_ok=True)

    def dl_progress(done, total):
        if progress:
            progress(done, total, "downloading the macOS recovery image from Apple")
    log("STEP downloading the macOS recovery image to the PC (the stick is still untouched)")
    apple.download_to_cache(info, cache_dir, progress=dl_progress)
    local = apple.local_image(cache_dir)
    if not local or local.get("problem"):
        raise UsbError("the recovery image download finished but its local copy is incomplete: "
                       + (local or {}).get("problem", "unknown error"))
    try:
        with open(os.path.join(cache_dir, CACHE_MARK), "w", encoding="utf-8") as fh:
            json.dump({"darwin": int(darwin), "product": info.get("product"), "name": info.get("name")}, fh)
    except OSError:
        pass
    return local, cache_dir


def _safe_extract_mac_app(zip_path, folder, log=print):
    """Unpack 1401.app beside the zip so the Mac instructions ('open 1401.app') work without a manual unzip.
    Falls back to the zip alone if anything about the archive looks unexpected."""
    import zipfile
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            if not names or not all(n == "1401.app" or n.startswith("1401.app/") for n in names):
                return False
            for info in zf.infolist():
                target = os.path.abspath(os.path.join(folder, info.filename))
                if target != folder and not target.startswith(folder + os.sep):
                    return False
                if info.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info) as src, open(target + ".part", "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(target + ".part", target)
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    try:
                        os.chmod(target, mode)
                    except OSError:
                        pass
        if not os.path.isfile(os.path.join(folder, "1401.app", "Contents", "MacOS", "1401")):
            return False
        log("OK unpacked 1401.app beside the zip on the stick")
        return True
    except Exception as e:  # noqa: BLE001 - the zip alone is still a usable stick
        log(f"NOTE could not unpack 1401.app on Linux ({type(e).__name__}: {e}); unzip {os.path.basename(zip_path)} on the Mac")
        return False


def _copy_mac_app(mount_root, log=print):
    src_dir = os.path.join(PACKAGE_ROOT, "NullMoth")
    if not os.path.isdir(src_dir):
        return []
    copied = []
    for name in sorted(os.listdir(src_dir)):
        if not MAC_APP_RE.fullmatch(name):
            continue
        src = os.path.join(src_dir, name)
        if not os.path.isfile(src):
            continue
        folder = os.path.join(mount_root, "NullMoth")
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, name)
        want = _sha256(src)
        for attempt in range(2):
            shutil.copyfile(src, dst + ".part")
            if _sha256(dst + ".part") == want:
                os.replace(dst + ".part", dst)
                break
            os.remove(dst + ".part")
        else:
            raise UsbError(f"{name} did not read back correctly from the stick; the stick may be failing")
        copied.append(name)
        log(f"OK copied {name} to the stick")
        _safe_extract_mac_app(dst, folder, log=log)
    return copied


INSTALL_ALL_SCRIPT = os.path.join(HERE, "install-all.command")


def _copy_install_all(mount_root, log=print):
    """Place NullMoth/install-all.command on the stick so macOS post-install runs in one click."""
    if not os.path.isfile(INSTALL_ALL_SCRIPT):
        return False
    folder = os.path.join(mount_root, "NullMoth")
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, "install-all.command")
    shutil.copyfile(INSTALL_ALL_SCRIPT, dst + ".part")
    try:
        os.chmod(dst + ".part", 0o755)
    except OSError:
        pass
    os.replace(dst + ".part", dst)
    log("OK copied NullMoth/install-all.command (one-click macOS post-install helper)")
    return True


def _full_cache_meta(folder):
    return os.path.join(folder, ".1401-full-installer.json")


def prepare_full_installer(darwin, cache_root, log=print, progress=None, pkg_path=None):
    """Return (pkg_path, product_dict) for the offline full macOS installer (InstallAssistant.pkg).

    Reuses a supplied or previously verified complete package instead of re-downloading ~17-19 GB.
    """
    major = {24: 15, 25: 26}.get(int(darwin), int(darwin))
    if major not in fullinstaller.CATALOG_URLS:
        raise UsbError(f"offline full installer is available for macOS 15 and 26 only (got macOS {major})")
    if pkg_path:
        if not os.path.isfile(pkg_path):
            raise UsbError(f"InstallAssistant.pkg not found: {pkg_path}")
        log(f"STEP verifying local full installer package {os.path.basename(pkg_path)}")
        fullinstaller.verify_xar(pkg_path, progress=(lambda d, t: progress(d, t, "verifying InstallAssistant.pkg")) if progress else None)
        log("OK local InstallAssistant.pkg verified")
        return pkg_path, {"title": f"macOS {major}", "version": str(major)}

    dest_dir = os.path.join(cache_root or tempfile.gettempdir(), f"full-macos-{major}")
    cached_pkg = os.path.join(dest_dir, fullinstaller.PACKAGE_NAME)
    meta_file = _full_cache_meta(dest_dir)
    if os.path.isfile(cached_pkg) and os.path.isfile(meta_file):
        try:
            with open(meta_file, encoding="utf-8") as fh:
                meta = json.load(fh)
            if meta.get("major") == major and os.path.getsize(cached_pkg) == int(meta.get("size") or 0):
                log(f"OK reusing completed InstallAssistant.pkg from {dest_dir}")
                return cached_pkg, meta.get("product") or {"title": f"macOS {major}", "version": str(major)}
        except (OSError, ValueError):
            pass

    log(f"STEP asking Apple catalog for the full macOS {major} installer")
    product = fullinstaller.latest(major)
    log(f"OK {product.get('title')} {product.get('version')} ({product.get('build')}) — "
        f"{product['size'] / (1 << 30):.1f} GiB")

    def dl_progress(done, total):
        if progress:
            progress(done, total, "downloading the full macOS installer from Apple")

    log("STEP downloading InstallAssistant.pkg to the PC (resumable; the stick is still untouched)")
    pkg = fullinstaller.fetch(product, dest_dir, progress=dl_progress)
    try:
        with open(meta_file, "w", encoding="utf-8") as fh:
            json.dump({"major": major, "size": os.path.getsize(pkg), "product": product}, fh)
    except OSError:
        pass
    log(f"OK verified full installer saved at {pkg}")
    return pkg, product


def write_stick(disk, build_dir, report_path, recovery_info, cache_dir, *, progress=None, log=print,
                arm_apps=False, allow_large=False, recovery_dir=None, cache_root=None, keep_cache=False,
                full_pkg=None, full_product=None):
    """Write the currently built EFI and macOS recovery image to `disk`.  Returns a result dict."""
    ok, why = linux_usb.eligible(disk, allow_large)
    if not ok:
        raise UsbError("refusing: " + "; ".join(why))
    try:
        checked = validate.validate(build_dir)
    except Exception as e:  # noqa: BLE001
        raise UsbError(f"The EFI could not be validated: {type(e).__name__}: {e}") from e
    if not checked.get("ok"):
        reasons = checked.get("invariants") or [checked.get("error") or "The OpenCore configuration did not pass validation."]
        raise UsbError("The EFI must be rebuilt before erasing the stick: " + "; ".join(reasons))
    if report_path and not os.path.isfile(report_path):
        raise UsbError("The scan report this EFI was built from is missing. Scan and build again before erasing the stick.")
    # The scan binding and the EFI hashes are verified before and after the disk is opened.
    try:
        profile = machine_handoff.verified(build_dir, report_path or None)
    except Exception as e:  # noqa: BLE001
        raise UsbError(str(e)) from e
    older = legacy.read_marker(build_dir)
    # darwin comes from the recovery_info / build marker in the GUI; callers pass it in the info's product context.
    # Resolve from the build result if present in the profile.
    darwin = darwin_major(profile.get("macos_version", ""))
    if older and int(older) != int(darwin):
        raise UsbError(f"this EFI was built for {legacy.NAME.get(int(older), older)}; build again for the macOS you "
                       f"want to write, or write {legacy.NAME.get(int(older), older)}. Nothing was erased.")
    _stage_bundled_driver(build_dir)

    # Re-check the picked stick against the fresh disk list just before touching it.
    current = None
    for d in linux_usb.list_disks():
        if linux_usb.same_stick(d, disk):
            current = d
            break
    if current is None:
        raise UsbError("the selected USB stick is no longer attached. Nothing was erased.")
    ok, why = linux_usb.eligible(current, allow_large)
    if not ok:
        raise UsbError("refusing: " + "; ".join(why))

    if full_pkg:
        try:
            fullinstaller.check_stick(int(current.get("Size") or 0))
            if not shutil.which("mkfs.exfat"):
                raise UsbError("mkfs.exfat is missing; install exfatprogs to write an offline full-installer stick.")
        except fullinstaller.FullInstallerError as e:
            raise UsbError(str(e)) from None

    stick_name = f"{current.get('FriendlyName') or 'USB stick'} ({current.get('Device')}, {current.get('Size', 0) / (1 << 30):.1f} GiB)"
    mountpoint = os.path.join(tempfile.gettempdir(), f"1401-stick-{os.getuid()}-{os.getpid()}")
    data_mountpoint = (mountpoint + "-data") if full_pkg else None
    log(f"STEP erasing and writing {stick_name}")
    mounted = False
    data_mounted = False
    try:
        if full_pkg:
            mountpoint, data_mountpoint = linux_usb.format_mount(
                current, mountpoint, allow_large=allow_large, data_mountpoint=data_mountpoint)
            mounted = True
            data_mounted = True
            log(f"OK formatted dual-partition stick: {mountpoint} (FAT32 2 GiB) + {data_mountpoint} (exFAT NMINSTALL)")
        else:
            linux_usb.format_mount(current, mountpoint, allow_large=allow_large)
            mounted = True
            log(f"OK formatted and mounted the stick at {mountpoint}")
        opt_in = machine_handoff.opt_in(arm_apps=arm_apps)
        log("STEP copying EFI, recovery image and drivers to the stick")
        res = usbwriter._write_payload(mountpoint, build_dir, recovery_info, progress, profile,
                                       stick=stick_name, opt_in=opt_in)
        if progress:
            progress(0, 0, "copying 1401 Mac companion app to the stick")
        log("STEP copying 1401 Mac companion app to the stick")
        _copy_mac_app(mountpoint, log=log)
        _copy_install_all(mountpoint, log=log)
        if full_pkg and data_mountpoint:
            log(f"STEP copying InstallAssistant.pkg to {fullinstaller.LABEL} partition and verifying SHA-256")
            def pkg_prog(done, total):
                if progress:
                    progress(done, total, "copying InstallAssistant.pkg to NMINSTALL")
            fullinstaller.place(data_mountpoint, full_pkg, full_product or {"title": "macOS", "version": ""},
                                progress=pkg_prog)
            log(f"OK full macOS installer placed on {fullinstaller.LABEL} (verified readback SHA-256)")
        if progress:
            progress(0, 0, "flushing writes to the stick (this can take a minute)")
        log("STEP flushing writes to the stick (this can take a minute)")
        try:
            os.sync()
        except AttributeError:
            pass
        log("OK every file was read back from the stick and matched the build")
    finally:
        if data_mounted and data_mountpoint:
            try:
                linux_usb.unmount(data_mountpoint)
                log(f"OK unmounted {fullinstaller.LABEL} partition")
            except Exception as e:  # noqa: BLE001
                log(f"WARN could not unmount {fullinstaller.LABEL} cleanly: {e}")
        if mounted:
            try:
                if progress:
                    progress(0, 0, "unmounting the stick")
                log("STEP unmounting the stick")
                linux_usb.unmount(mountpoint)
                log("OK the stick is unmounted and safe to remove")
            except Exception as e:  # noqa: BLE001 - keep the original write error if there was one
                log(f"WARN could not unmount the stick cleanly: {e}")
    if cache_dir and not keep_cache:
        shutil.rmtree(cache_dir, ignore_errors=True)
    elif cache_dir and keep_cache:
        log(f"OK kept recovery cache at {cache_dir}")
    return {"root": mountpoint, "stick": stick_name, "device": current.get("Device"), "nullmoth": res.get("nullmoth"),
            "copied_mac_app": True, "full_installer": bool(full_pkg)}
