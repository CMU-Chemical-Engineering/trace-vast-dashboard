#!/bin/bash
# Install the 10-minute VAST quota pull on the dashboard host.
#   sudo deploy/quota-cache/install.sh        (from /opt/vast-quota-web)
# Pages read /var/lib/vast-quota-web/quotas.json instead of calling VAST on every load.
# Runs one pull now and enables the timer. Safe to re-run.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
HERE=$(cd "$(dirname "$0")" && pwd)
install -m 644 "$HERE/quota-cache.service" "$HERE/quota-cache.timer" /etc/systemd/system/
# /var/lib/vast-quota-web and its SELinux label come from deploy/scratch-summary/install.sh
install -d -o apache -g apache -m 750 /var/lib/vast-quota-web
command -v restorecon >/dev/null && restorecon -R /var/lib/vast-quota-web
systemctl daemon-reload
echo "pulling quotas now (about 1 min)..."
systemctl start quota-cache.service
systemctl enable --now quota-cache.timer
systemctl --no-pager status quota-cache.service | tail -3
systemctl list-timers quota-cache.timer --no-legend
