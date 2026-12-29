#!/bin/sh
# Build a lightweight standalone 1401-Linux-x86_64.AppImage from this checkout.
# Usage: ./tools/build-appimage.sh [output-path]
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=${1:-"$HERE/dist/1401-Linux-x86_64.AppImage"}
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

APPDIR="$WORK/1401.AppDir"
mkdir -p "$APPDIR/usr/share/1401" "$(dirname -- "$OUT")"

# Copy the app runtime payload (excluding tests/git/dist)
for item in p1401 linux_root_helper.py 1401-linux LICENSE NOTICE.md README-LINUX.md README.ru.md; do
  if [ -e "$HERE/$item" ]; then
    cp -a "$HERE/$item" "$APPDIR/usr/share/1401/"
  fi
done
# Copy upstream engine scripts when present
if [ -d "$HERE/upstream" ]; then
  cp -a "$HERE/upstream" "$APPDIR/usr/share/1401/"
fi

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
set -eu
APPDIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SRC="$APPDIR/usr/share/1401"
RUNTIME="${XDG_CACHE_HOME:-$HOME/.cache}/1401/appimage-runtime"
# Stage outside the AppImage FUSE mount so root (pkexec) can read linux_root_helper.py and p1401/.
STAMP_FILE="$RUNTIME/.stamp"
SRC_ID="${APPIMAGE:-$SRC}:$(stat -c %Y "$APPIMAGE" 2>/dev/null || echo 0)"
if [ ! -f "$STAMP_FILE" ] || [ "$(cat "$STAMP_FILE" 2>/dev/null || true)" != "$SRC_ID" ]; then
  rm -rf "$RUNTIME"
  mkdir -p "$RUNTIME"
  cp -a "$SRC"/. "$RUNTIME/"
  printf '%s' "$SRC_ID" > "$STAMP_FILE"
fi
export PYTHONPATH="$RUNTIME${PYTHONPATH:+:$PYTHONPATH}"
# Prefer native GTK4 + libadwaita UI; fall back to Tkinter (or force with A1401_UI=tk).
if [ "${A1401_UI:-auto}" != "tk" ] && python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1"); from gi.repository import Gtk, Adw' 2>/dev/null; then
  exec python3 -m p1401.linux_gtk "$@"
fi
exec python3 -m p1401.linux_app "$@"
EOF
chmod +x "$APPDIR/AppRun"

cat > "$APPDIR/1401.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=1401 Assistant
Comment=Install macOS on your PC from Linux
Exec=AppRun
Icon=1401
Categories=System;Utility;
Terminal=false
EOF

python3 - "$HERE/p1401/moth-mark.jpg" "$APPDIR/1401.png" <<'PY'
import sys
from pathlib import Path
src, dst = Path(sys.argv[1]), Path(sys.argv[2])
try:
    from PIL import Image
    Image.open(src).resize((256, 256)).save(dst, "PNG")
except Exception:
    # Minimal 1x1 teal PNG fallback when Pillow is absent in build environment
    import base64
    dst.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    ))
PY

APPIMAGETOOL=${APPIMAGETOOL:-appimagetool}
if ! command -v "$APPIMAGETOOL" >/dev/null 2>&1; then
  echo "error: appimagetool not found in PATH (set APPIMAGETOOL=/path/to/appimagetool)" >&2
  exit 1
fi

ARCH=x86_64 "$APPIMAGETOOL" --appimage-extract-and-run "$APPDIR" "$OUT"
echo "Built $OUT"
