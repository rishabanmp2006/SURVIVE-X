#!/usr/bin/env bash
# Rollback SURVIVE-X deployment to previously backed up version
set -euo pipefail

TARGET_DIR="/home/arduino/survivex"
BACKUP_DIR="/home/arduino/survivex_backup"

echo "=== SURVIVE-X Deployment Rollback ==="

if [ ! -d "$BACKUP_DIR" ] || [ -z "$(ls -A "$BACKUP_DIR")" ]; then
    echo "Error: No backup directory found at $BACKUP_DIR. Rollback aborted." >&2
    exit 1
fi

echo "Stopping active services..."
if [ "$(id -u)" -eq 0 ]; then
    systemctl stop survivex.service survivex-gnss.service || true
else
    sudo systemctl stop survivex.service survivex-gnss.service || true
fi

echo "Restoring files from $BACKUP_DIR to $TARGET_DIR..."
rsync -av --delete "$BACKUP_DIR/" "$TARGET_DIR/"

echo "Restarting services..."
if [ "$(id -u)" -eq 0 ]; then
    systemctl start survivex-gnss.service survivex.service
    systemctl status survivex.service --no-pager
else
    sudo systemctl start survivex-gnss.service survivex.service
    sudo systemctl status survivex.service --no-pager
fi

echo "=== Rollback Complete ==="
