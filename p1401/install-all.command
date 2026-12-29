#!/bin/bash
# 1401 (Linux edition): post-install helper for macOS.
# Run on macOS after installing: double-click this file or run
#     bash /Volumes/1401/NullMoth/install-all.command
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
STICK_ROOT="$(cd "$HERE/.." && pwd)"

say() { printf '\n\033[1;36m[1401]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[1401]\033[0m %s\n' "$*"; }
ask() {
  local prompt="$1"
  local reply=""
  printf '%s [y/N]: ' "$prompt"
  read -r reply || true
  case "$reply" in
    y|Y|yes|YES|д|Д|да|ДА) return 0 ;;
    *) return 1 ;;
  esac
}

say "1401 post-install helper (Linux edition)"
echo "Stick folder: $STICK_ROOT"

# If running inside macOS Recovery (no full desktop), guide the user to the right script.
if [ ! -e "/private/var/db/.AppleSetupDone" ] && [ -d "/System/Installation" ]; then
  warn "You appear to be inside macOS Recovery."
  if [ -f "$HERE/finish-setup.sh" ]; then
    echo "After macOS finishes installing, run:"
    echo "  sh \"$HERE/finish-setup.sh\""
  fi
  echo "If you have an offline NMINSTALL partition on this stick, run:"
  echo "  diskutil mount \"\$(diskutil list | awk '/NMINSTALL/ {print \$NF; exit}')\""
  echo "  bash /Volumes/NMINSTALL/Install-macOS-from-this-disk.sh \"Macintosh HD\""
  exit 0
fi

# Step 1: Launch 1401.app for the NullMoth NVIDIA driver when present.
if [ -d "$HERE/1401.app" ]; then
  say "Step 1/3: NullMoth NVIDIA driver (1401.app)"
  if ask "Open 1401.app now to install/update the NVIDIA driver?"; then
    open "$HERE/1401.app" || warn "Could not launch 1401.app automatically; open it manually from $HERE."
    echo "Finish the driver installation in 1401.app, then come back here and press Enter."
    read -r _ || true
  fi
elif [ -f "$HERE/nullmoth-nvidia-"*.tar.gz ] 2>/dev/null; then
  warn "Found NullMoth driver archive in $HERE (no unpacked 1401.app). Unzip 1401-Mac-*.zip in $HERE and run it."
else
  say "Step 1/3: No NullMoth driver package on this stick — skipping."
fi

# Step 2: Copy EFI/OC from this stick to an internal EFI System Partition (with full backup).
say "Step 2/3: Copy EFI/OC to your internal disk (so you can boot without the USB stick)"
ESP_DEV=""
ESP_MP=""
if [ -d "$STICK_ROOT/EFI/OC" ] && ask "Copy EFI/OC from this stick to an internal EFI partition (with backup)?"; then
  echo ""
  diskutil list
  echo ""
  printf "Enter the target EFI partition identifier (e.g. disk0s1, or Enter to skip): "
  read -r ESP_DEV || true
  if [ -n "$ESP_DEV" ]; then
    sudo diskutil mount "$ESP_DEV" >/dev/null 2>&1 || true
    ESP_MP=$(diskutil info "$ESP_DEV" 2>/dev/null | sed -n 's/^ *Mount Point: *//p')
    if [ -z "$ESP_MP" ] || [ ! -d "$ESP_MP" ]; then
      warn "Could not mount $ESP_DEV — skipping EFI copy."
      ESP_DEV=""
    else
      BACKUP="$HOME/Desktop/EFI-backup-$(date +%Y%m%d-%H%M%S)"
      if [ -d "$ESP_MP/EFI" ]; then
        mkdir -p "$BACKUP"
        cp -a "$ESP_MP/EFI/." "$BACKUP/" && say "Backed up existing EFI/ to $BACKUP"
      fi
      mkdir -p "$ESP_MP/EFI"
      rm -rf "$ESP_MP/EFI/OC.1401-new"
      if cp -a "$STICK_ROOT/EFI/OC" "$ESP_MP/EFI/OC.1401-new"; then
        rm -rf "$ESP_MP/EFI/OC"
        mv "$ESP_MP/EFI/OC.1401-new" "$ESP_MP/EFI/OC"
        if [ -f "$STICK_ROOT/EFI/BOOT/BOOTx64.efi" ] && ask "Also copy EFI/BOOT/BOOTx64.efi? (Skip this if you dual-boot Linux or Windows!)"; then
          mkdir -p "$ESP_MP/EFI/BOOT"
          cp -a "$STICK_ROOT/EFI/BOOT/BOOTx64.efi" "$ESP_MP/EFI/BOOT/BOOTx64.efi"
        fi
        sync
        say "Copied EFI/OC to $ESP_MP/EFI/OC (existing Windows/Linux bootloaders left untouched)."
      else
        rm -rf "$ESP_MP/EFI/OC.1401-new"
        warn "Failed to copy EFI/OC (existing EFI/OC left untouched)."
        ESP_MP=""
      fi
    fi
  fi
fi

# Step 3: Optionally disable verbose (-v) for a clean Apple-logo boot.
PLIST=""
if [ -n "$ESP_MP" ] && [ -f "$ESP_MP/EFI/OC/config.plist" ]; then
  PLIST="$ESP_MP/EFI/OC/config.plist"
fi
if [ -n "$PLIST" ] && [ -x /usr/libexec/PlistBuddy ]; then
  say "Step 3/3: Quiet boot (remove -v boot text)"
  CURRENT_ARGS=$(/usr/libexec/PlistBuddy -c "Print :NVRAM:Add:7C436110-AB2A-4BBB-A880-FE41995C9F82:boot-args" "$PLIST" 2>/dev/null || echo "")
  case " $CURRENT_ARGS " in
    *" -v "*)
      if ask "Remove -v from $PLIST for a clean Apple-logo boot? (Only if macOS already boots reliably!)"; then
        cp -p "$PLIST" "${PLIST}.bak"
        NEW_ARGS=$(printf '%s' "$CURRENT_ARGS" | tr ' ' '\n' | grep -vx -- '-v' | tr '\n' ' ' | sed 's/ *$//')
        /usr/libexec/PlistBuddy -c "Set :NVRAM:Add:7C436110-AB2A-4BBB-A880-FE41995C9F82:boot-args $NEW_ARGS" "$PLIST" \
          && say "Updated boot-args (backup: ${PLIST}.bak)" \
          || { warn "Failed to update boot-args; restoring backup."; cp -p "${PLIST}.bak" "$PLIST"; }
      fi
      ;;
    *)
      echo "Verbose flag (-v) is already off."
      ;;
  esac
fi

say "All done! Keep the USB stick handy until you have tested booting from the internal disk once."
