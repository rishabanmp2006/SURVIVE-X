#!/usr/bin/env bash
# Restart SURVIVE-X unified service on Arduino UNO Q
set -euo pipefail

echo "Restarting SURVIVE-X service..."
if [ "$(id -u)" -eq 0 ]; then
    systemctl restart survivex.service
    systemctl status survivex.service --no-pager
else
    sudo systemctl restart survivex.service
    sudo systemctl status survivex.service --no-pager
fi
