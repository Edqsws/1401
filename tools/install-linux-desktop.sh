#!/bin/sh
# Install a desktop shortcut for the 1401 Linux Assistant from this checkout.
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS"
cat > "$APPS/1401.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=1401 Assistant
Name[ru]=Помощник 1401
Comment=Install macOS on the PC you already own (Linux edition)
Comment[ru]=Установка macOS на ваш ПК (версия для Linux)
Exec=$HERE/1401-linux
Icon=$HERE/p1401/moth-mark.jpg
Terminal=false
Categories=Utility;
StartupNotify=true
DESKTOP
printf 'Installed %s\n' "$APPS/1401.desktop"
