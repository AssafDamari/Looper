#!/usr/bin/env bash
# Add a "Guitar Looper" shortcut to the app menu and the Desktop.
# Run it again if you move this folder (the shortcut points to it).
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
name="guitar-looper"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
desktop_dir="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"

chmod +x "$here/looper.sh"
mkdir -p "$apps"

entry="$(mktemp --suffix=.desktop)"
cat >"$entry" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Guitar Looper
GenericName=Looper
Comment=Record and layer guitar loops
Exec="$here/looper.sh"
Path=$here
Icon=$here/assets/$name.svg
Terminal=false
Categories=AudioVideo;Audio;Music;
Keywords=guitar;loop;looper;record;
StartupWMClass=$name
StartupNotify=true
EOF

if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$entry"
fi

install -m 755 "$entry" "$apps/$name.desktop"
echo "Added to the app menu: $apps/$name.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$apps" || true

if [ -d "$desktop_dir" ]; then
    install -m 755 "$entry" "$desktop_dir/$name.desktop"
    # GNOME only launches Desktop shortcuts marked as trusted ("Allow Launching").
    gio set "$desktop_dir/$name.desktop" metadata::trusted true 2>/dev/null || true
    echo "Added to the Desktop:     $desktop_dir/$name.desktop"
fi
rm -f "$entry"
