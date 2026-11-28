#!/usr/bin/env bash
# Stop SURVIVE-X unified service on Arduino UNO Q
set -euo pipefail

echo "Stopping SURVIVE-X service..."
if [ "$(id -u)" -eq 0 ]; then
    systemctl stop survivex.service || true
    echo "Service stopped."
else
    sudo systemctl stop survivex.service || true
    echo "Service stopped."
fi
