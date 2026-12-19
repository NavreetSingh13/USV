#!/bin/bash
# Screen Pi startup script
# Run this on the remote/screen Raspberry Pi to start the kiosk
#
# Usage:
#   ./start_screen.sh                           # Normal kiosk mode (requires display)
#   ./start_screen.sh --headless                # Headless mode (prints to terminal)
#   ./start_screen.sh --headless --duration=60  # Headless for 60 seconds
#   ./start_screen.sh --use-gpio                # Enable physical GPIO buttons
#   ./start_screen.sh --dry-run                 # Check config and link budget
#   ./start_screen.sh --boat-ip=IP_OR_HOST      # Override boat address (or "auto")
#
# Optional env:
#   USV_ENSURE_HOTSPOT=1   Also configure the local hotspot (only for hotspot mode)

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
SCREEN_PI_DIR="$PROJECT_ROOT"

echo "========================================="
echo "USV Screen Pi - Remote Station Startup"
echo "========================================="
echo "Project root:  $PROJECT_ROOT"
echo "Screen Pi dir: $SCREEN_PI_DIR"

cd "$SCREEN_PI_DIR"

# Keep a log the operator can read without a terminal. The desktop autostart
# has nowhere to print, so without this a kiosk crash would leave no trace.
LOG_DIR="$SCREEN_PI_DIR/logs"
mkdir -p "$LOG_DIR"
# Keep the log bounded so an unattended Pi cannot fill its card.
if [ -f "$LOG_DIR/kiosk.log" ] && [ "$(wc -c < "$LOG_DIR/kiosk.log")" -gt 5000000 ]; then
    mv -f "$LOG_DIR/kiosk.log" "$LOG_DIR/kiosk.log.1"
fi
exec > >(tee -a "$LOG_DIR/kiosk.log") 2>&1

# Check if running on Raspberry Pi
if [ ! -f /proc/device-tree/model ]; then
    echo "WARNING: Not running on Raspberry Pi"
else
    MODEL=$(cat /proc/device-tree/model)
    echo "Hardware: $MODEL"
fi

# Set up Python path
export PYTHONPATH="$SCREEN_PI_DIR:$PYTHONPATH"

# Check for config files
if [ ! -f "$SCREEN_PI_DIR/config/screen.yaml" ]; then
    echo "ERROR: config/screen.yaml not found!"
    echo "Copy config/screen.yaml and edit for your hardware"
    exit 1
fi

if [ ! -f "$SCREEN_PI_DIR/config/ground_station.yaml" ]; then
    echo "ERROR: config/ground_station.yaml not found!"
    echo "Copy config/ground_station.yaml and edit to match boat config"
    exit 1
fi

# Parse command line arguments
HEADLESS=""
USE_GPIO=""
DURATION=""
LOG_LEVEL="--log-level=INFO"
DRY_RUN=""
BOAT_IP=""
SCREEN_CONFIG="--screen-config=config/screen.yaml"
GROUND_CONFIG=""

for arg in "$@"; do
    case $arg in
        --headless)
            HEADLESS="--headless"
            ;;
        --use-gpio)
            USE_GPIO="--use-gpio"
            ;;
        --duration=*)
            DURATION="--duration=${arg#*=}"
            ;;
        --log-level=*)
            LOG_LEVEL="--log-level=${arg#*=}"
            ;;
        --dry-run)
            DRY_RUN="--dry-run"
            ;;
        --boat-ip=*)
            BOAT_IP="--boat-ip=${arg#*=}"
            ;;
        --screen-config=*)
            SCREEN_CONFIG="--screen-config=${arg#*=}"
            ;;
        --ground-config=*)
            GROUND_CONFIG="--ground-config=${arg#*=}"
            ;;
        --help)
            echo "Usage: $0 [options]"
            echo "Options:"
            echo "  --headless           Run without display (prints to terminal)"
            echo "  --use-gpio           Enable physical GPIO buttons"
            echo "  --duration=N         Run for N seconds then exit (for testing)"
            echo "  --log-level=L        Log level: DEBUG, INFO, WARNING, ERROR"
            echo "  --dry-run            Check config and link budget, don't start"
            echo "  --boat-ip=IP         Override boat IP/hostname (or 'auto')"
            echo "  --screen-config=PATH Screen config file (default: config/screen.yaml)"
            echo "  --ground-config=PATH Ground station config (default: from screen config)"
            echo "  --help               Show this help"
            exit 0
            ;;
    esac
done

# If no display and not explicitly headless, auto-switch
if [ -z "$HEADLESS" ] && [ -z "$DISPLAY" ] && [ -z "$WAYLAND_DISPLAY" ]; then
    echo "No display detected, auto-switching to headless mode"
    HEADLESS="--headless"
fi

# The boat IP override is applied in Python, so no temporary config is needed.
if [ -n "$BOAT_IP" ]; then
    echo "Overriding boat address to: ${BOAT_IP#--boat-ip=}"
fi

# Optional: configure hotspot only when explicitly requested (hotspot mode).
# Do NOT force hotspot during same-Wi-Fi testing.
if [ "${USV_ENSURE_HOTSPOT:-0}" = "1" ]; then
    if command -v nmcli >/dev/null 2>&1 && [ -x "${SCREEN_PI_DIR}/scripts/setup_hotspot.sh" ]; then
        echo "Ensuring USV hotspot (requested via USV_ENSURE_HOTSPOT=1)..."
        bash "${SCREEN_PI_DIR}/scripts/setup_hotspot.sh" || echo "Warning: hotspot setup failed (continuing; check NetworkManager)"
    fi
fi

echo "Starting Screen Pi kiosk..."
echo "Headless:    ${HEADLESS:-false}"
echo "GPIO:        ${USE_GPIO:-false}"
echo "Duration:    ${DURATION:-infinite}"
echo "Log level:   ${LOG_LEVEL#--log-level=}"
echo "Dry run:     ${DRY_RUN:-false}"
echo "Screen cfg:  ${SCREEN_CONFIG#--screen-config=}"
echo "Ground cfg:  ${GROUND_CONFIG#--ground-config=}"

# Prefer the project's virtual environment when one exists. The apt-installed
# packages are enough on a Pi, but a venv lets a developer pin versions without
# changing this script.
if [ -x "$SCREEN_PI_DIR/venv/bin/python" ]; then
    PYTHON="$SCREEN_PI_DIR/venv/bin/python"
else
    PYTHON="python3"
fi

# Run the kiosk
CMD="$PYTHON main.py"
[ -n "$HEADLESS" ] && CMD="$CMD $HEADLESS"
[ -n "$USE_GPIO" ] && CMD="$CMD $USE_GPIO"
[ -n "$DURATION" ] && CMD="$CMD $DURATION"
CMD="$CMD $LOG_LEVEL"
[ -n "$DRY_RUN" ] && CMD="$CMD $DRY_RUN"
[ -n "$BOAT_IP" ] && CMD="$CMD $BOAT_IP"
[ -n "$SCREEN_CONFIG" ] && CMD="$CMD $SCREEN_CONFIG"
[ -n "$GROUND_CONFIG" ] && CMD="$CMD $GROUND_CONFIG"

echo "Command: $CMD"
echo "========================================="

eval $CMD

echo "========================================="
echo "Kiosk stopped."
