#!/usr/bin/env bash
# ==============================================================================
# SURVIVE-X EXO — Stage 5.1B: Navigation Staging & Verification Script via ADB
# Target: Arduino UNO Q (Qualcomm QRB2210 ARM64 + STM32U585 MCU)
# Destination: /home/arduino/SURVIVE-X
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
TARGET_BASE="/home/arduino"
TARGET_DIR="$TARGET_BASE/SURVIVE-X"

echo "=== SURVIVE-X Navigation Deployment Pre-Flight (ADB) ==="

# 1. Check ADB installation
if ! command -v adb >/dev/null 2>&1; then
    echo "ERROR: 'adb' command not found. Ensure Android Platform Tools are in PATH." >&2
    exit 1
fi

# 2. Check for connected devices
echo "[1/5] Scanning for connected ADB devices..."
DEVICES=$(adb devices | grep -v "List of devices" | grep "device$" | awk '{print $1}')

if [ -z "$DEVICES" ]; then
    echo "WARNING: No ADB devices currently authorized or connected."
    echo "If Arduino UNO Q is connected via Wi-Fi, run: adb connect <UNO_Q_IP>:5555"
    echo "If connected via USB-C, ensure ADB debugging is enabled on target."
    echo ""
    echo "To deploy manually over SSH / rsync instead:"
    echo "  rsync -avz --progress \\"
    echo "    --exclude '.git' --exclude '.venv' --exclude '*.gguf' --exclude 'places_world.db*' \\"
    echo "    $PROJECT_ROOT/ arduino@<UNO_Q_IP>:$TARGET_DIR/"
    exit 1
fi

# Select target device (defaults to environment or first connected device)
DEFAULT_SERIAL="${SURVIVEX_ADB_SERIAL:-}"
if [ -n "${1:-}" ]; then
    SELECTED_DEVICE="$1"
elif echo "$DEVICES" | grep -q "^$DEFAULT_SERIAL$"; then
    SELECTED_DEVICE="$DEFAULT_SERIAL"
else
    SELECTED_DEVICE="$(echo "$DEVICES" | head -n 1)"
fi
echo "Selected target ADB device: $SELECTED_DEVICE"

# 3. Verify target architecture and directory structure
echo "[2/5] Checking target environment on $SELECTED_DEVICE..."
TARGET_ARCH=$(adb -s "$SELECTED_DEVICE" shell uname -m 2>/dev/null || echo "unknown")
echo "Target Architecture: $TARGET_ARCH"
if [[ "${TARGET_ARCH//$'\r'/}" != "aarch64" ]]; then
    echo "ERROR: unsupported target architecture" >&2
    exit 1
fi

echo "[2b/5] Creating automated backup of target installation..."
adb -s "$SELECTED_DEVICE" shell "if [ -d \"$TARGET_DIR\" ]; then BACKUP_DIR=\"/home/arduino/SURVIVE-X-BACKUP-\$(date +%Y%m%d_%H%M%S)\"; echo \"  Backing up to \$BACKUP_DIR\"; cp -r \"$TARGET_DIR\" \"\$BACKUP_DIR\"; fi"

echo "[3/5] Creating target directory ($TARGET_DIR) without deleting existing files..."
adb -s "$SELECTED_DEVICE" shell "mkdir -p $TARGET_DIR/wokwi $TARGET_DIR/tools/web $TARGET_DIR/deploy/unoq $TARGET_DIR/unoq_sketch $TARGET_DIR/diag_tft_sketch"

# 4. Push minimal navigation files
echo "[4/5] Staging minimal navigation files from manifest..."
NAV_FILES=(
    "app.py"
    "navigation.py"
    "hardware_sensors.py"
    "sensor_sources.py"
    "wireless_gnss.py"
    "ghost_mode.py"
    "ghost_runtime.py"
    "compass_calibration.py"
    "joystick_calibration.py"
    "runtime_profiler.py"
    "unoq_app.py"
    "unoq_bridge.py"
    "touch_calibration.py"
    "global_places.py"
    "diag_compass_60s.py"
    "deploy/unoq/diag_compass_60s.py"
    "diag_graphical_frame.py"
    "deploy/unoq/diag_graphical_frame.py"
    "bench_compass_cal.json"
    "ai_worker.py"
    "chat.py"
    "handheld.py"
    "theme.py"
    "neon_wallpaper.py"
    "buzzer.py"
    "phone_bridge.py"
    "tools/web/phone_share.html"
    "tools/web/rescue.html"
    "journey.py"
    "device_session.py"
    "places.py"
    "places.db"
    "places_bengaluru.db"
    "wokwi/display_adapter.py"
    "unoq_sketch/unoq_sketch.ino"
    "unoq_sketch/dial_motion.h"
    "unoq_sketch/neon_wallpaper.h"
    "unoq_sketch/tft_transfer.h"
    "diag_tft_sketch/diag_tft_sketch.ino"
    "deploy/unoq/install.sh"
    "deploy/unoq/start.sh"
    "deploy/unoq/stop.sh"
    "deploy/unoq/restart.sh"
    "deploy/unoq/check_assets.py"
    "deploy/unoq/survivex.service"
    "deploy/unoq/NAVIGATION_MANIFEST.json"
)

for rel in "${NAV_FILES[@]}"; do
    SRC="$PROJECT_ROOT/$rel"
    DST="$TARGET_DIR/$rel"
    if [[ "$rel" == "waypoints.json" || "$rel" == "compass_cal.json" ]]; then
        if adb -s "$SELECTED_DEVICE" shell "[ -f '$DST' ]" 2>/dev/null; then
            echo "  Preserving existing target $rel (not overwriting)..."
            continue
        fi
    fi
    if [ -f "$SRC" ]; then
        echo "  Pushing $rel..."
        adb -s "$SELECTED_DEVICE" push "$SRC" "$DST" >/dev/null
    else
        echo "  ERROR: Source file $SRC missing!" >&2
        exit 1
    fi
done

# Verify the deployed immutable assets against the staged manifest.
adb -s "$SELECTED_DEVICE" shell "cd '$TARGET_DIR' && python3 -c 'import hashlib,json,pathlib; d=json.load(open(\"deploy/unoq/NAVIGATION_MANIFEST.json\")); bad=[p for p,h in d[\"files\"].items() if not pathlib.Path(p).is_file() or hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()!=h]; print(\"Integrity failures:\",bad); raise SystemExit(bool(bad))'"

# 5. Check Python dependencies & group permissions on target
echo "[5/5] Checking Python prerequisites and permissions on target..."
adb -s "$SELECTED_DEVICE" shell "
TARGET_PYTHON=\"python3\"
if [ -x /home/arduino/SURVIVE-X/.venv/bin/python3 ]; then
    TARGET_PYTHON=\"/home/arduino/SURVIVE-X/.venv/bin/python3\"
elif [ -x /home/arduino/survivex/.venv/bin/python3 ]; then
    TARGET_PYTHON=\"/home/arduino/survivex/.venv/bin/python3\"
elif [ -x /home/arduino/venv/bin/python3 ]; then
    TARGET_PYTHON=\"/home/arduino/venv/bin/python3\"
elif [ -x /home/arduino/.venv/bin/python3 ]; then
    TARGET_PYTHON=\"/home/arduino/.venv/bin/python3\"
fi

echo 'Target Python Binary:' \$TARGET_PYTHON
echo 'Python Version:' \$(\$TARGET_PYTHON --version)

if id -Gn | grep -q 'arduino-router'; then
    echo 'GROUP VERIFIED: User belongs to arduino-router group.'
else
    echo 'WARNING: User does NOT belong to arduino-router group.'
fi

\$TARGET_PYTHON -c '
missing = []
for mod in (\"sqlite3\", \"json\", \"math\", \"fcntl\", \"socket\", \"threading\"):
    try:
        __import__(mod)
    except ImportError:
        missing.append(mod)
if missing:
    print(\"MISSING PREREQUISITES:\", missing)
    raise SystemExit(1)
else:
    print(\"CORE PREREQUISITES VERIFIED: All mandatory standard libraries available.\")

import sys
sys.path.insert(0, \"$TARGET_DIR\")
core_missing = []
for mod in (\"app\", \"navigation\", \"hardware_sensors\", \"sensor_sources\", \"wireless_gnss\", \"ghost_mode\", \"ghost_runtime\", \"compass_calibration\", \"unoq_app\", \"unoq_bridge\", \"touch_calibration\", \"global_places\", \"diag_compass_60s\", \"diag_graphical_frame\", \"handheld\", \"theme\", \"buzzer\", \"phone_bridge\", \"journey\", \"places\"):
    try:
        __import__(mod)
    except Exception as exc:
        core_missing.append((mod, str(exc)))
if core_missing:
    print(\"ERROR: Target modules failed import check:\", core_missing)
    raise SystemExit(1)
else:
    print(\"CORE MODULES VERIFIED: All 20 UI and navigation modules imported successfully on target.\")
'
"

echo ""
echo "=== Staging Complete ==="
echo "NOTE: Firmware has NOT been automatically flashed."
echo "NOTE: Service has NOT been automatically started."
echo ""
echo "To verify and launch manually on target:"
echo "  1. Enter target shell:"
echo "       adb -s $SELECTED_DEVICE shell"
echo "  2. Compile companion firmware (without sudo):"
echo "       # For Default Software SPI (Demo build):"
echo "       cd $TARGET_DIR && arduino-cli compile --fqbn arduino:zephyr:unoq unoq_sketch"
echo "       # For Hardware SPI (Perfboard build):"
echo "       cd $TARGET_DIR && arduino-cli compile --fqbn arduino:zephyr:unoq --build-property \"build.extra_flags=-DTOUCH_USE_SOFT_SPI=0\" unoq_sketch"
echo "  3. Upload firmware (detecting serial port dynamically):"
echo "       PORT=\$(arduino-cli board list 2>/dev/null | grep -E 'unoq|STM32|Arduino' | awk '{print \$1}' | head -n 1)"
echo "       arduino-cli upload \${PORT:+-p \"\$PORT\"} --fqbn arduino:zephyr:unoq unoq_sketch"
echo "  3b. (Optional) Run isolated TFT hardware diagnostic (tests RGB & text independently):"
echo "       cd $TARGET_DIR && arduino-cli compile --fqbn arduino:zephyr:unoq diag_tft_sketch"
echo "       arduino-cli upload \${PORT:+-p \"\$PORT\"} --fqbn arduino:zephyr:unoq diag_tft_sketch"
echo "  4. Perform 5-point touch calibration:"
echo "       cd $TARGET_DIR && /home/arduino/SURVIVE-X/.venv/bin/python3 touch_calibration.py touch_cal.json"
echo "  4b. Verify touch mapping with live crosshairs/coordinates:"
echo "       cd $TARGET_DIR && /home/arduino/SURVIVE-X/.venv/bin/python3 touch_calibration.py touch_cal.json --test"
echo "  5. Run 60-second compass diagnostic (fail-closed without unverified declination):"
echo "       cd $TARGET_DIR && /home/arduino/SURVIVE-X/.venv/bin/python3 diag_compass_60s.py --duration 60 --calibration bench_compass_cal.json"
echo "  6. Run graphical frame reliability benchmark:"
echo "       cd $TARGET_DIR && /home/arduino/SURVIVE-X/.venv/bin/python3 diag_graphical_frame.py"
echo "  7. Run standalone terminal diagnostic:"
echo "       cd $TARGET_DIR && /home/arduino/SURVIVE-X/.venv/bin/python3 unoq_app.py --navigation-only --waypoints waypoints.json --compass-calibration bench_compass_cal.json --terminal-diag"
echo "  8. Launch full navigation service:"
echo "       cd $TARGET_DIR/deploy/unoq && chmod +x *.sh && ./install.sh && ./start.sh"
echo ""
echo "=== Rollback Instructions ==="
echo "To revert target to previous deployment:"
echo "  1. Stop background service:"
echo "       adb -s $SELECTED_DEVICE shell 'systemctl stop survivex.service 2>/dev/null || true'"
echo "  2. Restore files from timestamped backup:"
echo "       adb -s $SELECTED_DEVICE shell 'LATEST=\$(ls -td /home/arduino/SURVIVE-X-BACKUP-* 2>/dev/null | head -1); if [ -n \"\$LATEST\" ]; then echo \"Restoring from \$LATEST\"; cp -rf \"\$LATEST\"/* /home/arduino/SURVIVE-X/; echo \"Rollback complete.\"; else echo \"No backup directory found.\"; fi'"
