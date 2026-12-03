#!/bin/bash
# Remove scratch-purge. Keeps /etc/scratch-purge and /var/lib/scratch-purge
# (config, password, deletion log, reports) unless --purge is given.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
systemctl disable --now scratch-purge.timer 2>/dev/null || true
rm -f /etc/systemd/system/scratch-purge.service /etc/systemd/system/scratch-purge.timer
systemctl daemon-reload
rm -rf /opt/scratch-purge
if [ "${1:-}" = --purge ]; then
    rm -rf /etc/scratch-purge /var/lib/scratch-purge
    echo "removed program, units, config and state"
else
    echo "removed program and units; kept /etc/scratch-purge and /var/lib/scratch-purge"
fi
