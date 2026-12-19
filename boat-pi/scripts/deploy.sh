#!/bin/bash
# Master deployment script for the USV
# Deploys boat_pi and screen_pi to their respective Raspberry Pis
#
# Usage:
#   ./deploy.sh --boat=pi@boat-pi --screen=pi@screen-pi
#   ./deploy.sh --boat=pi@boat-pi --screen=pi@screen-pi --halow

set -e

BOAT_TARGET=""
SCREEN_TARGET=""
ENABLE_HALOW=false
SKIP_DEPS=false

for arg in "$@"; do
    case $arg in
        --boat=*)
            BOAT_TARGET="${arg#*=}"
            ;;
        --screen=*)
            SCREEN_TARGET="${arg#*=}"
            ;;
        --halow)
            ENABLE_HALOW=true
            ;;
        --skip-deps)
            SKIP_DEPS=true
            ;;
        --help)
            echo "Usage: $0 [options]"
            echo "Options:"
            echo "  --boat=USER@HOST     Boat Pi SSH target (required)"
            echo "  --screen=USER@HOST   Screen Pi SSH target (required)"
            echo "  --halow              Enable WiFi HaLow configuration"
            echo "  --skip-deps          Skip system dependency installation"
            echo "  --help               Show this help"
            exit 0
            ;;
    esac
done

if [ -z "$BOAT_TARGET" ] || [ -z "$SCREEN_TARGET" ]; then
    echo "ERROR: Both --boat and --screen targets are required"
    echo "Example: ./deploy.sh --boat=pi@<boat-host-or-ip> --screen=pi@<screen-host-or-ip>"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

echo "========================================="
echo "USV Boat - Deployment"
echo "========================================="
echo "Boat target:   $BOAT_TARGET"
echo "Screen target: $SCREEN_TARGET"
echo "WiFi HaLow:    $ENABLE_HALOW"
echo "========================================="

# Function to run commands on remote
run_on() {
    local target=$1
    shift
    ssh "$target" "$@"
}

# Function to copy files to remote
copy_to() {
    local target=$1
    local src=$2
    local dst=$3
    scp -r "$src" "$target:$dst"
}

# Deploy Boat Pi
echo ""
echo "=== Deploying to Boat Pi ($BOAT_TARGET) ==="

# Copy boat_pi directory
copy_to "$BOAT_TARGET" "$PROJECT_ROOT/boat_pi" "/home/pi/usv/"

# Install system dependencies
if [ "$SKIP_DEPS" = false ]; then
    echo "Installing system dependencies on boat..."
    run_on "$BOAT_TARGET" "
        sudo apt update &&
        sudo apt install -y python3-picamera2 python3-lgpio python3-serial \
            python3-smbus python3-pil python3-tk i2c-tools iw wireless-tools
    "
fi

# Copy hardware config template if not exists
run_on "$BOAT_TARGET" "
    if [ ! -f /home/pi/usv/boat_pi/config/hardware.yaml ]; then
        cp /home/pi/usv/boat_pi/config/hardware.yaml.template /home/pi/usv/boat_pi/config/hardware.yaml
        echo 'Created hardware.yaml from template - EDIT IT with verified parameters!'
    fi
"

# Enable WiFi HaLow if requested
if [ "$ENABLE_HALOW" = true ]; then
    run_on "$BOAT_TARGET" "
        echo 'HaLow mode requested: edit /home/pi/usv/boat_pi/config/wifi_halow.yaml'
        echo 'and set wifi_halow.enabled: true on both Pis.'
    "
fi

# Install Python dependencies
echo "Installing Python dependencies on boat..."
run_on "$BOAT_TARGET" "
    cd /home/pi/usv/boat_pi &&
    python3 -m venv --system-site-packages venv &&
    source venv/bin/activate &&
    pip install --upgrade pip &&
    pip install -r requirements.txt
"

# Install the boot service. This also sets the usv-boat hostname, enables
# avahi/mDNS and starts the stack in --remote --headless mode, so the boat
# needs neither a terminal nor a monitor.
run_on "$BOAT_TARGET" "
    cd /home/pi/usv/boat_pi &&
    sudo bash scripts/install_service.sh
"

# Deploy Screen Pi
echo ""
echo "=== Deploying to Screen Pi ($SCREEN_TARGET) ==="

copy_to "$SCREEN_TARGET" "$PROJECT_ROOT/screen_pi" "/home/pi/usv/"

if [ "$SKIP_DEPS" = false ]; then
    echo "Installing system dependencies on screen..."
    run_on "$SCREEN_TARGET" "
        sudo apt update &&
        sudo apt install -y python3-tk python3-pil python3-pil.imagetk \
            python3-rpi.gpio iw wireless-tools
    "
fi

if [ "$ENABLE_HALOW" = true ]; then
    run_on "$SCREEN_TARGET" "
        # Update ground_station.yaml for HaLow mode
        sed -i 's/halow_mode: false/halow_mode: true/' /home/pi/usv/screen_pi/config/ground_station.yaml
        echo 'Enabled HaLow mode in ground_station.yaml'
    "
fi

echo "Installing Python dependencies on screen..."
run_on "$SCREEN_TARGET" "
    cd /home/pi/usv/screen_pi &&
    python3 -m venv --system-site-packages venv &&
    source venv/bin/activate &&
    pip install --upgrade pip &&
    pip install -r requirements.txt
"

# Install the kiosk autostart entry, the Wi-Fi setup shortcut and the
# usv-screen hostname. This is preferred over usv-screen.service because
# DISPLAY/XAUTHORITY belong to the desktop session on the screen Pi.
run_on "$SCREEN_TARGET" "
    cd /home/pi/usv/screen_pi &&
    sudo bash scripts/install_autostart.sh
"

echo ""
echo "========================================="
echo "Deployment Complete!"
echo "========================================="
echo ""
echo "Next steps:"
echo "1. SSH to boat Pi and EDIT /home/pi/usv/boat_pi/config/hardware.yaml with verified parameters"
echo "2. SSH to screen Pi and EDIT /home/pi/usv/screen_pi/config/screen.yaml (gpio_buttons / display)"
if [ "$ENABLE_HALOW" = true ]; then
    echo "3. EDIT WiFi HaLow configs on both Pis with your radio parameters"
fi
echo "4. Both Pis now start on boot. Check the screen: the kiosk launches at"
echo "   login, and 'USV Wi-Fi Setup' on the desktop joins a network."
echo "5. Check logs:"
echo "   Boat:   ssh $BOAT_TARGET 'journalctl -u usv-boat -f'"
echo "   Screen: ssh $SCREEN_TARGET 'tail -f /home/pi/usv/screen_pi/logs/kiosk.log'"



