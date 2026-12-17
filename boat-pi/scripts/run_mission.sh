#!/bin/bash
# Master run script for the USV
# Runs both boat_pi and screen_pi locally (for testing/simulation)
#
# Usage:
#   ./run_mission.sh                    # Full simulation with GUI
#   ./run_mission.sh --headless         # Headless simulation
#   ./run_mission.sh --boat-only        # Run only boat_pi
#   ./run_mission.sh --screen-only      # Run only screen_pi
#   ./run_mission.sh --boundary=missions/input/survey.kml

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

BOAT_PI_DIR="$PROJECT_ROOT/boat_pi"
SCREEN_PI_DIR="$PROJECT_ROOT/screen_pi"

HEADLESS=false
BOAT_ONLY=false
SCREEN_ONLY=false
BOUNDARY=""
AUTO_START=false

for arg in "$@"; do
    case $arg in
        --headless)
            HEADLESS=true
            ;;
        --boat-only)
            BOAT_ONLY=true
            ;;
        --screen-only)
            SCREEN_ONLY=true
            ;;
        --boundary=*)
            BOUNDARY="${arg#*=}"
            ;;
        --auto-start)
            AUTO_START=true
            ;;
        --help)
            echo "Usage: $0 [options]"
            echo "Options:"
            echo "  --headless       Run headless (no GUI)"
            echo "  --boat-only      Run only boat_pi"
            echo "  --screen-only    Run only screen_pi"
            echo "  --boundary=PATH  Survey boundary KML file"
            echo "  --auto-start     Auto-start mission (no prompts)"
            echo "  --help           Show this help"
            exit 0
            ;;
    esac
done

# Check if running on Raspberry Pi
if [ -f /proc/device-tree/model ]; then
    MODEL=$(cat /proc/device-tree/model)
    echo "Hardware: $MODEL"
    SIMULATE=false
else
    echo "Running in SIMULATION mode"
    SIMULATE=true
fi

# Build common arguments
BOAT_ARGS="--simulate"
SCREEN_ARGS="--headless"

if [ "$HEADLESS" = true ]; then
    BOAT_ARGS="$BOAT_ARGS --headless"
fi

if [ "$AUTO_START" = true ]; then
    BOAT_ARGS="$BOAT_ARGS --auto-start"
fi

if [ -n "$BOUNDARY" ]; then
    BOAT_ARGS="$BOAT_ARGS --boundary=$BOUNDARY"
fi

# Function to cleanup background processes
cleanup() {
    echo "Stopping all processes..."
    jobs -p | xargs -r kill
    exit 0
}
trap cleanup SIGINT SIGTERM

echo "========================================="
echo "USV Boat - Local Run"
echo "========================================="
echo "Simulate:     $SIMULATE"
echo "Headless:     $HEADLESS"
echo "Boat only:    $BOAT_ONLY"
echo "Screen only:  $SCREEN_ONLY"
echo "Boundary:     ${BOUNDARY:-auto-select}"
echo "========================================="

# Start Screen Pi first (so it's ready when boat connects)
if [ "$BOAT_ONLY" = false ]; then
    echo "Starting Screen Pi..."
    cd "$SCREEN_PI_DIR"
    export PYTHONPATH="$SCREEN_PI_DIR:$PYTHONPATH"
    python3 main.py $SCREEN_ARGS --duration=3600 &
    SCREEN_PID=$!
    echo "Screen Pi started (PID: $SCREEN_PID)"
    sleep 3  # Give screen time to start link
fi

# Start Boat Pi
if [ "$SCREEN_ONLY" = false ]; then
    echo "Starting Boat Pi..."
    cd "$BOAT_PI_DIR"
    export PYTHONPATH="$BOAT_PI_DIR/src:$PYTHONPATH"
    python3 main.py $BOAT_ARGS &
    BOAT_PID=$!
    echo "Boat Pi started (PID: $BOAT_PID)"
fi

# Wait for completion
if [ "$BOAT_ONLY" = false ] && [ "$SCREEN_ONLY" = false ]; then
    echo "Both running. Press Ctrl+C to stop."
    wait $BOAT_PID $SCREEN_PID
elif [ "$BOAT_ONLY" = false ]; then
    wait $SCREEN_PID
else
    wait $BOAT_PID
fi

echo "Mission complete."