#!/bin/bash
# Boat Pi startup script
# Run this on the boat Raspberry Pi to start the USV application
#
# Usage:
#   ./start_boat.sh                    # Production mode (real hardware)
#   ./start_boat.sh --simulate         # Simulation mode (dev/testing)
#   ./start_boat.sh --simulate --headless  # Headless simulation
#   ./start_boat.sh --hardware-test    # Hardware self-test only
#   ./start_boat.sh --remote           # Ground-station mode (boat side)

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
BOAT_PI_DIR="$PROJECT_ROOT"

echo "========================================="
echo "USV Boat Pi - Vehicle Computer Startup"
echo "========================================="
echo "Project root: $PROJECT_ROOT"
echo "Boat Pi dir:  $BOAT_PI_DIR"

cd "$BOAT_PI_DIR"

# Check if running on Raspberry Pi
if [ ! -f /proc/device-tree/model ]; then
    echo "WARNING: Not running on Raspberry Pi, using simulation mode"
    SIMULATE=true
else
    MODEL=$(cat /proc/device-tree/model)
    echo "Hardware: $MODEL"
    SIMULATE=false
fi

# Set up Python path
export PYTHONPATH="$BOAT_PI_DIR/src:$PYTHONPATH"

# Parse command line arguments
SIM_FLAG=""
UI_MODE="gui"
HEADLESS=""
HARDWARE_TEST=""
REMOTE=""
TOLERANT_FLAG=""
BOUNDARY=""
# Store the complete flag, not just its value. The defaults are appended to the
# command line unconditionally, so a bare "config/default.yaml" would be parsed
# by argparse as an unknown positional argument and the boot service would die
# before the boat ever came up.
CONFIG="--config=config/default.yaml"
KML_DIR="--kml-dir=missions/input"
OUT_DIR="--out-dir=output"

for arg in "$@"; do
    case $arg in
        --simulate)
            SIM_FLAG="--simulate"
            SIMULATE=true
            ;;
        --no-simulate)
            SIM_FLAG="--no-simulate"
            SIMULATE=false
            ;;
        --ui=*)
            UI_MODE="${arg#*=}"
            ;;
        --headless)
            HEADLESS="--headless"
            UI_MODE="headless"
            ;;
        --hardware-test)
            HARDWARE_TEST="--hardware-test"
            ;;
        --remote)
            REMOTE="--remote"
            ;;
        --tolerant)
            TOLERANT_FLAG="--tolerant-hardware"
            ;;
        --boundary=*)
            BOUNDARY="--boundary=${arg#*=}"
            ;;
        --config=*)
            CONFIG="--config=${arg#*=}"
            ;;
        --kml-dir=*)
            KML_DIR="--kml-dir=${arg#*=}"
            ;;
        --out-dir=*)
            OUT_DIR="--out-dir=${arg#*=}"
            ;;
        --help)
            echo "Usage: $0 [options]"
            echo "Options:"
            echo "  --simulate           Run in simulation mode (no hardware required)"
            echo "  --no-simulate        Run with REAL hardware (Raspberry Pi target)"
            echo "  --ui=MODE            UI mode: gui, terminal, headless (default: gui)"
            echo "  --headless           Shortcut for --ui=headless"
            echo "  --hardware-test      Run hardware self-test instead of mission"
            echo "  --remote             Ground-station mode (boat side)"
            echo "  --tolerant           Tolerant hardware mode for bench testing"
            echo "  --boundary=PATH      Path to survey boundary KML file"
            echo "  --config=PATH        Path to base YAML config file (default: config/default.yaml)"
            echo "  --kml-dir=DIR        Directory containing KML boundaries (default: missions/input)"
            echo "  --out-dir=DIR        Directory for reports (default: output)"
            echo "  --help               Show this help"
            exit 0
            ;;
    esac
done

# main.py's argparse default is ``--simulate``, so a Pi that has real hardware
# must be told explicitly not to simulate. Without this the boot service starts,
# reports healthy, and never drives a motor: the platform probe above sets
# SIMULATE=false, but nothing was translating that into the flag main.py reads.
if [ -z "$SIM_FLAG" ] && [ "$SIMULATE" = false ]; then
    SIM_FLAG="--no-simulate"
fi

# If no UI mode specified and not headless, default based on display
if [ -z "$HEADLESS" ] && [ "$UI_MODE" = "gui" ]; then
    if [ -z "$DISPLAY" ] && [ "$SIMULATE" = false ]; then
        echo "No display detected, switching to headless mode"
        HEADLESS="--headless"
        UI_MODE="headless"
    fi
fi

# Check for hardware config if not simulating
if [ "$SIMULATE" = false ] && [ ! -f "$BOAT_PI_DIR/config/hardware.yaml" ]; then
    echo "WARNING: config/hardware.yaml not found!"
    echo "Copy config/hardware.yaml.template to config/hardware.yaml and edit with verified parameters"
    echo "Continuing with defaults..."
fi

# Check for WiFi HaLow config if enabled
if [ -f "$BOAT_PI_DIR/config/wifi_halow.yaml" ]; then
    echo "WiFi HaLow config found"
    # Could auto-detect and set interface here
fi

echo "Starting USV application..."
echo "Simulate:      ${SIM_FLAG:-false}"
echo "UI Mode:       ${UI_MODE:-config default}"
echo "Headless:      ${HEADLESS:-false}"
echo "Hardware Test: ${HARDWARE_TEST:-false}"
echo "Remote Mode:   ${REMOTE:-false}"
echo "Tolerant:      ${TOLERANT_FLAG:-false}"
echo "Config:        ${CONFIG#--config=}"
echo "Boundary:      ${BOUNDARY:-auto-select}"
echo "KML Dir:       ${KML_DIR#--kml-dir=}"
echo "Out Dir:       ${OUT_DIR#--out-dir=}"

# Prefer the project's virtual environment when one exists. The apt-installed
# packages are enough on a Pi, but a venv lets a developer pin versions without
# changing this script.
if [ -x "$BOAT_PI_DIR/venv/bin/python" ]; then
    PYTHON="$BOAT_PI_DIR/venv/bin/python"
else
    PYTHON="python3"
fi

# Build command
CMD="$PYTHON main.py"
[ -n "$SIM_FLAG" ] && CMD="$CMD $SIM_FLAG"
[ -n "$HEADLESS" ] && CMD="$CMD $HEADLESS"
[ -n "$HARDWARE_TEST" ] && CMD="$CMD $HARDWARE_TEST"
[ -n "$REMOTE" ] && CMD="$CMD $REMOTE"
[ -n "$TOLERANT_FLAG" ] && CMD="$CMD $TOLERANT_FLAG"
[ -n "$BOUNDARY" ] && CMD="$CMD $BOUNDARY"
[ -n "$CONFIG" ] && CMD="$CMD $CONFIG"
[ -n "$KML_DIR" ] && CMD="$CMD $KML_DIR"
[ -n "$OUT_DIR" ] && CMD="$CMD $OUT_DIR"

echo "Command: $CMD"
echo "========================================="

# Run the application
eval $CMD

echo "========================================="
echo "Application stopped."