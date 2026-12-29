#!/bin/sh
# One-click dependency installer for 1401 Linux edition (Arch/CachyOS, Debian/Ubuntu, Fedora).
set -eu

if command -v pacman >/dev/null 2>&1; then
  echo "Detected pacman (Arch / CachyOS)"
  sudo pacman -S --needed python tk python-pillow parted dosfstools util-linux polkit
elif command -v apt-get >/dev/null 2>&1; then
  echo "Detected apt-get (Debian / Ubuntu)"
  sudo apt-get update
  sudo apt-get install -y python3 python3-tk python3-pil parted dosfstools util-linux policykit-1
elif command -v dnf >/dev/null 2>&1; then
  echo "Detected dnf (Fedora)"
  sudo dnf install -y python3 python3-tkinter python3-pillow parted dosfstools util-linux polkit
else
  echo "Unsupported package manager. Install manually: python3, tkinter, pillow, parted, dosfstools, util-linux, polkit." >&2
  exit 1
fi

echo "All dependencies installed! Run ./1401-linux to start."
