#!/usr/bin/env bash
# Set up Guitar Looper on an Ubuntu machine. Safe to run again (e.g. after updating).
#
#   ./install.sh                  install everything and add the Desktop/app-menu shortcut
#   ./install.sh --no-shortcut    skip the shortcut
#   ./install.sh --dev            also install the test tools (pytest)
#
# Needs sudo only if system libraries are missing.
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$here"
shortcut=1
dev=0
for arg in "$@"; do
    case "$arg" in
        --no-shortcut) shortcut=0 ;;
        --dev) dev=1 ;;
        -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
# (Read the lists once into variables: piping into `grep -q` can kill the writer with
# SIGPIPE, which `set -o pipefail` would report as "not found".)
known_libs="$(ldconfig -p 2>/dev/null || true)"
have_lib() { [[ "$known_libs" == *"$1"* ]]; }
installed() { [[ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" == *"ok installed"* ]]; }
apt_has() { apt-cache show "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------- system packages
step "Checking system libraries"
# library file -> package names to try (newer Ubuntu releases renamed some with a t64 suffix)
needed=(
    "libportaudio.so.2|libportaudio2 libportaudio2t64"
    "libsndfile.so.1|libsndfile1 libsndfile1t64"
    "libxcb-cursor.so.0|libxcb-cursor0"
    "libxkbcommon-x11.so.0|libxkbcommon-x11-0"
    "libxcb-icccm.so.4|libxcb-icccm4"
    "libxcb-keysyms.so.1|libxcb-keysyms1"
    "libxcb-image.so.0|libxcb-image0"
    "libxcb-render-util.so.0|libxcb-render-util0"
    "libxcb-shape.so.0|libxcb-shape0"
    "libxcb-xinerama.so.0|libxcb-xinerama0"
    "libEGL.so.1|libegl1"
)
to_install=()
for item in "${needed[@]}"; do
    lib="${item%%|*}"
    if have_lib "$lib"; then
        continue
    fi
    found=""
    for pkg in ${item#*|}; do
        if apt_has "$pkg"; then found="$pkg"; break; fi
    done
    if [ -n "$found" ]; then
        to_install+=("$found")
    else
        echo "  warning: no package found for $lib"
    fi
done

python_ok=1
probe="$(mktemp -d)"
python3 -m venv "$probe/v" >/dev/null 2>&1 || python_ok=0
rm -rf "$probe"
if [ "$python_ok" -eq 0 ]; then
    to_install+=("python3-venv")
fi
command -v notify-send >/dev/null || to_install+=("libnotify-bin")

server="$(pactl info 2>/dev/null | sed -n 's/^Server Name: //p' || true)"
if [[ "$server" == *PipeWire* ]] && ! installed pipewire-alsa; then
    to_install+=("pipewire-alsa")      # lets ALSA programs (like this one) reach PipeWire
fi

if [ "${#to_install[@]}" -gt 0 ]; then
    echo "  installing: ${to_install[*]}"
    sudo apt-get update -qq
    sudo apt-get install -y "${to_install[@]}"
else
    echo "  all present"
fi

# ---------------------------------------------------------------- python environment
step "Setting up the Python environment (.venv)"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
if [ "$dev" -eq 1 ]; then
    .venv/bin/python -m pip install --quiet -r requirements-dev.txt
fi
echo "  Python $(.venv/bin/python -c 'import sys; print(sys.version.split()[0])')"

step "Checking that everything loads"
QT_QPA_PLATFORM=offscreen .venv/bin/python - <<'EOF'
import numpy, sounddevice, soundfile, PySide6
from PySide6.QtWidgets import QApplication, QWidget
from looper.ui import qt_problem
problem = qt_problem()
if problem:
    raise SystemExit("  PROBLEM: " + problem)
app = QApplication([])
QWidget().show()
print(f"  numpy {numpy.__version__}, sounddevice {sounddevice.__version__}, "
      f"PortAudio {sounddevice.get_portaudio_version()[1].split(',')[0]}, PySide6 {PySide6.__version__}")
print("  host APIs: " + ", ".join(h["name"] for h in sounddevice.query_hostapis()))
EOF

# ---------------------------------------------------------------- shortcut
chmod +x looper.sh install-shortcut.sh
if [ "$shortcut" -eq 1 ]; then
    step "Adding the shortcut"
    ./install-shortcut.sh
fi

# ---------------------------------------------------------------- done
step "Audio devices"
.venv/bin/python -m looper --list-devices 2>/dev/null | grep -v "^ALSA lib" || true

cat <<EOF

Done. Start Guitar Looper from the Desktop or the app menu, or run:
    $here/looper.sh

If your audio interface isn't the one marked with *, open "Audio settings…"
in the app (or see "First run on a new machine" in README.md).
EOF
