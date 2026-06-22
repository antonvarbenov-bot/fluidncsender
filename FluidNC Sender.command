#!/bin/bash
# FluidNC Sender — macOS launcher
# Place this file anywhere you like (Desktop, Applications, etc.)
# Double-click to launch. No Terminal window stays open.

# Find python3 — checks Homebrew, pyenv, system, python.org installs
for py in \
    "$HOME/.pyenv/shims/python3" \
    "/opt/homebrew/bin/python3" \
    "/usr/local/bin/python3" \
    "/usr/bin/python3"; do
    if command -v "$py" &>/dev/null; then
        PYTHON="$py"
        break
    fi
done

if [ -z "$PYTHON" ]; then
    osascript -e 'display alert "Python 3 not found" message "Install Python 3 from python.org, then try again." as critical'
    exit 1
fi

# Directory where this script lives — app.py must be in the same folder
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$DIR/app.py"

if [ ! -f "$APP" ]; then
    osascript -e "display alert \"app.py not found\" message \"Expected it at:\n$APP\" as critical"
    exit 1
fi

# Check dependencies and install if missing (once, silently)
DEPS_OK=true
for pkg in serial xmodem; do
    "$PYTHON" -c "import $pkg" 2>/dev/null || DEPS_OK=false
done

if [ "$DEPS_OK" = false ]; then
    osascript -e 'display dialog "Installing dependencies (pyserial, xmodem)…\nThis happens once." buttons {"OK"} default button "OK"'
    "$PYTHON" -m pip install pyserial xmodem --break-system-packages --quiet 2>/dev/null \
    || "$PYTHON" -m pip install pyserial xmodem --user --quiet
fi

# Launch — stderr to a log file so crashes are diagnosable
LOG="$DIR/fluidnc_sender.log"
exec "$PYTHON" "$APP" 2>>"$LOG"
