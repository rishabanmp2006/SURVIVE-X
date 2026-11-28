#!/usr/bin/env bash
# Offline Operation & Preflight Verification Script for SURVIVE-X
set -euo pipefail

TARGET_DIR="${SURVIVEX_HOME:-/home/arduino/survivex}"

echo "=================================================="
echo "   SURVIVE-X OFFLINE VERIFICATION & PREFLIGHT    "
echo "=================================================="

echo "[1/4] Checking offline network isolation..."
# Verify that SURVIVE-X requires no internet or cloud services
if ping -c 1 -W 1 8.8.8.8 >/dev/null 2>&1; then
    echo "Notice: Internet connection is present. SURVIVE-X will operate purely on local hotspot."
else
    echo "[PASS] System is completely offline. No WAN route detected."
fi

echo "[2/4] Verifying asset integrity & databases..."
if [ -f "$TARGET_DIR/.venv/bin/python" ]; then
    "$TARGET_DIR/.venv/bin/python" "$TARGET_DIR/deploy/unoq/check_assets.py"
elif [ -f "./.venv/bin/python" ]; then
    "./.venv/bin/python" "./deploy/unoq/check_assets.py"
else
    python3 "./deploy/unoq/check_assets.py"
fi

echo "[3/4] Verifying Arduino Router Bridge status..."
if systemctl is-active --quiet arduino-router.service 2>/dev/null; then
    echo "[PASS] Arduino Router Bridge service is active."
else
    echo "[WARN] Arduino Router service not running or not systemd managed."
fi

echo "[4/4] Testing Wireless GNSS socket binding..."
python3 -c "
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind(('0.0.0.0', 8888))
    s.close()
    print('[PASS] TCP Port 8888 is available for Wireless GNSS.')
except Exception as exc:
    print(f'[FAIL] Port 8888 error: {exc}')
"

echo "=================================================="
echo "   PREFLIGHT VERIFICATION COMPLETE                "
echo "=================================================="
