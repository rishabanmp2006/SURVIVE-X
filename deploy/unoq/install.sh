#!/usr/bin/env bash
# SURVIVE-X Installation & Service Provisioning on Arduino UNO Q (ARM64 Debian 13)
#
# Target root partition protection: Installs into /home/arduino/survivex/ (18.2 GiB partition)
set -euo pipefail

TARGET_DIR="/home/arduino/survivex"
BACKUP_DIR="/home/arduino/survivex_backup"

echo "=== SURVIVE-X UNO Q Installation ==="

# 0. Check available disk space before installation
echo "[0/6] Verifying available storage capacity..."
AVAILABLE_KB=$(df -k /home/arduino 2>/dev/null | awk 'NR==2 {print $4}' || echo "9999999")
if [ "$AVAILABLE_KB" -lt 1048576 ]; then
    echo "ERROR: Less than 1 GiB free storage available on /home/arduino (Found: ${AVAILABLE_KB} KB)."
    exit 1
fi
echo "Storage check passed (${AVAILABLE_KB} KB available)."

# 1. Create target directories under /home/arduino/
echo "[1/6] Creating deployment directories in /home/arduino/..."
mkdir -p "$TARGET_DIR"/{data,models,bin,logs}
mkdir -p "$BACKUP_DIR"

# 2. Setup Python virtual environment
echo "[2/6] Provisioning Python virtual environment..."
if [ ! -d "$TARGET_DIR/.venv" ]; then
    python3 -m venv "$TARGET_DIR/.venv"
fi
"$TARGET_DIR/.venv/bin/pip" install --upgrade pip
"$TARGET_DIR/.venv/bin/pip" install pyserial

# 3. Check for Arduino Router Bridge
echo "[3/6] Checking Arduino Router Bridge Python bindings..."
if ! "$TARGET_DIR/.venv/bin/python" -c "import arduino.router_bridge" 2>/dev/null; then
    echo "Notice: Installing arduino-router-bridge if wheel exists or system package is present..."
    "$TARGET_DIR/.venv/bin/pip" install arduino-router-bridge 2>/dev/null || true
fi

# 4. Copy unified systemd service unit without overwriting existing physical service config
echo "[4/6] Checking single-owner systemd service unit..."
if [ "$(id -u)" -eq 0 ]; then
    if [ ! -f /etc/systemd/system/survivex.service ] || [ "${OVERWRITE_SYSTEMD:-0}" = "1" ]; then
        cp "$TARGET_DIR/deploy/unoq/survivex.service" /etc/systemd/system/
        rm -f /etc/systemd/system/survivex-gnss.service 2>/dev/null || true
        systemctl daemon-reload
        systemctl enable survivex.service
        echo "Systemd service installed and enabled."
    else
        echo "Preserving existing /etc/systemd/system/survivex.service (set OVERWRITE_SYSTEMD=1 to replace)."
    fi
else
    echo "Notice: Non-root user. Run 'sudo cp deploy/unoq/survivex.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable survivex.service' to register service."
fi

# 5. Fix permissions
echo "[5/6] Setting permissions for user arduino..."
chown -R arduino:arduino "$TARGET_DIR" 2>/dev/null || true
chmod +x "$TARGET_DIR"/deploy/unoq/*.sh "$TARGET_DIR"/deploy/unoq/*.py 2>/dev/null || true

# 6. Preflight Integrity Check
echo "[6/6] Running asset integrity check..."
"$TARGET_DIR/.venv/bin/python" "$TARGET_DIR/deploy/unoq/check_assets.py"

echo "=== SURVIVE-X UNO Q Installation Complete ==="
