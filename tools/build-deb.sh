#!/bin/sh
# Build a lightweight Debian/Ubuntu .deb package for 1401 Linux edition.
# Usage: ./tools/build-deb.sh [version] [output-path]
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VER=${1:-"3.4.2-linux.6"}
OUT=${2:-"$HERE/dist/1401-linux_${VER}_all.deb"}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

if ! command -v dpkg-deb >/dev/null 2>&1; then
  echo "error: dpkg-deb not found (install dpkg on Debian/Ubuntu)" >&2
  exit 1
fi

PKG="$WORK/pkg"
mkdir -p "$PKG/DEBIAN" "$PKG/usr/share/1401" "$PKG/usr/bin" "$PKG/usr/share/applications" "$(dirname -- "$OUT")"

for item in p1401 linux_root_helper.py 1401-linux LICENSE NOTICE.md README-LINUX.md README.ru.md; do
  [ -e "$HERE/$item" ] && cp -a "$HERE/$item" "$PKG/usr/share/1401/"
done
[ -d "$HERE/upstream" ] && cp -a "$HERE/upstream" "$PKG/usr/share/1401/"
chmod 755 "$PKG/usr/share/1401/1401-linux" "$PKG/usr/share/1401/linux_root_helper.py"
ln -s /usr/share/1401/1401-linux "$PKG/usr/bin/1401-linux"

cat > "$PKG/usr/share/applications/1401-linux.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=1401 Assistant
Name[ru]=Помощник 1401
Comment=Install macOS on your PC from Linux
Comment[ru]=Установка macOS на ваш ПК из Linux
Exec=/usr/bin/1401-linux
Icon=/usr/share/1401/p1401/moth-mark.jpg
Terminal=false
Categories=System;Utility;
StartupNotify=true
EOF

cat > "$PKG/DEBIAN/control" <<EOF
Package: 1401-linux
Version: $VER
Section: utils
Priority: optional
Architecture: all
Depends: python3, python3-tk, python3-pil, parted, dosfstools, util-linux, policykit-1
Maintainer: Edqsws <https://github.com/Edqsws/1401>
Description: Install macOS on your PC from Linux (native Tkinter port of 1401)
 Native Linux edition of 1401 with English/Russian UI, built-in NullMothDark
 OpenCanopy theme, boot-log autofix, and osrecovery.apple.com HTTP 403 fix.
EOF

dpkg-deb --build --root-owner-group "$PKG" "$OUT"
echo "Built $OUT"
