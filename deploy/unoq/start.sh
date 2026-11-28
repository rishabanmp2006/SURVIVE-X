#!/usr/bin/env bash
# Start SURVIVE-X unified navigation and wireless GNSS service on Arduino UNO Q
set -euo pipefail

echo "Starting SURVIVE-X unified service..."
if [ "$(id -u)" -eq 0 ]; then
    systemctl start survivex.service
    systemctl status survivex.service --no-pager
else
    sudo systemctl start survivex.service
    sudo systemctl status survivex.service --no-pager
fi
