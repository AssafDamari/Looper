#!/usr/bin/env bash
# Start the Guitar Looper window. Used by the desktop shortcut; also fine to run by hand.
# Output goes to a log file, because a double-clicked app has no terminal to show errors in.

here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
log_dir="${XDG_CACHE_HOME:-$HOME/.cache}/guitar-looper"
mkdir -p "$log_dir"
log="$log_dir/last-run.log"

if [ ! -x "$here/.venv/bin/python" ]; then
    msg="Guitar Looper isn't installed yet. Run ./install.sh in $here first."
    echo "$msg" >"$log"
    command -v notify-send >/dev/null && notify-send "Guitar Looper" "$msg"
    exit 1
fi

cd "$here" || exit 1
{
    echo "=== $(date) ==="
    "$here/.venv/bin/python" -m looper "$@"
    status=$?
    echo "=== exited with status $status ==="
} >"$log" 2>&1

if [ "${status:-0}" -ne 0 ] && command -v notify-send >/dev/null; then
    notify-send "Guitar Looper stopped with an error" "Details: $log"
fi
exit "${status:-0}"
